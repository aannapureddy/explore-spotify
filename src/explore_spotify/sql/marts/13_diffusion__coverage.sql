-- Hit Diffusion (page 13): when we were actually watching each Top 200 chart.
--
-- "First appearance" is only meaningful if the chart was being observed before the track arrived.
-- The source starts on 2017-01-01 (tracks already charting then look "new"), several countries start
-- late (kr 2021, ru/ua 2020, eg/in/sa/ae 2019, ...) and a few have long holes (lu, ni, bg). So every
-- chart gets *censor windows*: the first 14 days of its data, and the 14 days after any gap of more
-- than 7 missing days. A first appearance inside a window is censored (it may have charted before).
--
-- diffusion_censor_windows  one row per (country, window): window_start .. window_end (inclusive),
--                           reason 'data_start' | 'after_gap', gap_days (missing days before it).
-- diffusion_coverage        one row per chart (incl. 'global'): data_start, data_end, chart_days,
--                           observed_from (= data_start + 14: first date a first appearance counts),
--                           n_gaps (> 7 missing days), missing_days (all missing days in the span).

CREATE OR REPLACE TABLE diffusion_censor_windows AS
WITH d AS (
    SELECT DISTINCT country, chart_date FROM chart_entries WHERE chart = 'top200'
),
g AS (
    SELECT country, chart_date,
           chart_date - lag(chart_date) OVER (PARTITION BY country ORDER BY chart_date) - 1 AS missing
    FROM d
)
SELECT country,
       chart_date                                                 AS window_start,
       CAST(chart_date + 13 AS DATE)                              AS window_end,
       CASE WHEN missing IS NULL THEN 'data_start' ELSE 'after_gap' END AS reason,
       CAST(coalesce(missing, 0) AS INTEGER)                      AS gap_days
FROM g
WHERE missing IS NULL OR missing > 7
ORDER BY country, window_start;

CREATE OR REPLACE TABLE diffusion_coverage AS
WITH d AS (
    SELECT DISTINCT country, chart_date FROM chart_entries WHERE chart = 'top200'
),
g AS (
    SELECT country, chart_date,
           chart_date - lag(chart_date) OVER (PARTITION BY country ORDER BY chart_date) - 1 AS missing
    FROM d
)
SELECT g.country,
       c.iso3,
       coalesce(c.name, g.country)                                AS country_name,
       c.region,
       min(g.chart_date)                                          AS data_start,
       max(g.chart_date)                                          AS data_end,
       CAST(count(*) AS INTEGER)                                  AS chart_days,
       CAST(min(g.chart_date) + 14 AS DATE)                       AS observed_from,
       CAST(count(*) FILTER (WHERE g.missing > 7) AS INTEGER)     AS n_gaps,
       CAST(coalesce(sum(g.missing), 0) AS INTEGER)               AS missing_days
FROM g
LEFT JOIN countries c ON c.iso2 = g.country
GROUP BY ALL
ORDER BY data_start, g.country;

INSERT OR REPLACE INTO table_registry VALUES
    ('diffusion_censor_windows', 'public', 'derived',
     'Hit Diffusion: per chart, 14-day windows after data start / long gaps where first appearances are censored'),
    ('diffusion_coverage', 'public', 'derived',
     'Hit Diffusion: per chart data start/end, chart days, gaps and the date first appearances start to count');
