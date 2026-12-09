# Datamart de Kamino Lend

Treball de Fi de Grau d'Oriol Ramisa (Grau d'Enginyeria Informàtica, UOC, àrea de Business Intelligence, 2026-27).

Kamino és un dels principals mercats de préstec descentralitzat de Solana: unes persones hi dipositen actius per obtenir un rendiment (lenders) i unes altres n'hi demanen en préstec aportant una garantia (borrowers). Aquest projecte carrega l'històric horari públic de set reserves de Kamino en un datamart i en calcula indicadors per respondre dues preguntes:

- **Lender:** on rendeix més dipositar, tenint en compte el risc? Podré retirar els diners quan vulgui?
- **Borrower:** quant costa endeutar-se, com pot canviar aquest cost i quin marge té la garantia abans de la liquidació?

## Com funciona

| Pas | Què fa | On és |
|---|---|---|
| 1. Extracció | Descarrega l'històric horari de l'API pública de Kamino i el rendiment de les lletres del Tresor dels EUA (FRED), i desa les respostes tal com arriben | `etl/extract.py` → `data/raw/` |
| 2. Staging | Llegeix els fitxers originals i unifica els noms dels camps | `etl/stage.py` → esquema `stg` |
| 3. Datamart | Carrega un model en estrella amb gra horari: dimensions, historial de la configuració de cada reserva (SCD de tipus 2), taules de fets, episodis de tensió i controls de qualitat | `etl/load_dw.py` → esquema `dw` |
| 4. Indicadors | Vistes SQL amb els indicadors de rendiment, liquiditat, cost del deute, col·lateral i índex de risc | `sql/ddl/03_views.sql` |
| 5. Presentació | Un quadre de comandament de Power BI i un prototip de pàgina web que llegeix les dades exportades | `web/` |

Tot el procés és idempotent: executar-lo dues vegades dona el mateix resultat.

## Posada en marxa

Cal Docker i Python 3.

1. Copiar `.env.example` com a `.env` i canviar-hi la contrasenya.
2. Arrencar la base de dades: `docker compose up -d`
3. Preparar l'entorn de Python:
   ```
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r etl\requirements.txt
   ```
4. Executar l'ETL complet: `python etl\run_etl.py`

   La primera execució descarrega tot l'històric des de l'octubre de 2023. Les següents només descarreguen els dies nous. Amb `--no-extract` es torna a carregar el datamart des de `data/raw` sense descarregar res.
5. Opcional, per veure la web: `python web\export.py` i després `python -m http.server 8000 --directory web`, i obrir http://localhost:8000

## Vistes amb els indicadors

| Vista | Contingut |
|---|---|
| `v_comparativa_reserves` | APY mitjà, volatilitat, rendiment ajustat per risc, spread i disponibilitat de retirada, a 7, 30 i 90 dies |
| `v_apy_realitzat` | Rendiment realment obtingut comparat amb l'APY anunciat el dia del dipòsit |
| `v_prima_risc_diaria` | APY de les stablecoins menys el rendiment de les lletres del Tresor |
| `v_risc_actual` | Utilització, zona de liquiditat, liquiditat disponible i dies de cobertura de cada reserva |
| `v_cost_deute`, `v_corba_vigent` | Cost del deute, corba de tipus vigent i sensibilitat a la utilització |
| `v_colateral` | Volatilitat del preu, paràmetres de liquidació i caiguda del preu que liquida una posició |
| `v_index_risc_diari`, `v_index_risc_actual` | Índex de risc de liquiditat de 0 a 100, amb els seus quatre components |

## Dades

- **Kamino:** API pública (`api.kamino.finance`), mètriques horàries de les reserves USDC, USDT, PYUSD, USDG, SOL, JitoSOL i cbBTC del Main Market.
- **FRED:** sèrie DTB3 (lletres del Tresor dels EUA a tres mesos), del Federal Reserve Bank of St. Louis.

Les respostes originals (uns 240 MB) no es desen al repositori: es tornen a descarregar amb l'ETL. El fitxer del quadre de comandament de Power BI tampoc s'hi inclou, per la mida.

## Avís

Projecte acadèmic, sense cap relació amb Kamino. Els indicadors descriuen dades històriques i no són cap recomanació d'inversió.

## Llicència

Codi sota llicència MIT (fitxer `LICENSE`).

---

**English summary.** Final degree project (Business Intelligence, UOC). A Python ETL loads the public hourly history of seven Kamino Lend reserves (Solana) into a PostgreSQL star-schema datamart, and SQL views compute yield, liquidity-risk, borrowing-cost and collateral indicators, shown in a Power BI dashboard and a static web prototype.
