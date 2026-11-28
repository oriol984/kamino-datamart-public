"""Càrrega del datamart: de stg a dw (PAC2, apartats 7.2 a 7.4).

Ordre: dimensions -> taules de fets -> taules derivades.

Totes les càrregues són idempotents: cada fila s'identifica per la seva
clau de negoci i, si ja existeix, se substitueix (INSERT ... ON CONFLICT).
Les claus subrogades de les dimensions es conserven entre execucions.
"""
import json
from decimal import Decimal

import config

U64_MAX = Decimal(18446744073709551615)   # valor que l'API fa servir per a «sense límit»
FAR_FUTURE = "9999-12-31 00:00:00+00"

NOMS_MES = ["gener", "febrer", "març", "abril", "maig", "juny", "juliol",
            "agost", "setembre", "octubre", "novembre", "desembre"]
NOMS_DIA = ["dilluns", "dimarts", "dimecres", "dijous", "divendres", "dissabte", "diumenge"]

# Zones de liquiditat (PAC2, taula 3.3)
ZONES = [
    (-1, "Desconeguda", 0, "#BFBFBF", "Sense dades suficients", "No es pot classificar l'hora."),
    (1, "Normal", 1, "#2E7D32", "U ≤ Uopt", "Liquiditat abundant i tipus d'interès moderat."),
    (2, "Pressió", 2, "#F9A825", "Uopt < U ≤ UT",
     "El tipus de borrow creix ràpidament. Zona d'equilibri quan la demanda és alta."),
    (3, "Tensió", 3, "#EF6C00", "UT < U < 99 %",
     "Poca liquiditat. Les retirades grans poden no ser possibles."),
    (4, "Esgotament", 4, "#C62828", "U ≥ 99 %", "Pràcticament no es poden retirar fons."),
]

# Atributs de tipus 2 de D_RESERVA: si en canvia algun, es crea una versió nova
TYPE2 = ["ltv", "liquidation_threshold", "min_liquidation_bonus", "max_liquidation_bonus",
         "borrow_factor", "protocol_take_rate", "host_fixed_rate", "deposit_limit",
         "borrow_limit", "borrow_curve"]


# ---------------------------------------------------------------------
# Utilització òptima a partir de la corba de tipus (PAC2, apartat 3.3.1)
# ---------------------------------------------------------------------

def optimal_utilization(curve):
    """Uopt: punt de la corba on el pendent creix més respecte al tram anterior.

    La corba és una llista de punts [utilització, tipus] units per trams
    rectes. Per a cada punt interior es calcula pendent_després /
    pendent_abans i s'agafa el punt on aquest quocient és màxim.
    Exemple: [[0, 0], [0.95, 0.0551], [1, 0.3634]] -> 0.95.
    """
    if not curve or len(curve) < 3:
        return 1.0
    pts = sorted((float(x), float(y)) for x, y in curve)
    best_x, best_ratio = 1.0, 1.0
    for i in range(1, len(pts) - 1):
        (x0, y0), (x1, y1), (x2, y2) = pts[i - 1], pts[i], pts[i + 1]
        if x1 <= x0 or x2 <= x1:
            continue
        before = (y1 - y0) / (x1 - x0)
        after = (y2 - y1) / (x2 - x1)
        ratio = after / before if before > 0 else (float("inf") if after > 0 else 0)
        if ratio > best_ratio:
            best_x, best_ratio = x1, ratio
    return best_x


def tension_threshold(u_opt):
    """UT: a la meitat del tram final, UT = Uopt + (1 - Uopt) / 2."""
    return u_opt + (1 - u_opt) / 2


# ---------------------------------------------------------------------
# Dimensions
# ---------------------------------------------------------------------

def new_load(cur):
    """Registra l'execució a D_CARREGA i en retorna la clau."""
    n_files = sum(1 for p in config.RAW_DIR.rglob("*") if p.is_file() and p.suffix in (".json", ".csv"))
    cur.execute("""INSERT INTO dw.d_carrega (executat_utc, versio_etl, fitxers_raw, descripcio)
                   VALUES (now(), %s, %s, 'Càrrega des de staging') RETURNING carrega_key""",
                (config.ETL_VERSION, n_files))
    return cur.fetchone()[0]


def load_static_dimensions(cur):
    # Fila «desconegut» de cada dimensió
    for sql in [
        "INSERT INTO dw.d_data (data_key, data) VALUES (-1, NULL)",
        "INSERT INTO dw.d_hora VALUES (-1, 'Desconeguda', 'Desconeguda')",
        "INSERT INTO dw.d_mercat (mercat_key, adreca, nom) VALUES (-1, 'DESCONEGUT', 'Desconegut')",
        "INSERT INTO dw.d_actiu (actiu_key, adreca_mint, simbol, tipus) VALUES (-1, 'DESCONEGUT', '?', 'Desconegut')",
        "INSERT INTO dw.d_serie (serie_key, codi, nom) VALUES (-1, 'DESCONEGUDA', 'Desconeguda')",
        "INSERT INTO dw.d_carrega (carrega_key, executat_utc, descripcio) VALUES (-1, '1900-01-01', 'Desconeguda')",
        f"INSERT INTO dw.d_reserva (reserva_key, adreca, simbol, valid_des_de, valid_fins_a, es_vigent) "
        f"VALUES (-1, 'DESCONEGUDA', '?', '1900-01-01', '{FAR_FUTURE}', false)",
    ]:
        cur.execute(sql + " ON CONFLICT DO NOTHING")

    # D_DATA: del 2023 al 2030
    cur.execute("""
        INSERT INTO dw.d_data
        SELECT to_char(d, 'YYYYMMDD')::int, d,
               extract(year FROM d), extract(quarter FROM d), extract(month FROM d),
               (%(mesos)s::text[])[extract(month FROM d)], to_char(d, 'YYYY-MM'),
               extract(week FROM d), extract(day FROM d), extract(isodow FROM d),
               (%(dies)s::text[])[extract(isodow FROM d)], extract(isodow FROM d) >= 6
        FROM generate_series('2023-01-01'::date, '2030-12-31'::date, '1 day') AS d
        ON CONFLICT (data_key) DO NOTHING
    """, {"mesos": NOMS_MES, "dies": NOMS_DIA})

    # D_HORA
    for h in range(24):
        franja = "matinada" if h < 6 else "matí" if h < 12 else "tarda" if h < 18 else "nit"
        cur.execute("""INSERT INTO dw.d_hora VALUES (%s, %s, %s)
                       ON CONFLICT (hora_key) DO UPDATE SET hora = EXCLUDED.hora, franja = EXCLUDED.franja""",
                    (h, f"{h:02d}:00", franja))

    # D_ZONA
    for z in ZONES:
        cur.execute("""INSERT INTO dw.d_zona VALUES (%s, %s, %s, %s, %s, %s)
                       ON CONFLICT (zona_key) DO UPDATE SET nom = EXCLUDED.nom, ordre = EXCLUDED.ordre,
                       color = EXCLUDED.color, condicio = EXCLUDED.condicio, descripcio = EXCLUDED.descripcio""", z)

    # D_SERIE
    for codi, (nom, unitat, base) in config.FRED_META.items():
        cur.execute("""INSERT INTO dw.d_serie (codi, nom, unitat, base) VALUES (%s, %s, %s, %s)
                       ON CONFLICT (codi) DO UPDATE SET nom = EXCLUDED.nom, unitat = EXCLUDED.unitat,
                       base = EXCLUDED.base""", (codi, nom, unitat, base))


def load_markets_assets(cur):
    # D_MERCAT (tipus 1: se sobreescriu)
    cur.execute("SELECT market_address, name, description, is_primary FROM stg.markets")
    for addr, name, desc, primary in cur.fetchall():
        cur.execute("""INSERT INTO dw.d_mercat (adreca, nom, nom_api, descripcio, es_principal)
                       VALUES (%s, %s, %s, %s, %s)
                       ON CONFLICT (adreca) DO UPDATE SET nom = EXCLUDED.nom, nom_api = EXCLUDED.nom_api,
                       descripcio = EXCLUDED.descripcio, es_principal = EXCLUDED.es_principal""",
                    (addr, config.MARKET_NAMES.get(addr, name), name, desc, primary))

    # D_ACTIU (tipus 1): darrer símbol i decimals de cada token
    types = {k.upper(): v for k, v in config.ASSET_TYPE.items()}
    cur.execute("""SELECT DISTINCT ON (mint_address) mint_address, symbol, decimals
                   FROM stg.reserve_metrics ORDER BY mint_address, ts_utc DESC""")
    for mint, symbol, decimals in cur.fetchall():
        cur.execute("""INSERT INTO dw.d_actiu (adreca_mint, simbol, decimals, tipus)
                       VALUES (%s, %s, %s, %s)
                       ON CONFLICT (adreca_mint) DO UPDATE SET simbol = EXCLUDED.simbol,
                       decimals = EXCLUDED.decimals, tipus = EXCLUDED.tipus""",
                    (mint, symbol, decimals, types.get((symbol or "").upper(), "Altres")))


def to_units(raw_limit, decimals):
    """Converteix un límit de l'API (unitats mínimes) a unitats de l'actiu."""
    if raw_limit is None:
        return None
    if raw_limit >= U64_MAX:
        return None  # sense límit
    return raw_limit / (Decimal(10) ** (decimals or 0))


def load_reserve_scd2(cur):
    """D_RESERVA com a dimensió de variació lenta de tipus 2.

    Es recorre l'històric de cada reserva hora a hora i es crea una versió
    cada vegada que canvia algun atribut de tipus 2. Les versions es
    calculen sempre igual a partir del staging, de manera que la mateixa
    versió conserva la seva clau subrogada entre execucions.
    """
    role_by_addr = {addr: config.RESERVE_ROLE.get(sym) for sym, addr in config.RESERVES.items()}
    cur.execute(f"""SELECT reserve_address, ts_utc, symbol, decimals, {', '.join(TYPE2)}
                    FROM stg.reserve_metrics ORDER BY reserve_address, ts_utc""")
    rows = cur.fetchall()

    versions = []          # (adreca, inici, fi, valors...)
    current = None
    for r in rows:
        addr, ts, symbol, decimals = r[0], r[1], r[2], r[3]
        attrs = tuple(json.dumps(v) if isinstance(v, (list, dict)) else v for v in r[4:])
        if current is None or current["addr"] != addr or current["attrs"] != attrs:
            if current is not None and current["addr"] == addr:
                current["end"] = ts            # es tanca la versió anterior
            current = {"addr": addr, "start": ts, "end": None, "attrs": attrs,
                       "symbol": symbol, "decimals": decimals}
            versions.append(current)
        current["symbol"] = symbol             # tipus 1: darrer valor

    last_symbol = {v["addr"]: v["symbol"] for v in versions}
    n_by_addr = {}
    for v in versions:
        n_by_addr[v["addr"]] = n_by_addr.get(v["addr"], 0) + 1
        a = dict(zip(TYPE2, v["attrs"]))
        curve = json.loads(a["borrow_curve"]) if a["borrow_curve"] else None
        u_opt = optimal_utilization(curve)
        cur.execute("""
            INSERT INTO dw.d_reserva (adreca, simbol, rol_comparativa, mercat_adreca,
                valid_des_de, valid_fins_a, es_vigent, num_versio, ltv_maxim, llindar_liquidacio,
                bonus_liquidacio_min, bonus_liquidacio_max, borrow_factor, comissio_protocol,
                tipus_fix_host, limit_diposit, limit_prestec, corba_tipus, u_optima, u_tensio)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (adreca, valid_des_de) DO UPDATE SET
                simbol = EXCLUDED.simbol, rol_comparativa = EXCLUDED.rol_comparativa,
                valid_fins_a = EXCLUDED.valid_fins_a, es_vigent = EXCLUDED.es_vigent,
                num_versio = EXCLUDED.num_versio, ltv_maxim = EXCLUDED.ltv_maxim,
                llindar_liquidacio = EXCLUDED.llindar_liquidacio,
                bonus_liquidacio_min = EXCLUDED.bonus_liquidacio_min,
                bonus_liquidacio_max = EXCLUDED.bonus_liquidacio_max,
                borrow_factor = EXCLUDED.borrow_factor, comissio_protocol = EXCLUDED.comissio_protocol,
                tipus_fix_host = EXCLUDED.tipus_fix_host, limit_diposit = EXCLUDED.limit_diposit,
                limit_prestec = EXCLUDED.limit_prestec, corba_tipus = EXCLUDED.corba_tipus,
                u_optima = EXCLUDED.u_optima, u_tensio = EXCLUDED.u_tensio
        """, (v["addr"], last_symbol[v["addr"]], role_by_addr.get(v["addr"]), config.MARKET,
              v["start"], v["end"] or FAR_FUTURE, v["end"] is None, n_by_addr[v["addr"]],
              a["ltv"], a["liquidation_threshold"], a["min_liquidation_bonus"],
              a["max_liquidation_bonus"], a["borrow_factor"], a["protocol_take_rate"],
              a["host_fixed_rate"], to_units(a["deposit_limit"], v["decimals"]),
              to_units(a["borrow_limit"], v["decimals"]), a["borrow_curve"],
              u_opt, tension_threshold(u_opt)))
    return versions


# ---------------------------------------------------------------------
# Taules de fets
# ---------------------------------------------------------------------

def load_reserve_facts(cur, carrega_key):
    """F_METRIQUES_RESERVA: una fila per reserva i hora."""
    cur.execute("""
        INSERT INTO dw.f_metriques_reserva AS f
        SELECT s.reserve_address,
               to_char(s.hora, 'YYYYMMDD')::int,
               extract(hour FROM s.hora)::smallint,
               coalesce(r.reserva_key, -1),
               coalesce(a.actiu_key, -1),
               coalesce(m.mercat_key, -1),
               CASE WHEN s.u IS NULL OR r.u_optima IS NULL THEN -1
                    WHEN s.u >= 0.99         THEN 4   -- esgotament
                    WHEN s.u >  r.u_tensio   THEN 3   -- tensió
                    WHEN s.u >  r.u_optima   THEN 2   -- pressió
                    ELSE 1 END,                       -- normal
               %(carrega)s,
               s.ts_utc,
               s.total_supply, s.total_borrows, s.total_supply - s.total_borrows, s.u,
               s.deposit_tvl, s.borrow_tvl, s.deposit_tvl - s.borrow_tvl,
               s.supply_apy, s.borrow_apy, s.price_usd, s.oracle_price_usd,
               s.exchange_rate, s.mint_total_supply, s.accumulated_fees,
               'OK'
        FROM (
            SELECT DISTINCT ON (reserve_address, date_trunc('hour', ts_utc))
                   *, date_trunc('hour', ts_utc) AS hora,
                   CASE WHEN total_supply > 0
                        THEN (total_borrows / total_supply)::double precision END AS u
            FROM stg.reserve_metrics
            ORDER BY reserve_address, date_trunc('hour', ts_utc), ts_utc DESC
        ) s
        LEFT JOIN dw.d_reserva r ON r.adreca = s.reserve_address
                                AND s.ts_utc >= r.valid_des_de AND s.ts_utc < r.valid_fins_a
        LEFT JOIN dw.d_actiu  a ON a.adreca_mint = s.mint_address
        LEFT JOIN dw.d_mercat m ON m.adreca = %(market)s
        ON CONFLICT (adreca_reserva, data_key, hora_key) DO UPDATE SET
            reserva_key = EXCLUDED.reserva_key, actiu_key = EXCLUDED.actiu_key,
            mercat_key = EXCLUDED.mercat_key, zona_key = EXCLUDED.zona_key,
            carrega_key = EXCLUDED.carrega_key, instant_utc = EXCLUDED.instant_utc,
            diposit = EXCLUDED.diposit, prestat = EXCLUDED.prestat,
            liquiditat = EXCLUDED.liquiditat, utilitzacio = EXCLUDED.utilitzacio,
            diposit_usd = EXCLUDED.diposit_usd, prestat_usd = EXCLUDED.prestat_usd,
            liquiditat_usd = EXCLUDED.liquiditat_usd, apy_supply = EXCLUDED.apy_supply,
            apy_borrow = EXCLUDED.apy_borrow, preu_usd = EXCLUDED.preu_usd,
            preu_oracle_usd = EXCLUDED.preu_oracle_usd, exchange_rate = EXCLUDED.exchange_rate,
            ktokens_circulants = EXCLUDED.ktokens_circulants,
            comissions_acumulades = EXCLUDED.comissions_acumulades
    """, {"carrega": carrega_key, "market": config.MARKET})
    return cur.rowcount


def load_market_facts(cur, carrega_key):
    """F_METRIQUES_MERCAT: instant arrodonit a l'hora més propera."""
    cur.execute("""
        INSERT INTO dw.f_metriques_mercat AS f
        SELECT coalesce(m.mercat_key, -1),
               to_char(s.hora, 'YYYYMMDD')::int, extract(hour FROM s.hora)::smallint,
               %(carrega)s, s.ts_utc, s.deposit_tvl, s.borrow_tvl, s.obligations
        FROM (
            SELECT DISTINCT ON (market_address, date_trunc('hour', ts_utc + interval '30 minutes'))
                   *, date_trunc('hour', ts_utc + interval '30 minutes') AS hora
            FROM stg.market_metrics
            ORDER BY market_address, date_trunc('hour', ts_utc + interval '30 minutes'), ts_utc DESC
        ) s
        LEFT JOIN dw.d_mercat m ON m.adreca = s.market_address
        ON CONFLICT (mercat_key, data_key, hora_key) DO UPDATE SET
            carrega_key = EXCLUDED.carrega_key, instant_utc = EXCLUDED.instant_utc,
            diposit_usd = EXCLUDED.diposit_usd, prestat_usd = EXCLUDED.prestat_usd,
            obligacions = EXCLUDED.obligacions
    """, {"carrega": carrega_key})
    return cur.rowcount


def load_external_facts(cur, carrega_key):
    """F_REFERENCIA_EXTERNA: un valor per dia. Els caps de setmana i festius
    reben el darrer valor disponible i es marquen com a imputats."""
    cur.execute("""
        INSERT INTO dw.f_referencia_externa AS f
        SELECT d.serie_key, to_char(g.dia, 'YYYYMMDD')::int, %(carrega)s,
               v.value / 100.0, (v.obs_date <> g.dia)
        FROM dw.d_serie d
        CROSS JOIN generate_series('2023-01-01'::date,
                                   (SELECT max(ts_utc)::date FROM stg.reserve_metrics),
                                   '1 day') AS g(dia)
        CROSS JOIN LATERAL (
            SELECT obs_date, value FROM stg.fred
            WHERE serie = d.codi AND obs_date <= g.dia AND value IS NOT NULL
            ORDER BY obs_date DESC LIMIT 1
        ) v
        WHERE d.serie_key <> -1
        ON CONFLICT (serie_key, data_key) DO UPDATE SET
            carrega_key = EXCLUDED.carrega_key, rendiment = EXCLUDED.rendiment,
            imputat = EXCLUDED.imputat
    """, {"carrega": carrega_key})
    return cur.rowcount



# ---------------------------------------------------------------------
# Controls de qualitat (PAC2, taula 7.2). Els registres es marquen,
# no s'eliminen (RF4). Les taules derivades exclouen els marcats com a
# RANG o PIC; COHERENCIA només afecta els imports en dòlars.
# ---------------------------------------------------------------------

VALID = "(indicador_qualitat NOT LIKE '%%RANG%%' AND indicador_qualitat NOT LIKE '%%PIC%%')"

QUALITY_RULES = {
    # Rang: U entre 0 i 1; APY i volums no negatius. Es tolera U fins a 1,01:
    # quan una reserva s'esgota, els interessos acumulats poden fer que el
    # deute superi lleugerament el dipòsit (p. ex. USDC el 30/10/2026)
    "RANG": """utilitzacio < 0 OR utilitzacio > 1.01 OR apy_supply < 0 OR apy_borrow < 0
               OR diposit < 0 OR prestat < 0""",
    # Pic aïllat d'APY de borrow: 2 punts per sobre de les dues hores veïnes
    # sense que la utilització hagi canviat (si U també puja, el pic és la
    # reacció normal de la corba de tipus i no un error)
    "PIC_APY": """apy_borrow - apy_anterior >= 0.02 AND apy_borrow - apy_seguent >= 0.02
                  AND abs(utilitzacio - u_anterior) < 0.001 AND abs(utilitzacio - u_seguent) < 0.001""",
    # Salt d'utilització (>= 5 punts) que reverteix l'hora següent (<= 1 punt)
    "PIC_U": """abs(utilitzacio - u_anterior) >= 0.05 AND abs(u_seguent - u_anterior) <= 0.01""",
    # Coherència: dipòsit en dòlars = unitats × preu (tolerància de l'1 %)
    "COHERENCIA": """diposit > 0 AND abs(diposit_usd - diposit * preu_usd) > 0.01 * diposit_usd""",
}


def apply_quality(cur):
    """Marca els registres de F_METRIQUES_RESERVA que no superen els controls."""
    cur.execute("UPDATE dw.f_metriques_reserva SET indicador_qualitat = 'OK' WHERE indicador_qualitat <> 'OK'")
    cols = ",\n".join(f"CASE WHEN {rule} THEN '{name}' END" for name, rule in QUALITY_RULES.items())
    cur.execute(f"""
        WITH v AS (
            SELECT adreca_reserva, data_key, hora_key, utilitzacio, apy_supply, apy_borrow,
                   diposit, prestat, diposit_usd, preu_usd,
                   -- veïns només si són exactament l'hora anterior i la següent
                   CASE WHEN instant_utc - lag(instant_utc) OVER w <= interval '1 hour 5 minutes'
                        THEN lag(apy_borrow) OVER w END AS apy_anterior,
                   CASE WHEN lead(instant_utc) OVER w - instant_utc <= interval '1 hour 5 minutes'
                        THEN lead(apy_borrow) OVER w END AS apy_seguent,
                   CASE WHEN instant_utc - lag(instant_utc) OVER w <= interval '1 hour 5 minutes'
                        THEN lag(utilitzacio) OVER w END AS u_anterior,
                   CASE WHEN lead(instant_utc) OVER w - instant_utc <= interval '1 hour 5 minutes'
                        THEN lead(utilitzacio) OVER w END AS u_seguent
            FROM dw.f_metriques_reserva
            WINDOW w AS (PARTITION BY adreca_reserva ORDER BY instant_utc)
        ), flags AS (
            SELECT adreca_reserva, data_key, hora_key,
                   concat_ws(',', {cols}) AS flag
            FROM v
        )
        UPDATE dw.f_metriques_reserva f SET indicador_qualitat = flags.flag
        FROM flags
        WHERE flags.flag <> '' AND f.adreca_reserva = flags.adreca_reserva
          AND f.data_key = flags.data_key AND f.hora_key = flags.hora_key
    """)
    counts = {}
    for name in QUALITY_RULES:
        cur.execute("SELECT count(*) FROM dw.f_metriques_reserva WHERE indicador_qualitat LIKE %s",
                    (f"%{name}%",))
        counts[name] = cur.fetchone()[0]
    # Completitud: dies amb menys de 24 hores (sense comptar el primer dia de cada reserva)
    cur.execute("""
        SELECT count(*) FROM (
            SELECT adreca_reserva, data_key, count(*) AS n,
                   min(data_key) OVER (PARTITION BY adreca_reserva) AS primer
            FROM dw.f_metriques_reserva GROUP BY adreca_reserva, data_key
        ) d WHERE n < 24 AND data_key <> primer""")
    counts["DIES_INCOMPLETS"] = cur.fetchone()[0]
    return counts

# ---------------------------------------------------------------------
# Taules derivades (es recalculen senceres: són petites)
# ---------------------------------------------------------------------

def load_daily(cur, carrega_key):
    """F_RESERVA_DIA: agregat diari de F_METRIQUES_RESERVA."""
    cur.execute("TRUNCATE dw.f_reserva_dia")
    cur.execute(f"""
        INSERT INTO dw.f_reserva_dia
        WITH h AS (
            SELECT f.*, row_number() OVER (PARTITION BY adreca_reserva, data_key
                                           ORDER BY hora_key DESC) AS darrera
            FROM dw.f_metriques_reserva f
            WHERE {VALID}
        ), d AS (
            SELECT adreca_reserva, data_key,
                   max(reserva_key) FILTER (WHERE darrera = 1) AS reserva_key,
                   max(actiu_key)  AS actiu_key,
                   max(mercat_key) AS mercat_key,
                   count(*) AS hores_registrades,
                   count(*) FILTER (WHERE zona_key = 1) AS hores_normal,
                   count(*) FILTER (WHERE zona_key = 2) AS hores_pressio,
                   count(*) FILTER (WHERE zona_key = 3) AS hores_tensio,
                   count(*) FILTER (WHERE zona_key = 4) AS hores_esgotament,
                   avg(utilitzacio) AS u_mitjana, min(utilitzacio) AS u_min, max(utilitzacio) AS u_max,
                   avg(apy_supply) AS apy_supply, avg(apy_borrow) AS apy_borrow,
                   max(diposit)     FILTER (WHERE darrera = 1) AS diposit,
                   max(prestat)     FILTER (WHERE darrera = 1) AS prestat,
                   max(diposit_usd) FILTER (WHERE darrera = 1) AS diposit_usd,
                   max(prestat_usd) FILTER (WHERE darrera = 1) AS prestat_usd,
                   min(liquiditat_usd) AS liquiditat_usd_min,
                   max(preu_usd)    FILTER (WHERE darrera = 1) AS preu
            FROM h GROUP BY adreca_reserva, data_key
        )
        SELECT adreca_reserva, data_key, reserva_key, actiu_key, mercat_key, %(carrega)s,
               hores_registrades, hores_normal, hores_pressio, hores_tensio, hores_esgotament,
               u_mitjana, u_min, u_max, apy_supply, apy_borrow,
               diposit, prestat, diposit_usd, prestat_usd, liquiditat_usd_min,
               diposit - lag(diposit) OVER w,
               prestat - lag(prestat) OVER w,
               preu,
               (preu / nullif(lag(preu) OVER w, 0) - 1)::double precision
        FROM d
        WINDOW w AS (PARTITION BY adreca_reserva ORDER BY data_key)
    """, {"carrega": carrega_key})
    return cur.rowcount


def load_episodes(cur, carrega_key):
    """F_EPISODI_TENSIO: hores consecutives amb U > UT (zona de tensió o
    d'esgotament). Si falta una sola hora entre dues hores en tensió,
    l'episodi es considera continu (PAC2, apartat 6.4.1)."""
    cur.execute("TRUNCATE dw.f_episodi_tensio RESTART IDENTITY")
    cur.execute(f"""
        INSERT INTO dw.f_episodi_tensio (adreca_reserva, reserva_key, actiu_key, mercat_key,
            data_inici_key, hora_inici_key, data_fi_key, hora_fi_key, carrega_key,
            inici_utc, fi_utc, durada_hores, hores_registrades, utilitzacio_maxima,
            liquiditat_usd_minima, esgotament, obert)
        WITH t AS (
            SELECT adreca_reserva, reserva_key, actiu_key, mercat_key, zona_key,
                   utilitzacio, liquiditat_usd,
                   date_trunc('hour', instant_utc) AS hora,
                   zona_key IN (3, 4) AS en_tensio,
                   lag(date_trunc('hour', instant_utc)) OVER w AS hora_anterior,
                   lag(zona_key IN (3, 4)) OVER w AS anterior_en_tensio,
                   max(date_trunc('hour', instant_utc)) OVER (PARTITION BY adreca_reserva) AS darrera_hora
            FROM dw.f_metriques_reserva
            WHERE {VALID}
            WINDOW w AS (PARTITION BY adreca_reserva ORDER BY instant_utc)
        ), g AS (
            -- Un grup nou cada vegada que canvia l'estat o hi ha un forat de més d'una hora
            SELECT *, sum(CASE WHEN hora_anterior IS NULL
                                 OR en_tensio IS DISTINCT FROM anterior_en_tensio
                                 OR hora - hora_anterior > interval '2 hours'
                               THEN 1 ELSE 0 END)
                      OVER (PARTITION BY adreca_reserva ORDER BY hora) AS grup
            FROM t
        )
        SELECT adreca_reserva,
               (array_agg(reserva_key ORDER BY hora))[1],
               max(actiu_key), max(mercat_key),
               to_char(min(hora), 'YYYYMMDD')::int, extract(hour FROM min(hora))::smallint,
               to_char(max(hora), 'YYYYMMDD')::int, extract(hour FROM max(hora))::smallint,
               %(carrega)s,
               min(hora), max(hora),
               (extract(epoch FROM max(hora) - min(hora)) / 3600)::int + 1,
               count(*), max(utilitzacio), min(liquiditat_usd),
               bool_or(zona_key = 4),
               max(hora) = max(darrera_hora)
        FROM g
        WHERE en_tensio
        GROUP BY adreca_reserva, grup
    """, {"carrega": carrega_key})
    return cur.rowcount


def cleanup_versions(cur, versions):
    """Esborra versions de D_RESERVA que ja no surten del staging i que cap
    fet no utilitza (només passa si l'API corregeix dades antigues)."""
    keep = {(v["addr"], v["start"]) for v in versions}
    cur.execute("SELECT reserva_key, adreca, valid_des_de FROM dw.d_reserva WHERE reserva_key <> -1")
    stale = [k for k, a, s in cur.fetchall() if (a, s) not in keep]
    for k in stale:
        cur.execute("""DELETE FROM dw.d_reserva r WHERE reserva_key = %s
                       AND NOT EXISTS (SELECT 1 FROM dw.f_metriques_reserva f WHERE f.reserva_key = r.reserva_key)""", (k,))
    return len(stale)


def run(conn):
    """Carrega tot el datamart. Retorna (carrega_key, recomptes)."""
    counts = {}
    with conn.cursor() as cur:
        cur.execute("SET TIME ZONE 'UTC'")
        load_static_dimensions(cur)
        carrega_key = new_load(cur)
        load_markets_assets(cur)
        versions = load_reserve_scd2(cur)
        counts["dw.d_reserva (versions)"] = len(versions)
        counts["dw.f_metriques_reserva"] = load_reserve_facts(cur, carrega_key)
        quality = apply_quality(cur)
        counts["dw.f_metriques_mercat"] = load_market_facts(cur, carrega_key)
        counts["dw.f_referencia_externa"] = load_external_facts(cur, carrega_key)
        counts["dw.f_reserva_dia"] = load_daily(cur, carrega_key)
        counts["dw.f_episodi_tensio"] = load_episodes(cur, carrega_key)
        cleanup_versions(cur, versions)
    conn.commit()
    return carrega_key, counts, quality
