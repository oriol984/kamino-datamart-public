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
