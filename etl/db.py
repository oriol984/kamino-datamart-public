"""Connexió a PostgreSQL i execució de fitxers SQL."""
import os
from pathlib import Path

import psycopg

import config


def _read_env_file():
    """Llegeix el fitxer .env de l'arrel del projecte (CLAU=valor)."""
    env = {}
    path = config.ROOT / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    return env


def connect():
    env = _read_env_file()
    params = dict(config.DB)
    # Les variables d'entorn tenen prioritat (útil per a proves)
    params["host"] = os.environ.get("PGHOST", params["host"])
    params["port"] = int(os.environ.get("PGPORT", params["port"]))
    password = os.environ.get("POSTGRES_PASSWORD", env.get("POSTGRES_PASSWORD"))
    if password:
        params["password"] = password
    return psycopg.connect(**params)


def run_sql_file(conn, path: Path):
    with conn.cursor() as cur:
        cur.execute(path.read_text(encoding="utf-8"))
    conn.commit()


def create_schema(conn):
    """Crea (si no existeixen) les taules de stg i dw."""
    ddl_dir = config.ROOT / "sql" / "ddl"
    for path in sorted(ddl_dir.glob("*.sql")):
        run_sql_file(conn, path)
