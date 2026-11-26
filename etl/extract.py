"""Extracció: descarrega les dades de les fonts i les desa sense modificar
a l'àrea de staging (data/raw). Tasca 3.2 de la planificació.

Què descarrega:
  1. Llista de mercats i estat actual de les reserves (snapshot del dia).
  2. Històric horari de cada reserva de config.RESERVES, un fitxer per mes.
  3. Històric horari del mercat (volums totals), un fitxer per mes.
  4. Sèries de FRED (rendiment de les lletres del Tresor).

És idempotent i es pot tornar a executar: els mesos tancats que ja estan
descarregats (AAAA-MM.json) no es tornen a demanar. El mes en curs es desa
com a AAAA-MM.partial.json i es torna a descarregar a cada execució, fins a
les 00:00 UTC d'avui (només dies complets, RF2).

Ús:
    python etl/extract.py              # tot
    python etl/extract.py --only USDC  # només una reserva (per provar)
"""
import argparse
import csv
import json
import time
from datetime import datetime, timedelta, timezone

import requests

import config

RAW = config.RAW_DIR
session = requests.Session()


# ---------- utilitats ----------

def get(url, params=None, as_json=True):
    """GET amb reintents i espera creixent (1 s, 2 s, 4 s)."""
    for attempt in range(1, config.MAX_RETRIES + 1):
        try:
            r = session.get(url, params=params, timeout=config.TIMEOUT)
            r.raise_for_status()
            time.sleep(config.PAUSE)
            return r.json() if as_json else r.text
        except requests.RequestException as e:
            if attempt == config.MAX_RETRIES:
                raise
            wait = 2 ** (attempt - 1)
            print(f"   ! error ({e}); reintent {attempt}/{config.MAX_RETRIES - 1} en {wait} s")
            time.sleep(wait)


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def months(start, end):
    """Finestres mensuals [inici, fi) entre start i end.

    Retorna també si el mes és complet (no l'ha retallat la data final).
    """
    cur = start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while cur < end:
        nxt = (cur + timedelta(days=32)).replace(day=1)
        yield cur, min(nxt, end), nxt <= end
        cur = nxt


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def log_run(rows):
    """Registre de cada execució (traçabilitat, RNF4)."""
    path = RAW / "_log" / "extract_runs.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["executat_utc", "font", "element", "periode", "registres", "fitxer"])
        w.writerows(rows)


# ---------- passos ----------

def snapshot_current(today, run_rows):
    """Estat actual: llista de mercats i reserves del mercat principal."""
    day = today.strftime("%Y-%m-%d")

    markets = get(f"{config.KAMINO_API}/v2/kamino-market")
    p = RAW / "kamino" / "markets" / f"{day}.json"
    save_json(p, markets)
    run_rows.append([iso(datetime.now(timezone.utc)), "kamino", "markets", day, len(markets), p.name])

    reserves = get(f"{config.KAMINO_API}/kamino-market/{config.MARKET}/reserves/metrics")
    p = RAW / "kamino" / "reserves_current" / f"{day}.json"
    save_json(p, reserves)
    run_rows.append([iso(datetime.now(timezone.utc)), "kamino", "reserves_current", day, len(reserves), p.name])
    return reserves


def check_reserves(current, wanted):
    """Comprova que cada adreça configurada existeix i té el símbol esperat."""
    by_addr = {r["reserve"]: r["liquidityToken"] for r in current}
    ok = True
    for symbol, addr in wanted.items():
        found = by_addr.get(addr)
        if found is None:
            print(f"  ✗ {symbol}: l'adreça {addr} no és al mercat")
            ok = False
        elif found.upper() != symbol.upper():
            print(f"  ✗ {symbol}: l'adreça {addr} correspon a {found}")
            ok = False
        else:
            print(f"  ✓ {symbol}: {addr}")
    if not ok:
        raise SystemExit("Revisa config.RESERVES abans de continuar.")


def download_history(kind, name, url, end, run_rows):
    """Descarrega un històric horari per mesos.

    kind: 'reserve_history' o 'market_history'; name: subcarpeta.
    """
    folder = RAW / "kamino" / kind / name
    for start, stop, complete in months(config.HISTORY_START, end):
        month = start.strftime("%Y-%m")
        path = folder / f"{month}.json"                # mes complet
        partial = folder / f"{month}.partial.json"     # mes en curs
        if complete and path.exists():
            continue  # mes tancat ja descarregat: no es torna a demanar
        data = get(url, {"start": iso(start), "end": iso(stop), "frequency": "hour"})
        if complete:
            save_json(path, data)
            if partial.exists():
                partial.unlink()  # el mes ja és complet: fora la versió parcial
        else:
            save_json(partial, data)
            path = partial
        n = len(data.get("history", [])) if isinstance(data, dict) else len(data)
        run_rows.append([iso(datetime.now(timezone.utc)), "kamino", f"{kind}/{name}", month, n, path.name])
        print(f"   {name} {month}: {n} registres")


def download_fred(today, run_rows):
    day = today.strftime("%Y-%m-%d")
    for serie in config.FRED_SERIES:
        text = get(config.FRED_CSV.format(serie=serie), as_json=False)
        p = RAW / "fred" / serie / f"{day}.csv"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        n = max(text.count("\n") - 1, 0)
        run_rows.append([iso(datetime.now(timezone.utc)), "fred", serie, day, n, p.name])
        print(f"   FRED {serie}: {n} registres")


# ---------- programa principal ----------

def main():
    parser = argparse.ArgumentParser(description="Extracció de dades cap a staging")
    parser.add_argument("--only", help="símbol d'una sola reserva (per provar)")
    args = parser.parse_args()

    # Només dies complets: fins a les 00:00 UTC d'avui
    now = datetime.now(timezone.utc)
    end = now.replace(hour=0, minute=0, second=0, microsecond=0)
    reserves = config.RESERVES
    if args.only:
        reserves = {k: v for k, v in reserves.items() if k.upper() == args.only.upper()}
        if not reserves:
            raise SystemExit(f"{args.only} no és a config.RESERVES")

    run_rows = []
    try:
        print("1. Estat actual del mercat")
        current = snapshot_current(end, run_rows)
        check_reserves(current, reserves)

        print("2. Històric horari de les reserves")
        for symbol, addr in reserves.items():
            url = f"{config.KAMINO_API}/kamino-market/{config.MARKET}/reserves/{addr}/metrics/history"
            download_history("reserve_history", f"{symbol}_{addr}", url, end, run_rows)

        if not args.only:
            print("3. Històric horari del mercat")
            url = f"{config.KAMINO_API}/kamino-market/{config.MARKET}/metrics/history"
            download_history("market_history", config.MARKET, url, end, run_rows)

            print("4. FRED")
            download_fred(end, run_rows)
    finally:
        log_run(run_rows)
    print(f"Fet. {len(run_rows)} fitxers desats a {RAW}")


if __name__ == "__main__":
    main()
