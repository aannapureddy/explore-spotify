-- Hit Diffusion (page 13): one row per (track, chart country) on the daily Top 200, incl. 'global'.
--
-- first_date / first_top10_date   first day on that country's Top 200 / in its top 10
-- peak_position, days_on_chart, streams   over the track's whole life in that country
-- censored / censor_reason        the first appearance is NOT a trustworthy "arrival" date:
--     'data_start'   first_date falls in the country's first 14 days of data (diffusion_censor_windows)
--     'after_gap'    first_date falls in the 14 days after a > 7-day hole in that country's data
--     'late_country' the country's data started after the track's first appearance anywhere, so it
--                    may have charted there before we were watching
-- top10_censored                  same test for first_top10_date (NULL when it never made the top 10)
-- track_origin_date               the track's first appearance on ANY Top 200 (incl. global)
-- track_eligible                  the track's spread is observable: it first appeared >= 14 days after
--                                 the very first chart day AND that earliest appearance is uncensored
-- origin_date                     first uncensored appearance among countries (global excluded)
-- days_after_origin               first_date - origin_date (uncensored, eligible tracks only)
-- lead_vs_global_days             global first_date - first_date (> 0: this country charted it before the
--                                 Global Top 200); NULL when censored or the global row is censored/missing

CREATE OR REPLACE TABLE diffusion_first_seen AS
WITH fs AS (
    SELECT track_id, country,
           min(chart_date)                                   AS first_date,
           min(chart_date) FILTER (WHERE position <= 10)     AS first_top10_date,
           min(position)                                     AS peak_position,
           count(*)                                          AS days_on_chart,
           sum(streams)                                      AS streams
    FROM chart_entries
    WHERE chart = 'top200'
    GROUP BY track_id, country
),
t AS (
    SELECT track_id, min(first_date) AS track_origin_date FROM fs GROUP BY track_id
),
data_start AS (SELECT min(data_start) AS d FROM diffusion_coverage),
flagged AS (
    SELECT fs.*,
           t.track_origin_date,
           (SELECT w.reason FROM diffusion_censor_windows w
             WHERE w.country = fs.country AND fs.first_date BETWEEN w.window_start AND w.window_end
             LIMIT 1)                                        AS window_reason,
           cv.data_start > t.track_origin_date               AS late_country,
           EXISTS (SELECT 1 FROM diffusion_censor_windows w
                   WHERE w.country = fs.country
                     AND fs.first_top10_date BETWEEN w.window_start AND w.window_end) AS top10_in_window
    FROM fs
    JOIN t USING (track_id)
    JOIN diffusion_coverage cv USING (country)
),
reasons AS (
    SELECT *,
           coalesce(window_reason, CASE WHEN late_country THEN 'late_country' END) AS censor_reason
    FROM flagged
),
track_level AS (
    SELECT track_id,
           -- earliest appearance anywhere is itself uncensored (by a window) and not in the first 14 days
           min(first_date) FILTER (WHERE window_reason IS NULL) = min(first_date)
               AND min(first_date) >= (SELECT d FROM data_start) + 14          AS track_eligible,
           min(first_date) FILTER (WHERE censor_reason IS NULL AND country <> 'global') AS origin_date,
           min(first_date) FILTER (WHERE censor_reason IS NULL AND country = 'global')  AS global_first_date
    FROM reasons
    GROUP BY track_id
)
SELECT r.track_id,
       r.country,
       c.iso3,
       coalesce(c.name, r.country)                               AS country_name,
       c.region,
       r.first_date,
       r.first_top10_date,
       CAST(r.peak_position AS INTEGER)                          AS peak_position,
       CAST(r.days_on_chart AS INTEGER)                          AS days_on_chart,
       CAST(r.streams AS BIGINT)                                 AS streams,
       r.censor_reason IS NOT NULL                               AS censored,
       r.censor_reason,
       CASE WHEN r.first_top10_date IS NOT NULL
            THEN r.censor_reason IS NOT NULL OR r.top10_in_window END AS top10_censored,
       r.track_origin_date,
       coalesce(tl.track_eligible, FALSE)                        AS track_eligible,
       CASE WHEN tl.track_eligible THEN tl.origin_date END       AS origin_date,
       CASE WHEN tl.track_eligible AND r.censor_reason IS NULL AND r.country <> 'global'
            THEN CAST(r.first_date - tl.origin_date AS INTEGER) END AS days_after_origin,
       CASE WHEN tl.track_eligible AND r.censor_reason IS NULL AND r.country <> 'global'
                 AND r.first_top10_date IS NOT NULL AND NOT r.top10_in_window
            THEN CAST(r.first_top10_date - tl.origin_date AS INTEGER) END AS top10_days_after_origin,
       CASE WHEN tl.track_eligible AND r.censor_reason IS NULL AND r.country <> 'global'
            THEN CAST(tl.global_first_date - r.first_date AS INTEGER) END AS lead_vs_global_days
FROM reasons r
JOIN track_level tl USING (track_id)
LEFT JOIN countries c ON c.iso2 = r.country
ORDER BY r.track_id, r.first_date, r.country;

INSERT OR REPLACE INTO table_registry VALUES
    ('diffusion_first_seen', 'public', 'derived',
     'Hit Diffusion: per (track, country) first Top 200 / top-10 date, censoring flags, days after origin, lead vs global');
