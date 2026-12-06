-- Page 15 (Seasonality): one row per (country, chart day) from the daily Top 200.
--
-- * total_streams  sum of the day's Top 200 streams. This is a PROXY for platform listening: it only
--                  counts the 200 most-streamed tracks, so long-tail listening is invisible and a
--                  "flatter" day (many tracks just under the cut) reads as lower.
-- * n_tracks       distinct tracks charted that day (normally 200; fewer = incomplete source day).
-- * iso_dow        1 = Monday .. 7 = Sunday; `week` = Monday of the ISO week.
-- Missing days are simply absent (the page renders them as grey cells). 'global' is kept (iso3 NULL).
CREATE OR REPLACE TABLE seasonality_daily AS
WITH d AS (
    SELECT country, chart_date, sum(streams) AS total_streams, count(DISTINCT track_id) AS n_tracks
    FROM chart_entries
    WHERE chart = 'top200' AND streams IS NOT NULL
    GROUP BY country, chart_date
)
SELECT
    d.country,
    c.name                                         AS country_name,
    c.iso3,
    d.chart_date,
    CAST(year(d.chart_date) AS INTEGER)            AS year,
    CAST(month(d.chart_date) AS INTEGER)           AS month,
    CAST(dayofyear(d.chart_date) AS INTEGER)       AS day_of_year,
    CAST(isodow(d.chart_date) AS INTEGER)          AS iso_dow,
    CAST(date_trunc('week', d.chart_date) AS DATE) AS week,
    d.total_streams,
    d.n_tracks
FROM d
JOIN countries c ON c.iso2 = d.country
ORDER BY d.country, d.chart_date;

INSERT OR REPLACE INTO table_registry VALUES
    ('seasonality_daily', 'public', 'derived',
     'Per country and chart day: total Top 200 streams (a proxy for platform listening) and #tracks');
