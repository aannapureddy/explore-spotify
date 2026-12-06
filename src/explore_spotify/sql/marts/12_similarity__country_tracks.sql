-- Page 12 (Country Similarity), step 1: the SET of Top 200 tracks per country and period.
--
-- grain   'quarter' | 'year' | 'all' (the whole 2017-2021 window as one period)
-- period  first day of the period (quarter / year start; MIN(chart_date) for 'all')
-- One row per (grain, period, country, track_id) that charted at least once in that period:
-- * days     chart days the track was on that country's Top 200 in the period
-- * streams  Top 200 streams summed over those days (the stream-weighted similarity uses these)
-- 'global' is kept; the page excludes it by default.
CREATE OR REPLACE TABLE similarity_country_tracks AS
WITH e AS (
    SELECT chart_date, country, track_id, coalesce(streams, 0) AS streams
    FROM chart_entries
    WHERE chart = 'top200'
),
p AS (
    SELECT 'quarter' AS grain, CAST(date_trunc('quarter', chart_date) AS DATE) AS period, * FROM e
    UNION ALL
    SELECT 'year' AS grain, CAST(date_trunc('year', chart_date) AS DATE) AS period, * FROM e
    UNION ALL
    SELECT 'all' AS grain, (SELECT min(chart_date) FROM e) AS period, * FROM e
)
SELECT grain, period, country, track_id, count(*) AS days, sum(streams) AS streams
FROM p
GROUP BY grain, period, country, track_id;

-- Step 2: one row per (grain, period, country) with its coverage and set size.
-- * days / period_days = coverage: chart days the country has vs. chart days any country has in the
--   period (late starters and gaps get a smaller, less comparable track set).
-- * n_tracks = |set|, streams = total Top 200 streams, norm = sqrt(sum(track streams^2)) for cosine.
CREATE OR REPLACE TABLE similarity_country_periods AS
WITH cd AS (
    SELECT DISTINCT chart_date, country FROM chart_entries WHERE chart = 'top200'
),
p AS (
    SELECT 'quarter' AS grain, CAST(date_trunc('quarter', chart_date) AS DATE) AS period, * FROM cd
    UNION ALL
    SELECT 'year' AS grain, CAST(date_trunc('year', chart_date) AS DATE) AS period, * FROM cd
    UNION ALL
    SELECT 'all' AS grain, (SELECT min(chart_date) FROM cd) AS period, * FROM cd
),
days AS (SELECT grain, period, country, count(*) AS days FROM p GROUP BY grain, period, country),
period_days AS (
    SELECT grain, period, count(DISTINCT chart_date) AS period_days FROM p GROUP BY grain, period
),
sets AS (
    SELECT grain, period, country, count(*) AS n_tracks, sum(streams) AS streams,
           sqrt(sum(CAST(streams AS DOUBLE) * streams)) AS norm
    FROM similarity_country_tracks
    GROUP BY grain, period, country
)
SELECT s.grain, s.period,
       CASE s.grain
           WHEN 'quarter' THEN strftime(s.period, '%Y') || '-Q' || CAST(quarter(s.period) AS VARCHAR)
           WHEN 'year' THEN strftime(s.period, '%Y')
           ELSE 'All years'
       END AS period_label,
       s.country, c.iso3, coalesce(c.name, s.country) AS country_name, coalesce(c.region, '?') AS region,
       d.days, pd.period_days, CAST(d.days AS DOUBLE) / pd.period_days AS coverage,
       s.n_tracks, s.streams, s.norm
FROM sets s
JOIN days d USING (grain, period, country)
JOIN period_days pd USING (grain, period)
LEFT JOIN countries c ON c.iso2 = s.country;

INSERT OR REPLACE INTO table_registry VALUES
    ('similarity_country_tracks', 'public', 'derived',
     'Set of Top 200 tracks (days, streams) per country and quarter / year / all-years period'),
    ('similarity_country_periods', 'public', 'derived',
     'Per country and period: chart-day coverage, Top 200 set size, streams and stream-vector norm');
