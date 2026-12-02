"""Exporta les vistes del datamart a web/data/dades.json per a la pàgina web estàtica.

Ús (des de l'arrel del projecte, amb el venv actiu i el Docker en marxa):
    python web/export.py

La pàgina (web/index.html) llegeix aquest fitxer; no consulta la base de dades.
"""
import json
import math
import sys
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "etl"))
import db  # noqa: E402

OUT = Path(__file__).resolve().parent / "data" / "dades.json"
DIES_HISTORIC = 365


def net(v, dec=6):
    """Valor serialitzable i arrodonit (NaN i infinits passen a null)."""
    if v is None:
        return None
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return round(v, dec)
    return v


def files(cur, sql, params=None):
    cur.execute(sql, params or ())
    noms = [c.name for c in cur.description]
    return [{n: net(v) for n, v in zip(noms, fila)} for fila in cur.fetchall()]


def main():
    with db.connect() as conn, conn.cursor() as cur:
        darrera = files(cur, "SELECT max(instant_utc) AS h FROM dw.f_metriques_reserva")[0]["h"]

        reserves = files(cur, """
            SELECT r.simbol, r.rol_comparativa AS rol, a.tipus AS tipus_actiu, r.adreca,
                   r.u_optima, r.u_tensio
            FROM dw.d_reserva r
            JOIN (SELECT DISTINCT ON (adreca_reserva) adreca_reserva, actiu_key
                  FROM dw.f_metriques_reserva ORDER BY adreca_reserva, instant_utc DESC) f
              ON f.adreca_reserva = r.adreca
            JOIN dw.d_actiu a USING (actiu_key)
            WHERE r.es_vigent AND r.reserva_key > 0
            ORDER BY r.rol_comparativa DESC, r.simbol""")

        risc = files(cur, """
            SELECT simbol, utilitzacio, u_optima, u_tensio, distancia_optim, zona_actual, color_zona,
                   liquiditat_usd, liquiditat_pct, dies_cobertura, dies_cobertura_text,
                   volatilitat_preu_30d, ltv_maxim, llindar_liquidacio
            FROM dw.v_risc_actual""")

        comparativa = files(cur, """
            SELECT finestra_dies, simbol, apy_supply_mitja, apy_borrow_mitja, volatilitat_apy,
                   rendiment_ajustat_risc, spread, disponibilitat_retirada, diposit_usd_actual,
                   liquiditat_usd_actual, liquiditat_usd_minima, prima_risc_defi,
                   pct_normal, pct_pressio, pct_tensio, pct_esgotament, hores_esgotament,
                   episodis_tensio, durada_maxima_episodi
            FROM dw.v_comparativa_reserves ORDER BY finestra_dies, simbol""")

        cost = files(cur, """
            SELECT simbol, utilitzacio, zona_actual, color_zona, apy_borrow_actual, apy_borrow_30d,
                   spread_actual, apy_borrow_u_optima, apy_borrow_u_tensio, apy_borrow_maxim,
                   sensibilitat_5pp, borrow_factor
            FROM dw.v_cost_deute ORDER BY simbol""")

        colateral = files(cur, """
            SELECT simbol, rol_comparativa AS rol, preu_usd, volatilitat_preu_30d, volatilitat_anual,
                   pitjor_dia_365d, ltv_maxim, llindar_liquidacio, bonus_liquidacio_min,
                   bonus_liquidacio_max, marge_liquidacio, marge_en_desviacions
            FROM dw.v_colateral ORDER BY marge_liquidacio""")

        # Corba vigent: [u, apy_borrow, apy_supply] per reserva i punt actual
        corba = {}
        for f in files(cur, """SELECT simbol, utilitzacio, apy_borrow, apy_supply, es_actual
                               FROM dw.v_corba_vigent ORDER BY simbol, utilitzacio"""):
            c = corba.setdefault(f["simbol"], {"punts": [], "actual": None})
            if f["es_actual"]:
                c["actual"] = [f["utilitzacio"], f["apy_borrow"], f["apy_supply"]]
            else:
                c["punts"].append([f["utilitzacio"], f["apy_borrow"], f["apy_supply"]])

        # Sèrie diària dels darrers 365 dies, en columnes per reserva
        diari = {}
        for f in files(cur, """
            SELECT r.simbol, dd.data, d.utilitzacio_mitjana AS u, d.apy_supply_mitja AS s,
                   d.apy_borrow_mitja AS b, r.u_optima AS uo, r.u_tensio AS ut,
                   d.hores_tensio + d.hores_esgotament AS ht
            FROM dw.f_reserva_dia d
            JOIN dw.d_reserva r USING (reserva_key)
            JOIN dw.d_data dd USING (data_key)
            WHERE dd.data > (SELECT max(instant_utc)::date FROM dw.f_metriques_reserva) - %s
            ORDER BY r.simbol, dd.data""", (DIES_HISTORIC,)):
            s = diari.setdefault(f["simbol"], {k: [] for k in ("data", "u", "s", "b", "uo", "ut", "ht")})
            for k in s:
                s[k].append(f[k])

        episodis = files(cur, """
            SELECT r.simbol, e.inici_utc AS inici, e.durada_hores AS durada, e.utilitzacio_maxima AS u_max,
                   e.liquiditat_usd_minima AS liq_min, e.esgotament
            FROM dw.f_episodi_tensio e JOIN dw.d_reserva r USING (reserva_key)
            WHERE e.inici_utc > (SELECT max(instant_utc) FROM dw.f_metriques_reserva) - interval '365 days'
            ORDER BY e.inici_utc DESC""")

        prima = {}
        for f in files(cur, """
            SELECT simbol, data, prima_risc_defi AS p, rendiment_tresor AS t
            FROM dw.v_prima_risc_diaria
            WHERE data > (SELECT max(instant_utc)::date FROM dw.f_metriques_reserva) - %s
            ORDER BY simbol, data""", (DIES_HISTORIC,)):
            s = prima.setdefault(f["simbol"], {"data": [], "p": [], "t": []})
            for k in s:
                s[k].append(f[k])

        # Índex de risc (K2.8): valor actual amb components, sèrie diària i validació
        index_actual = files(cur, """
            SELECT simbol, data, index_risc, nivell_risc, color_risc,
                   c_proximitat, c_liquiditat, c_cobertura, c_hores_tensio,
                   dies_cobertura, hores_tensio_30d
            FROM dw.v_index_risc_actual ORDER BY index_risc DESC""")
        index_serie = {}
        for f in files(cur, """
            SELECT simbol, data, index_risc AS i FROM dw.v_index_risc_diari
            WHERE data > (SELECT max(instant_utc)::date FROM dw.f_metriques_reserva) - %s
            ORDER BY simbol, data""", (DIES_HISTORIC,)):
            s = index_serie.setdefault(f["simbol"], {"data": [], "i": []})
            s["data"].append(f["data"]); s["i"].append(net(f["i"], 1))
        index_validacio = files(cur, """
            SELECT nivell_risc, dies, pct_dies, prob_tensio_dema, prob_tensio_7d
            FROM dw.v_index_risc_validacio ORDER BY index_minim""")

    dades = {
        "generat": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "darrera_hora": darrera,
        "reserves": reserves, "risc": risc, "comparativa": comparativa, "cost": cost,
        "colateral": colateral, "corba": corba, "diari": diari, "episodis": episodis, "prima": prima,
        "index": {"actual": index_actual, "serie": index_serie, "validacio": index_validacio},
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(dades, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Escrit {OUT} ({OUT.stat().st_size / 1024:.0f} KB), darrera hora {darrera}")


if __name__ == "__main__":
    main()
