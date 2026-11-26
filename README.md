# Datamart Kamino Lend (TFG · Business Intelligence · UOC)

Datamart per a l'anàlisi dels mercats de préstec de Kamino (Solana).

## Estructura

- `docker-compose.yml`: base de dades PostgreSQL
- `sql/init/`: scripts que s'executen en crear la base de dades
- `etl/`: processos d'extracció, transformació i càrrega (Python)
- `data/raw/`: staging, respostes originals de l'API (no es pugen al repositori)

## Posada en marxa

1. Instal·lar Docker Desktop.
2. Copiar `.env.example` com a `.env` i canviar-hi la contrasenya.
3. `docker compose up -d`
4. Comprovar: `docker exec -it kamino_dw psql -U kamino -d kamino -c "\dn"` (han d'aparèixer `stg` i `dw`).
5. Entorn de Python:
   ```
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r etl\requirements.txt
   ```
6. Executar l'ETL complet: `python etl\run_etl.py`
   (amb `--no-extract` només es torna a carregar des de `data/raw`, sense descarregar res).

## ETL

| Fitxer | Què fa |
|---|---|
| `etl/config.py` | Configuració: reserves, fonts, base de dades |
| `etl/extract.py` | Extracció: API de Kamino i FRED -> `data/raw` (JSON/CSV originals) |
| `etl/stage.py` | Staging: `data/raw` -> esquema `stg` (correspondència de camps) |
| `etl/load_dw.py` | Datamart: `stg` -> esquema `dw` (dimensions, SCD2, fets, derivades) |
| `etl/run_etl.py` | Executa tot el procés |
| `sql/ddl/` | Definició de les taules de `stg` i `dw` |
