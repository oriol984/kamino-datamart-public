-- =====================================================================
-- Datamart (esquema dw): model en estrella de la PAC2, capítol 6.
-- Les mesures es guarden com a double precision (15-16 xifres
-- significatives): l'API dona fins a 40 xifres, però Power BI només en
-- admet 28 i per a l'anàlisi no cal més precisió.
-- Totes les dimensions tenen una clau subrogada i una fila -1
-- («desconegut») per als fets que no troben el seu valor.
-- =====================================================================

-- ---------------------------------------------------------------------
-- Dimensions
-- ---------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS dw.d_data (
    data_key        integer PRIMARY KEY,   -- AAAAMMDD
    data            date UNIQUE,
    any_            smallint,
    trimestre       smallint,
    mes             smallint,
    nom_mes         text,
    any_mes         text,                  -- '2026-05', útil per agrupar
    setmana_iso     smallint,
    dia_mes         smallint,
    dia_setmana     smallint,              -- 1 = dilluns ... 7 = diumenge
    nom_dia         text,
    cap_de_setmana  boolean
);

CREATE TABLE IF NOT EXISTS dw.d_hora (
    hora_key  smallint PRIMARY KEY,        -- 0..23 (UTC)
    hora      text,                        -- '15:00'
    franja    text                         -- matinada, matí, tarda, nit
);

CREATE TABLE IF NOT EXISTS dw.d_mercat (
    mercat_key    serial PRIMARY KEY,
    adreca        text UNIQUE NOT NULL,
    nom           text,
    nom_api       text,
    descripcio    text,
    es_principal  boolean
);

CREATE TABLE IF NOT EXISTS dw.d_actiu (
    actiu_key    serial PRIMARY KEY,
    adreca_mint  text UNIQUE NOT NULL,
    simbol       text,
    decimals     integer,
    tipus        text                      -- Stablecoin, SOL, LST, BTC
);

CREATE TABLE IF NOT EXISTS dw.d_zona (
    zona_key     smallint PRIMARY KEY,
    nom          text,
    ordre        smallint,
    color        text,
    condicio     text,
    descripcio   text
);

CREATE TABLE IF NOT EXISTS dw.d_serie (
    serie_key  serial PRIMARY KEY,
    codi       text UNIQUE NOT NULL,
    nom        text,
    unitat     text,
    base       text
);

-- Dimensió d'auditoria: una fila per execució de l'ETL (RNF4)
CREATE TABLE IF NOT EXISTS dw.d_carrega (
    carrega_key   serial PRIMARY KEY,
    executat_utc  timestamptz NOT NULL,
    versio_etl    text,
    fitxers_raw   integer,
    descripcio    text
);

-- D_RESERVA: dimensió de variació lenta de tipus 2 (PAC2, apartat 6.3.1).
-- Cada versió és vigent en l'interval [valid_des_de, valid_fins_a).
CREATE TABLE IF NOT EXISTS dw.d_reserva (
    reserva_key            serial PRIMARY KEY,
    adreca                 text NOT NULL,           -- clau durable
    simbol                 text,                    -- tipus 1
    rol_comparativa        text,                    -- tipus 1: Lender / Col·lateral
    mercat_adreca          text,
    valid_des_de           timestamptz NOT NULL,
    valid_fins_a           timestamptz NOT NULL,    -- 9999-12-31 si és vigent
    es_vigent              boolean NOT NULL,
    num_versio             integer,
    -- atributs de tipus 2
    ltv_maxim              double precision,
    llindar_liquidacio     double precision,
    bonus_liquidacio_min   double precision,
    bonus_liquidacio_max   double precision,
    borrow_factor          double precision,
    comissio_protocol      double precision,
    tipus_fix_host         double precision,
    limit_diposit          double precision,                 -- en unitats de l'actiu; NULL = sense límit
    limit_prestec          double precision,
    corba_tipus            jsonb,
    u_optima               double precision,        -- Uopt
    u_tensio               double precision,        -- UT = Uopt + (1 - Uopt) / 2
    UNIQUE (adreca, valid_des_de)
);

-- ---------------------------------------------------------------------
-- Taules de fets
-- ---------------------------------------------------------------------

-- Fet principal: una fila per reserva i hora (snapshot periòdic)
CREATE TABLE IF NOT EXISTS dw.f_metriques_reserva (
    adreca_reserva         text     NOT NULL,   -- clau de negoci (amb data i hora)
    data_key               integer  NOT NULL REFERENCES dw.d_data,
    hora_key               smallint NOT NULL REFERENCES dw.d_hora,
    reserva_key            integer  NOT NULL REFERENCES dw.d_reserva,
    actiu_key              integer  NOT NULL REFERENCES dw.d_actiu,
    mercat_key             integer  NOT NULL REFERENCES dw.d_mercat,
    zona_key               smallint NOT NULL REFERENCES dw.d_zona,
    carrega_key            integer  NOT NULL REFERENCES dw.d_carrega,
    instant_utc            timestamptz NOT NULL, -- dimensió degenerada
    diposit                double precision,
    prestat                double precision,
    liquiditat             double precision,
    utilitzacio            double precision,
    diposit_usd            double precision,
    prestat_usd            double precision,
    liquiditat_usd         double precision,
    apy_supply             double precision,
    apy_borrow             double precision,
    preu_usd               double precision,
    preu_oracle_usd        double precision,
    exchange_rate          double precision,
    ktokens_circulants     double precision,
    comissions_acumulades  double precision,
    indicador_qualitat     text NOT NULL DEFAULT 'OK',
    PRIMARY KEY (adreca_reserva, data_key, hora_key)
);
CREATE INDEX IF NOT EXISTS ix_fmr_reserva ON dw.f_metriques_reserva (reserva_key);
CREATE INDEX IF NOT EXISTS ix_fmr_data    ON dw.f_metriques_reserva (data_key);

-- Mercat: una fila per mercat i hora
CREATE TABLE IF NOT EXISTS dw.f_metriques_mercat (
    mercat_key    integer  NOT NULL REFERENCES dw.d_mercat,
    data_key      integer  NOT NULL REFERENCES dw.d_data,
    hora_key      smallint NOT NULL REFERENCES dw.d_hora,
    carrega_key   integer  NOT NULL REFERENCES dw.d_carrega,
    instant_utc   timestamptz NOT NULL,
    diposit_usd   double precision,
    prestat_usd   double precision,
    obligacions   integer,
    PRIMARY KEY (mercat_key, data_key, hora_key)
);

-- Actiu sense risc (FRED): una fila per sèrie i dia
CREATE TABLE IF NOT EXISTS dw.f_referencia_externa (
    serie_key    integer NOT NULL REFERENCES dw.d_serie,
    data_key     integer NOT NULL REFERENCES dw.d_data,
    carrega_key  integer NOT NULL REFERENCES dw.d_carrega,
    rendiment    double precision,          -- en tant per u (4,18 % -> 0,0418)
    imputat      boolean NOT NULL,          -- valor propagat d'un dia no hàbil
    PRIMARY KEY (serie_key, data_key)
);

-- ---------------------------------------------------------------------
-- Taules derivades (PAC2, apartat 6.4.1)
-- ---------------------------------------------------------------------

-- Agregat diari per reserva
CREATE TABLE IF NOT EXISTS dw.f_reserva_dia (
    adreca_reserva         text     NOT NULL,
    data_key               integer  NOT NULL REFERENCES dw.d_data,
    reserva_key            integer  NOT NULL REFERENCES dw.d_reserva,  -- versió vigent al final del dia
    actiu_key              integer  NOT NULL REFERENCES dw.d_actiu,
    mercat_key             integer  NOT NULL REFERENCES dw.d_mercat,
    carrega_key            integer  NOT NULL REFERENCES dw.d_carrega,
    hores_registrades      smallint,
    hores_normal           smallint,
    hores_pressio          smallint,
    hores_tensio           smallint,
    hores_esgotament       smallint,
    utilitzacio_mitjana    double precision,
    utilitzacio_minima     double precision,
    utilitzacio_maxima     double precision,
    apy_supply_mitja       double precision,
    apy_borrow_mitja       double precision,
    diposit_tancament      double precision,
    prestat_tancament      double precision,
    diposit_usd_tancament  double precision,
    prestat_usd_tancament  double precision,
    liquiditat_usd_minima  double precision,
    flux_net_diposit       double precision,   -- variació del dipòsit respecte al dia anterior (unitats)
    flux_net_prestat       double precision,
    preu_tancament         double precision,
    rendiment_preu         double precision,  -- preu / preu del dia anterior - 1
    PRIMARY KEY (adreca_reserva, data_key)
);

-- Una fila per episodi de tensió (U > UT en hores consecutives)
CREATE TABLE IF NOT EXISTS dw.f_episodi_tensio (
    episodi_id             serial PRIMARY KEY,
    adreca_reserva         text     NOT NULL,
    reserva_key            integer  NOT NULL REFERENCES dw.d_reserva,  -- versió vigent a l'inici
    actiu_key              integer  NOT NULL REFERENCES dw.d_actiu,
    mercat_key             integer  NOT NULL REFERENCES dw.d_mercat,
    data_inici_key         integer  NOT NULL REFERENCES dw.d_data,
    hora_inici_key         smallint NOT NULL REFERENCES dw.d_hora,
    data_fi_key            integer  NOT NULL REFERENCES dw.d_data,
    hora_fi_key            smallint NOT NULL REFERENCES dw.d_hora,
    carrega_key            integer  NOT NULL REFERENCES dw.d_carrega,
    inici_utc              timestamptz NOT NULL,
    fi_utc                 timestamptz NOT NULL,     -- darrera hora en tensió
    durada_hores           integer,                  -- de l'inici a la fi, ambdues incloses
    hores_registrades      integer,
    utilitzacio_maxima     double precision,
    liquiditat_usd_minima  double precision,
    esgotament             boolean,                  -- ha arribat a U >= 99 %
    obert                  boolean                   -- continua a la darrera hora carregada
);
