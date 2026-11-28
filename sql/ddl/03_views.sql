-- =====================================================================
-- Vistes amb els indicadors (PAC2, apartat 7.4): el càlcul queda
-- documentat en un sol lloc i Power BI només hi aplica filtres i format.
-- Només es fan servir els registres vàlids (sense marques RANG ni PIC).
-- =====================================================================

-- Es tornen a crear a cada execució (si canvien les columnes, CREATE OR
-- REPLACE no n'hi ha prou)
DROP VIEW IF EXISTS dw.v_prima_risc_diaria, dw.v_apy_realitzat, dw.v_risc_actual,
                    dw.v_comparativa_reserves, dw.v_hora_valida CASCADE;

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
