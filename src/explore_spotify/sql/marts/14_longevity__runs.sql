-- Page 14 (Longevity & Dominance): chart "runs" = consecutive days a track spends on a country's daily
-- Top 200 (gaps-and-islands).
--
-- Missing-data tolerance: the source has days where a country has no chart at all (scrape gaps; e.g.
-- 214 one-day and 125 two-day holes in the real data). Runs are built over each country's *chart days*
-- (days that have a chart), so a track is only "off the chart" on a day whose chart exists and does not
-- list it. Holes of up to LONGEVITY_MAX_MISSING_DAYS = 2 consecutive missing days are bridged; a longer
-- outage splits the country's history into separate "segments": runs never cross a segment boundary
-- and a run touching one is censored (we cannot see whether it survived).
--
-- Columns:
-- * run_no          1 = the track's first run in that country, 2+ = re-entries.
-- * start_date / end_date, chart_days (days actually listed), span_days (end - start + 1; bridged
--   missing days count - this is the run length used for survival).
-- * debut_position  position on start_date; peak_position = best position in the run.
-- * censored_left   run starts on the first chart day of a segment (the country's data start, or right
--                   after an outage) - its true debut is unknown; excluded from survival by default.
-- * censored_right  run ends on the last chart day of a segment (data end, e.g. global ends 2021-12-20,
--                   or right before an outage) - still alive when observation stopped (right-censored).
-- Caveat: small markets publish truncated charts (< 200 rows on many days), so a track near the bottom
-- can drop off simply because the chart got shorter that day.
CREATE OR REPLACE TABLE longevity_chart_days AS
WITH d AS (
    SELECT DISTINCT country, chart_date FROM chart_entries WHERE chart = 'top200'
),
g AS (
    SELECT country, chart_date,
           row_number() OVER (PARTITION BY country ORDER BY chart_date) AS di,
           coalesce(date_diff('day', lag(chart_date) OVER (PARTITION BY country ORDER BY chart_date),
                              chart_date), 1) AS gap
    FROM d
)
SELECT country, chart_date, di,
       sum(CASE WHEN gap > 1 + 2 THEN 1 ELSE 0 END)  -- > LONGEVITY_MAX_MISSING_DAYS missing days
           OVER (PARTITION BY country ORDER BY chart_date ROWS UNBOUNDED PRECEDING) AS seg
FROM g;

CREATE OR REPLACE TABLE longevity_runs AS
WITH e AS (
    SELECT country, track_id, chart_date, min(position) AS position, sum(streams) AS streams
    FROM chart_entries
    WHERE chart = 'top200'
    GROUP BY country, track_id, chart_date
),
seg_bounds AS (
    SELECT country, seg, min(di) AS seg_first, max(di) AS seg_last
    FROM longevity_chart_days GROUP BY country, seg
),
isl AS (
    SELECT e.country, e.track_id, e.chart_date, e.position, e.streams, d.di, d.seg,
           d.di - row_number() OVER (PARTITION BY e.country, e.track_id ORDER BY e.chart_date) AS island
    FROM e JOIN longevity_chart_days d USING (country, chart_date)
),
runs AS (
    SELECT country, track_id, seg, island,
           min(chart_date)                       AS start_date,
           max(chart_date)                       AS end_date,
           count(*)                              AS chart_days,
           arg_min(position, chart_date)         AS debut_position,
           min(position)                         AS peak_position,
           arg_max(position, chart_date)         AS final_position,
           sum(streams)                          AS streams,
           min(di)                               AS first_di,
           max(di)                               AS last_di
    FROM isl
    GROUP BY country, track_id, seg, island
)
SELECT r.country, r.track_id,
       CAST(row_number() OVER (PARTITION BY r.country, r.track_id ORDER BY r.start_date) AS INTEGER) AS run_no,
       r.start_date, r.end_date,
       CAST(r.chart_days AS INTEGER)                                         AS chart_days,
       CAST(date_diff('day', r.start_date, r.end_date) + 1 AS INTEGER)       AS span_days,
       r.debut_position, r.peak_position, r.final_position, r.streams,
       r.first_di = b.seg_first                                              AS censored_left,
       r.last_di = b.seg_last                                                AS censored_right
FROM runs r
JOIN seg_bounds b USING (country, seg)
ORDER BY r.country, r.start_date, r.track_id;

INSERT OR REPLACE INTO table_registry VALUES
    ('longevity_chart_days', 'public', 'derived',
     'Per country: each Top 200 chart day with its index and data segment (outages > 2 days split segments)'),
    ('longevity_runs', 'public', 'derived',
     'Consecutive-day runs on the daily Top 200 per (country, track) with debut/peak position and censoring flags');
