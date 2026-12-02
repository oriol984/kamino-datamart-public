-- =====================================================================
-- Vistes amb els indicadors (PAC2, apartat 7.4): el càlcul queda
-- documentat en un sol lloc i Power BI només hi aplica filtres i format.
-- Només es fan servir els registres vàlids (sense marques RANG ni PIC).
-- =====================================================================

-- Es tornen a crear a cada execució (si canvien les columnes, CREATE OR
-- REPLACE no n'hi ha prou)
DROP VIEW IF EXISTS dw.v_index_risc_validacio, dw.v_index_risc_actual, dw.v_index_risc_diari,
                    dw.v_colateral, dw.v_cost_deute, dw.v_corba_vigent,
                    dw.v_prima_risc_diaria, dw.v_apy_realitzat, dw.v_risc_actual,
                    dw.v_comparativa_reserves, dw.v_hora_valida CASCADE;

-- APY de borrow que dona la corba de tipus d'una versió de la reserva per a una
-- utilització u: interpolació lineal entre els punts de la corba (tipus anual
-- continu), més el tipus fix del host, i capitalització contínua.
-- Comprovació (26/11/2026): als darrers 90 dies reprodueix l'APY de borrow
-- horari amb menys de 0,05 punts d'error en el 92-98 % de les hores de les
-- reserves que es demanen en préstec (stablecoins i SOL).
CREATE OR REPLACE FUNCTION dw.apy_borrow_corba(corba jsonb, u double precision, tipus_fix double precision)
RETURNS double precision LANGUAGE sql IMMUTABLE AS $$
    WITH p AS (
        SELECT (e->>0)::double precision AS x, (e->>1)::double precision AS y,
               lead((e->>0)::double precision) OVER (ORDER BY n) AS x1,
               lead((e->>1)::double precision) OVER (ORDER BY n) AS y1
        FROM jsonb_array_elements(corba) WITH ORDINALITY AS t(e, n)
    )
    SELECT exp(coalesce(
               (SELECT y + (y1 - y) * (least(greatest(u, 0), 1) - x) / nullif(x1 - x, 0)
                FROM p WHERE x1 IS NOT NULL AND least(greatest(u, 0), 1) BETWEEN x AND x1
                ORDER BY x LIMIT 1), 0) + coalesce(tipus_fix, 0)) - 1
$$;

-- APY de supply corresponent (PAC2, apartat 4.3):
-- APYsupply = exp[(ln(1 + APYborrow) - h) * U * (1 - f)] - 1
CREATE OR REPLACE FUNCTION dw.apy_supply_corba(apy_borrow double precision, u double precision,
                                               tipus_fix double precision, comissio double precision)
RETURNS double precision LANGUAGE sql IMMUTABLE AS $$
    SELECT exp((ln(1 + apy_borrow) - coalesce(tipus_fix, 0)) * least(greatest(u, 0), 1)
               * (1 - coalesce(comissio, 0))) - 1
$$;

-- Registres horaris vàlids amb els atributs de la reserva i l'actiu
CREATE OR REPLACE VIEW dw.v_hora_valida AS
SELECT f.*, r.simbol, r.rol_comparativa, r.u_optima, r.u_tensio, a.tipus AS tipus_actiu
FROM dw.f_metriques_reserva f
JOIN dw.d_reserva r USING (reserva_key)
JOIN dw.d_actiu   a USING (actiu_key)
WHERE f.indicador_qualitat NOT LIKE '%RANG%' AND f.indicador_qualitat NOT LIKE '%PIC%';

-- ---------------------------------------------------------------------
-- Bloc 1 i part del bloc 2: comparativa de reserves per finestra
-- (7, 30 i 90 dies fins a la darrera hora carregada)
-- K1.1, K1.2, K1.3, K1.4, K1.5, K1.6, K1.8, K2.2, K2.4
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW dw.v_comparativa_reserves AS
WITH fi AS (
    SELECT max(instant_utc) AS darrera_hora FROM dw.f_metriques_reserva
), finestra AS (
    SELECT dies, darrera_hora - make_interval(days => dies) AS inici, darrera_hora
    FROM fi CROSS JOIN (VALUES (7), (30), (90)) AS v(dies)
), h AS (
    SELECT w.dies, v.*
    FROM finestra w
    JOIN dw.v_hora_valida v ON v.instant_utc > w.inici AND v.instant_utc <= w.darrera_hora
), agregat AS (
    SELECT dies, adreca_reserva,
           max(simbol) AS simbol, max(rol_comparativa) AS rol_comparativa, max(tipus_actiu) AS tipus_actiu,
           avg(apy_supply) AS apy_supply_mitja,                                         -- K1.1
           avg(apy_borrow) AS apy_borrow_mitja,
           count(*) AS hores,
           (count(*) FILTER (WHERE zona_key IN (1, 2)))::double precision
               / nullif(count(*) FILTER (WHERE zona_key > 0), 0) AS disponibilitat_retirada, -- K1.5
           (count(*) FILTER (WHERE zona_key = 1))::double precision / nullif(count(*), 0) AS pct_normal,  -- K2.2
           (count(*) FILTER (WHERE zona_key = 2))::double precision / nullif(count(*), 0) AS pct_pressio,
           (count(*) FILTER (WHERE zona_key = 3))::double precision / nullif(count(*), 0) AS pct_tensio,
           (count(*) FILTER (WHERE zona_key = 4))::double precision / nullif(count(*), 0) AS pct_esgotament,
           count(*) FILTER (WHERE zona_key = 4) AS hores_esgotament,
           min(liquiditat_usd) AS liquiditat_usd_minima                                  -- K1.6
    FROM h GROUP BY dies, adreca_reserva
), volatilitat AS (
    -- K1.2: desviació estàndard de l'APY de supply diari a la finestra
    SELECT w.dies, d.adreca_reserva, stddev_samp(d.apy_supply_mitja) AS volatilitat_apy
    FROM finestra w
    JOIN dw.d_data dd ON dd.data > (w.inici)::date AND dd.data <= (w.darrera_hora)::date
    JOIN dw.f_reserva_dia d ON d.data_key = dd.data_key
    GROUP BY w.dies, d.adreca_reserva
), episodis AS (
    -- K2.4: episodis de tensió que han començat dins la finestra
    SELECT w.dies, e.adreca_reserva, count(*) AS episodis_tensio,
           avg(e.durada_hores)::double precision AS durada_mitjana_episodi, max(e.durada_hores) AS durada_maxima_episodi
    FROM finestra w JOIN dw.f_episodi_tensio e ON e.inici_utc > w.inici AND e.inici_utc <= w.darrera_hora
    GROUP BY w.dies, e.adreca_reserva
), actual AS (
    -- K1.6: dipòsit i liquiditat a la darrera hora
    SELECT DISTINCT ON (adreca_reserva) adreca_reserva, diposit_usd AS diposit_usd_actual,
           liquiditat_usd AS liquiditat_usd_actual
    FROM dw.v_hora_valida ORDER BY adreca_reserva, instant_utc DESC
), tresor AS (
    -- Rendiment mitjà de les lletres del Tresor a cada finestra (K1.8)
    SELECT w.dies, avg(x.rendiment) AS rendiment_tresor
    FROM finestra w
    JOIN dw.d_data dd ON dd.data > (w.inici)::date AND dd.data <= (w.darrera_hora)::date
    JOIN dw.f_referencia_externa x ON x.data_key = dd.data_key
    JOIN dw.d_serie s ON s.serie_key = x.serie_key AND s.codi = 'DTB3'
    GROUP BY w.dies
)
SELECT a.dies AS finestra_dies, a.adreca_reserva, a.simbol, a.rol_comparativa, a.tipus_actiu,
       a.apy_supply_mitja, a.apy_borrow_mitja,
       v.volatilitat_apy,
       CASE WHEN v.volatilitat_apy > 0.001
            THEN a.apy_supply_mitja / v.volatilitat_apy END AS rendiment_ajustat_risc,   -- K1.3
       a.apy_borrow_mitja - a.apy_supply_mitja AS spread,                                -- K1.4
       a.disponibilitat_retirada,
       c.diposit_usd_actual, c.liquiditat_usd_actual, a.liquiditat_usd_minima,
       CASE WHEN a.tipus_actiu = 'Stablecoin'
            THEN a.apy_supply_mitja - t.rendiment_tresor END AS prima_risc_defi,         -- K1.8
       t.rendiment_tresor,
       a.pct_normal, a.pct_pressio, a.pct_tensio, a.pct_esgotament, a.hores_esgotament,
       coalesce(e.episodis_tensio, 0) AS episodis_tensio,
       e.durada_mitjana_episodi, e.durada_maxima_episodi,
       a.hores
FROM agregat a
LEFT JOIN volatilitat v USING (dies, adreca_reserva)
LEFT JOIN episodis    e USING (dies, adreca_reserva)
LEFT JOIN actual      c USING (adreca_reserva)
LEFT JOIN tresor      t USING (dies);

-- ---------------------------------------------------------------------
-- Bloc 2: situació de risc actual de cada reserva
-- K2.1, K2.2, K2.3, K2.5, K2.6, K2.7
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW dw.v_risc_actual AS
WITH ultima AS (
    SELECT DISTINCT ON (adreca_reserva) *
    FROM dw.v_hora_valida ORDER BY adreca_reserva, instant_utc DESC
), sortides AS (
    -- Sortida neta de dipòsits en 24 hores (en unitats de l'actiu), darrers 30 dies
    SELECT h.adreca_reserva, a.diposit - h.diposit AS sortida_24h
    FROM dw.v_hora_valida h
    JOIN dw.v_hora_valida a ON a.adreca_reserva = h.adreca_reserva
                           AND a.instant_utc = h.instant_utc - interval '24 hours'
    JOIN ultima u ON u.adreca_reserva = h.adreca_reserva
    WHERE h.instant_utc > u.instant_utc - interval '30 days'
), p95 AS (
    SELECT adreca_reserva,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY sortida_24h) AS sortida_p95
    FROM sortides GROUP BY adreca_reserva
), preu AS (
    -- K2.6: desviació estàndard dels rendiments logarítmics diaris del preu (30 dies)
    SELECT d.adreca_reserva, stddev_samp(ln(1 + d.rendiment_preu)) AS volatilitat_preu_30d
    FROM dw.f_reserva_dia d
    JOIN dw.d_data dd USING (data_key)
    WHERE dd.data > (SELECT max(instant_utc)::date FROM dw.f_metriques_reserva) - 30
      AND d.rendiment_preu > -1
    GROUP BY d.adreca_reserva
)
SELECT u.adreca_reserva, u.simbol, u.rol_comparativa, u.tipus_actiu, u.instant_utc AS darrera_hora,
       u.utilitzacio,                                                       -- K2.1
       u.u_optima, u.u_tensio,
       u.u_optima - u.utilitzacio AS distancia_optim,
       z.nom AS zona_actual, z.color AS color_zona,                         -- K2.2
       u.liquiditat_usd,                                                    -- K2.3
       u.liquiditat / nullif(u.diposit, 0) AS liquiditat_pct,
       p.sortida_p95,
       CASE WHEN p.sortida_p95 > 0 THEN u.liquiditat / p.sortida_p95 END AS dies_cobertura,   -- K2.5
       CASE WHEN p.sortida_p95 IS NULL OR p.sortida_p95 <= 0 THEN 'Més de 30 dies'
            ELSE to_char(u.liquiditat / p.sortida_p95, 'FM999990.0') || ' dies' END AS dies_cobertura_text,
       pr.volatilitat_preu_30d,                                             -- K2.6
       r.ltv_maxim, r.llindar_liquidacio,                                   -- K2.7
       r.bonus_liquidacio_min, r.bonus_liquidacio_max
FROM ultima u
JOIN dw.d_reserva r USING (reserva_key)
JOIN dw.d_zona z ON z.zona_key = u.zona_key
LEFT JOIN p95 p USING (adreca_reserva)
LEFT JOIN preu pr USING (adreca_reserva);

-- ---------------------------------------------------------------------
-- K1.7: APY realitzat vs. anunciat (fórmula 3.1)
-- Per a cada dia t0 i durada N: (e(t0) / e(t1)) ^ (365 / N) - 1,
-- comparat amb l'APY de supply mitjà del dia t0 (s'usa la mitjana del dia i
-- no l'última hora perquè a USDC les 23:00 UTC presenten valors atípics).
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW dw.v_apy_realitzat AS
WITH tancament AS (
    SELECT DISTINCT ON (adreca_reserva, data_key)
           adreca_reserva, simbol, data_key, exchange_rate
    FROM dw.v_hora_valida
    WHERE exchange_rate > 0
    ORDER BY adreca_reserva, data_key, hora_key DESC
)
SELECT t0.adreca_reserva, t0.simbol, t0.data_key AS data_inici_key, d0.data AS data_inici,
       n.dies AS durada_dies,
       rd.apy_supply_mitja AS apy_anunciat,
       power(t0.exchange_rate / t1.exchange_rate, 365.0 / n.dies) - 1 AS apy_realitzat,
       power(t0.exchange_rate / t1.exchange_rate, 365.0 / n.dies) - 1 - rd.apy_supply_mitja AS diferencia
FROM tancament t0
JOIN dw.d_data d0 ON d0.data_key = t0.data_key
JOIN dw.f_reserva_dia rd ON rd.adreca_reserva = t0.adreca_reserva AND rd.data_key = t0.data_key
CROSS JOIN (VALUES (7), (30), (90)) AS n(dies)
JOIN dw.d_data d1 ON d1.data = d0.data + n.dies
JOIN tancament t1 ON t1.adreca_reserva = t0.adreca_reserva AND t1.data_key = d1.data_key;

-- ---------------------------------------------------------------------
-- K1.8 en sèrie diària: prima de risc de les stablecoins
-- (APY de supply mitjà dels darrers 30 dies - lletres del Tresor)
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW dw.v_prima_risc_diaria AS
SELECT d.adreca_reserva, r.simbol, d.data_key, dd.data,
       avg(d.apy_supply_mitja) OVER w AS apy_supply_30d,
       x.rendiment AS rendiment_tresor,
       avg(d.apy_supply_mitja) OVER w - x.rendiment AS prima_risc_defi
FROM dw.f_reserva_dia d
JOIN dw.d_reserva r USING (reserva_key)
JOIN dw.d_actiu a USING (actiu_key)
JOIN dw.d_data dd USING (data_key)
JOIN dw.f_referencia_externa x ON x.data_key = d.data_key
JOIN dw.d_serie s ON s.serie_key = x.serie_key AND s.codi = 'DTB3'
WHERE a.tipus = 'Stablecoin'
WINDOW w AS (PARTITION BY d.adreca_reserva ORDER BY d.data_key ROWS BETWEEN 29 PRECEDING AND CURRENT ROW);

-- =====================================================================
-- Vista borrower (RF8): cost del deute, relació entre tipus i utilització
-- i paràmetres i volatilitat del col·lateral (PN7, PN8, PN9)
-- =====================================================================

-- Corba de tipus vigent de cada reserva, en una graella d'utilització de
-- 0,5 punts, amb el punt de la utilització actual afegit (PN8)
CREATE OR REPLACE VIEW dw.v_corba_vigent AS
WITH ultima AS (
    SELECT DISTINCT ON (adreca_reserva) adreca_reserva, utilitzacio
    FROM dw.v_hora_valida ORDER BY adreca_reserva, instant_utc DESC
), punts AS (
    SELECT r.reserva_key, r.adreca, g.i / 200.0 AS u, false AS es_actual
    FROM dw.d_reserva r CROSS JOIN generate_series(0, 200) AS g(i)
    WHERE r.es_vigent AND r.reserva_key > 0
    UNION ALL
    SELECT r.reserva_key, r.adreca, least(u.utilitzacio, 1), true
    FROM dw.d_reserva r JOIN ultima u ON u.adreca_reserva = r.adreca
    WHERE r.es_vigent AND r.reserva_key > 0
), corba AS (
    SELECT p.reserva_key, p.adreca AS adreca_reserva, r.simbol, r.rol_comparativa,
           p.u AS utilitzacio, p.es_actual,
           dw.apy_borrow_corba(r.corba_tipus, p.u, r.tipus_fix_host) AS apy_borrow,
           r.tipus_fix_host, r.comissio_protocol, r.u_optima, r.u_tensio
    FROM punts p JOIN dw.d_reserva r USING (reserva_key)
)
SELECT reserva_key, adreca_reserva, simbol, rol_comparativa, utilitzacio, es_actual,
       apy_borrow,
       dw.apy_supply_corba(apy_borrow, utilitzacio, tipus_fix_host, comissio_protocol) AS apy_supply,
       CASE WHEN es_actual THEN apy_borrow END AS apy_borrow_actual,
       CASE WHEN utilitzacio <= u_optima THEN 'Normal'
            WHEN utilitzacio <= u_tensio THEN 'Pressió'
            WHEN utilitzacio < 0.99      THEN 'Tensió'
            ELSE 'Esgotament' END AS zona
FROM corba;

-- Cost del deute de cada reserva que es demana en préstec (PN7, PN8):
-- APY actual i mitjà de 30 dies, APY als llindars de la corba vigent i
-- sensibilitat del cost a una pujada de 5 punts d'utilització
CREATE OR REPLACE VIEW dw.v_cost_deute AS
WITH ultima AS (
    SELECT DISTINCT ON (adreca_reserva) *
    FROM dw.v_hora_valida ORDER BY adreca_reserva, instant_utc DESC
), mitjana AS (
    SELECT v.adreca_reserva, avg(v.apy_borrow) AS apy_borrow_30d, avg(v.apy_supply) AS apy_supply_30d
    FROM dw.v_hora_valida v JOIN ultima u USING (adreca_reserva)
    WHERE v.instant_utc > u.instant_utc - interval '30 days'
    GROUP BY v.adreca_reserva
)
SELECT u.adreca_reserva, u.simbol, u.tipus_actiu, u.instant_utc AS darrera_hora,
       u.utilitzacio, z.nom AS zona_actual, z.color AS color_zona,
       u.apy_borrow AS apy_borrow_actual,
       m.apy_borrow_30d,
       u.apy_borrow - u.apy_supply AS spread_actual,                                   -- K1.4
       dw.apy_borrow_corba(r.corba_tipus, r.u_optima, r.tipus_fix_host) AS apy_borrow_u_optima,
       dw.apy_borrow_corba(r.corba_tipus, r.u_tensio, r.tipus_fix_host) AS apy_borrow_u_tensio,
       dw.apy_borrow_corba(r.corba_tipus, 1, r.tipus_fix_host)          AS apy_borrow_maxim,
       dw.apy_borrow_corba(r.corba_tipus, least(u.utilitzacio + 0.05, 1), r.tipus_fix_host)
         - dw.apy_borrow_corba(r.corba_tipus, u.utilitzacio, r.tipus_fix_host) AS sensibilitat_5pp,
       r.borrow_factor / 100.0 AS borrow_factor
FROM ultima u
JOIN dw.d_reserva r USING (reserva_key)
JOIN dw.d_zona z ON z.zona_key = u.zona_key
LEFT JOIN mitjana m USING (adreca_reserva)
WHERE u.rol_comparativa = 'Lender';

-- Col·lateral (PN9): paràmetres de liquidació vigents (K2.7), volatilitat
-- del preu (K2.6) i marge fins a la liquidació d'una posició oberta a l'LTV
-- màxim amb deute en stablecoins: caiguda del preu = 1 - LTV / llindar
CREATE OR REPLACE VIEW dw.v_colateral AS
WITH darrer_dia AS (
    SELECT max(instant_utc)::date AS dia FROM dw.f_metriques_reserva
), rend AS (
    SELECT d.adreca_reserva, dd.data, ln(1 + d.rendiment_preu) AS r
    FROM dw.f_reserva_dia d JOIN dw.d_data dd USING (data_key)
    WHERE d.rendiment_preu > -1
), estad AS (
    SELECT adreca_reserva,
           stddev_samp(r) FILTER (WHERE data > (SELECT dia FROM darrer_dia) - 30) AS volatilitat_preu_30d,
           min(exp(r) - 1) FILTER (WHERE data > (SELECT dia FROM darrer_dia) - 365) AS pitjor_dia_365d
    FROM rend GROUP BY adreca_reserva
), ultima AS (
    SELECT DISTINCT ON (adreca_reserva) adreca_reserva, simbol, rol_comparativa, tipus_actiu, preu_usd, reserva_key
    FROM dw.v_hora_valida ORDER BY adreca_reserva, instant_utc DESC
)
SELECT u.adreca_reserva, u.simbol, u.rol_comparativa, u.tipus_actiu, u.preu_usd,
       e.volatilitat_preu_30d,                                                  -- K2.6
       e.volatilitat_preu_30d * sqrt(365) AS volatilitat_anual,
       e.pitjor_dia_365d,
       r.ltv_maxim, r.llindar_liquidacio,                                       -- K2.7
       r.bonus_liquidacio_min, r.bonus_liquidacio_max,
       1 - r.ltv_maxim / nullif(r.llindar_liquidacio, 0) AS marge_liquidacio,
       CASE WHEN e.volatilitat_preu_30d > 0.001
            THEN (1 - r.ltv_maxim / nullif(r.llindar_liquidacio, 0)) / e.volatilitat_preu_30d
       END AS marge_en_desviacions
FROM ultima u
JOIN dw.d_reserva r USING (reserva_key)
LEFT JOIN estad e USING (adreca_reserva);

-- =====================================================================
-- Índex de risc (K2.8; PAC2, apartat 3.3.3)
-- Un valor de 0 a 100 per reserva i dia (100 = més risc), mitjana de
-- quatre components amb el mateix pes. Cada component és el percentil
-- del seu valor sobre tot l'històric de les reserves per a lenders:
--   1. proximitat a la tensió: posició de U entre Uopt i UT
--   2. liquiditat relativa (L/S), invertida
--   3. dies de cobertura, invertits
--   4. hores amb U > UT en els darrers 30 dies
-- Semàfor: verd per sota de 33, groc fins a 66 i vermell per sobre.
-- Es calcula per dia perquè dos components són finestres de 30 dies.
-- =====================================================================
CREATE OR REPLACE VIEW dw.v_index_risc_diari AS
WITH dia AS (
    SELECT d.adreca_reserva, r.simbol, dd.data, d.data_key, d.reserva_key,
           d.utilitzacio_mitjana,
           (d.utilitzacio_mitjana - r.u_optima) / nullif(r.u_tensio - r.u_optima, 0) AS proximitat_tensio,
           (d.diposit_tancament - d.prestat_tancament) / nullif(d.diposit_tancament, 0) AS liquiditat_relativa,
           d.diposit_tancament - d.prestat_tancament AS liquiditat,
           greatest(-d.flux_net_diposit, 0) AS sortida_neta,
           d.hores_tensio + d.hores_esgotament AS hores_sobre_ut
    FROM dw.f_reserva_dia d
    JOIN dw.d_reserva r USING (reserva_key)
    JOIN dw.d_data dd USING (data_key)
    WHERE r.rol_comparativa = 'Lender'
), finestra AS (
    -- finestra dels 30 dies anteriors (inclòs el mateix dia)
    SELECT a.adreca_reserva, a.data,
           count(*) AS dies,
           percentile_cont(0.95) WITHIN GROUP (ORDER BY b.sortida_neta) AS sortida_p95,
           sum(b.hores_sobre_ut) AS hores_tensio_30d
    FROM dia a
    JOIN dia b ON b.adreca_reserva = a.adreca_reserva
              AND b.data BETWEEN a.data - 29 AND a.data
    GROUP BY a.adreca_reserva, a.data
), base AS (
    SELECT d.*, f.hores_tensio_30d,
           CASE WHEN f.sortida_p95 > 0 THEN d.liquiditat / f.sortida_p95 END AS dies_cobertura
    FROM dia d
    JOIN finestra f USING (adreca_reserva, data)
    WHERE f.dies >= 10
      AND d.proximitat_tensio IS NOT NULL AND d.liquiditat_relativa IS NOT NULL
), pct AS (
    SELECT b.*,
           100 * percent_rank() OVER (ORDER BY proximitat_tensio)                  AS c_proximitat,
           100 * (1 - percent_rank() OVER (ORDER BY liquiditat_relativa))          AS c_liquiditat,
           -- sense sortides netes en 30 dies: cobertura màxima (risc mínim)
           100 * (1 - percent_rank() OVER (ORDER BY dies_cobertura NULLS LAST))    AS c_cobertura,
           100 * percent_rank() OVER (ORDER BY hores_tensio_30d)                   AS c_hores_tensio
    FROM base b
)
SELECT adreca_reserva, simbol, data, data_key, reserva_key,
       utilitzacio_mitjana, proximitat_tensio, liquiditat_relativa, dies_cobertura, hores_tensio_30d,
       c_proximitat, c_liquiditat, c_cobertura, c_hores_tensio,
       (c_proximitat + c_liquiditat + c_cobertura + c_hores_tensio) / 4 AS index_risc,
       CASE WHEN (c_proximitat + c_liquiditat + c_cobertura + c_hores_tensio) / 4 < 33 THEN 'Baix'
            WHEN (c_proximitat + c_liquiditat + c_cobertura + c_hores_tensio) / 4 < 66 THEN 'Mitjà'
            ELSE 'Alt' END AS nivell_risc,
       CASE WHEN (c_proximitat + c_liquiditat + c_cobertura + c_hores_tensio) / 4 < 33 THEN '#2E7D32'
            WHEN (c_proximitat + c_liquiditat + c_cobertura + c_hores_tensio) / 4 < 66 THEN '#F9A825'
            ELSE '#C62828' END AS color_risc,
       hores_sobre_ut
FROM pct;

-- Índex de risc del darrer dia de cada reserva (semàfor de la vista de risc)
CREATE OR REPLACE VIEW dw.v_index_risc_actual AS
SELECT DISTINCT ON (adreca_reserva) *
FROM dw.v_index_risc_diari
ORDER BY adreca_reserva, data DESC;

-- Validació de l'índex: per a cada nivell del semàfor, amb quina freqüència
-- hi ha hagut hores amb U > UT l'endemà i en els 7 dies següents
CREATE OR REPLACE VIEW dw.v_index_risc_validacio AS
WITH f AS (
    SELECT i.nivell_risc, i.index_risc,
           lead(i.hores_sobre_ut) OVER w AS hores_dema,
           sum(i.hores_sobre_ut) OVER (PARTITION BY i.adreca_reserva ORDER BY i.data
                                       ROWS BETWEEN 1 FOLLOWING AND 7 FOLLOWING) AS hores_7d,
           count(*) OVER (PARTITION BY i.adreca_reserva ORDER BY i.data
                          ROWS BETWEEN 1 FOLLOWING AND 7 FOLLOWING) AS dies_7d
    FROM dw.v_index_risc_diari i
    WINDOW w AS (PARTITION BY i.adreca_reserva ORDER BY i.data)
)
SELECT nivell_risc,
       min(index_risc) AS index_minim, max(index_risc) AS index_maxim,
       count(*) AS dies,
       count(*)::double precision / sum(count(*)) OVER () AS pct_dies,
       avg((hores_dema > 0)::int)::double precision AS prob_tensio_dema,
       avg((hores_7d > 0)::int)::double precision   AS prob_tensio_7d
FROM f
WHERE dies_7d = 7
GROUP BY nivell_risc;
