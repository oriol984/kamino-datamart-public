"""Procés ETL complet: extracció -> staging -> datamart.

Ús:
    python etl/run_etl.py              # extreu les dades noves i ho carrega tot
    python etl/run_etl.py --no-extract # només torna a carregar des de data/raw

És el procés que s'executarà cada dia (càrrega diària, PAC2 apartat 7.2).
Com que totes les passes són idempotents, es pot tornar a executar sense
duplicar dades.
"""
import argparse
import subprocess
import sys
import time
from datetime import datetime, timezone

import config
import db
import load_dw
import stage


def log(conn, carrega_key, pas, inici, files=None, estat="OK", missatge=None):
    with conn.cursor() as cur:
        cur.execute("""INSERT INTO stg.etl_log (carrega_key, pas, inici_utc, fi_utc, files, estat, missatge)
                       VALUES (%s, %s, %s, now(), %s, %s, %s)""",
                    (carrega_key, pas, inici, files, estat, missatge))
    conn.commit()


def main():
    parser = argparse.ArgumentParser(description="ETL del datamart de Kamino")
    parser.add_argument("--no-extract", action="store_true",
                        help="no descarrega res; carrega a partir de data/raw")
    args = parser.parse_args()
    t0 = time.time()

    if not args.no_extract:
        print("== 1. Extracció")
        subprocess.run([sys.executable, str(config.ROOT / "etl" / "extract.py")], check=True)

    with db.connect() as conn:
        db.create_schema(conn)

        print("== 2. Staging")
        inici = datetime.now(timezone.utc)
        counts = stage.run(conn)
        for t, n in counts.items():
            print(f"   {t:28s} {n:>8,} files")
        log(conn, None, "staging", inici, sum(counts.values()))

        print("== 3. Datamart")
        inici = datetime.now(timezone.utc)
        try:
            carrega_key, counts, quality = load_dw.run(conn)
        except Exception as e:
            conn.rollback()
            log(conn, None, "datamart", inici, estat="ERROR", missatge=str(e)[:500])
            raise
        for t, n in counts.items():
            print(f"   {t:28s} {n:>8,} files")
        log(conn, carrega_key, "datamart", inici, sum(counts.values()))

        print("== 4. Controls de qualitat (registres marcats, no eliminats)")
        for regla, n in quality.items():
            print(f"   {regla:28s} {n:>8,}")
        with conn.cursor() as cur:
            cur.execute("""INSERT INTO stg.etl_log (carrega_key, pas, inici_utc, fi_utc, incidencies, estat, missatge)
                           VALUES (%s, 'qualitat', now(), now(), %s, 'OK', %s)""",
                        (carrega_key, sum(quality.values()), str(quality)))
        conn.commit()

    print(f"Fet en {time.time() - t0:.0f} s (càrrega {carrega_key}).")


if __name__ == "__main__":
    main()
