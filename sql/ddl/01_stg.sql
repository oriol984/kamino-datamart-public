-- =====================================================================
-- Staging (esquema stg): dades de les fonts llegides en forma de taula.
-- Els noms de camps que han canviat al llarg de l'històric ja s'han
-- unificat (PAC2, annex A, taula A.3), però els valors no es transformen.
-- Aquestes taules es tornen a omplir senceres a cada execució a partir
-- dels fitxers JSON/CSV de data/raw.
-- =====================================================================

-- Històric horari de les reserves (/reserves/{reserva}/metrics/history)
CREATE TABLE IF NOT EXISTS stg.reserve_metrics (
    reserve_address        text        NOT NULL,
    ts_utc                 timestamptz NOT NULL,
    symbol                 text,
    mint_address           text,
    decimals               integer,
    status                 text,
    total_supply           numeric,   -- S en unitats de l'actiu
    total_borrows          numeric,   -- B en unitats de l'actiu
    deposit_tvl            numeric,   -- S en dòlars
    borrow_tvl             numeric,   -- B en dòlars
    available_liquidity    numeric,
    supply_apy             double precision,
    borrow_apy             double precision,
    price_usd              numeric,
    oracle_price_usd       numeric,
    exchange_rate          numeric,
    mint_total_supply      numeric,   -- kTokens en circulació
    accumulated_fees       numeric,
    utilization_ratio_api  double precision,  -- només fins al juny de 2024 (validació)
    ltv                    double precision,  -- loanToValue o loanToValuePct
    liquidation_threshold  double precision,
    min_liquidation_bonus  double precision,
    max_liquidation_bonus  double precision,
    borrow_factor          double precision,
    protocol_take_rate     double precision,
    host_fixed_rate        double precision,  -- 0 abans del 15/10/2024
    deposit_limit          numeric,   -- en unitats mínimes del token
    borrow_limit           numeric,
    borrow_curve           jsonb,
    source_file            text        NOT NULL,
    PRIMARY KEY (reserve_address, ts_utc)
);

-- Històric horari del mercat (/kamino-market/{mercat}/metrics/history)
CREATE TABLE IF NOT EXISTS stg.market_metrics (
    market_address  text        NOT NULL,
    ts_utc          timestamptz NOT NULL,   -- instant exacte (no arrodonit)
    deposit_tvl     numeric,
    borrow_tvl      numeric,
    obligations     integer,
    source_file     text        NOT NULL,
    PRIMARY KEY (market_address, ts_utc)
);

-- Llista de mercats (snapshot més recent de /v2/kamino-market)
CREATE TABLE IF NOT EXISTS stg.markets (
    market_address  text PRIMARY KEY,
    name            text,
    description     text,
    is_primary      boolean,
    source_file     text NOT NULL
);

-- Sèries de FRED (un valor per dia hàbil; buit si no hi ha dada)
CREATE TABLE IF NOT EXISTS stg.fred (
    serie        text    NOT NULL,
    obs_date     date    NOT NULL,
    value        numeric,
    source_file  text    NOT NULL,
    PRIMARY KEY (serie, obs_date)
);

-- Registre de les execucions de l'ETL (fora del model dimensional)
CREATE TABLE IF NOT EXISTS stg.etl_log (
    log_id       serial PRIMARY KEY,
    carrega_key  integer,
    pas          text        NOT NULL,
    inici_utc    timestamptz NOT NULL,
    fi_utc       timestamptz,
    files        integer,
    incidencies  integer,
    estat        text,
    missatge     text
);
