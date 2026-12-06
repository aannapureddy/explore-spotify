-- Page 14 (Longevity & Dominance): per-track and per-artist summaries of `longevity_runs`.
--
-- longevity_track_country: one row per (country, track) that ever made that country's Top 200.
-- longevity_artists: one row per (scope, artist) where scope is a country code ('global' = the worldwide
--   chart) or 'all' (any Top 200 chart anywhere). Every credited artist counts (track_artists, any
--   position). `titles` counts DISTINCT normalised titles (norm_title from 05_xref), not track ids: the
--   same recording has different Spotify ids per market/release and would otherwise hide one-hit wonders.
--   One-hit wonder = titles = 1; `lead_titles` = 1 means the artist was the lead credit on that hit
--   (0 = they only ever charted as a featured artist). top_track_* / longest_run_days describe the
--   artist's biggest track by streams in that scope (for a one-hit wonder: the hit itself).
CREATE OR REPLACE TABLE longevity_track_country AS
SELECT r.country, r.track_id,
       coalesce(nullif(norm_title(t.name), ''), r.track_id) AS title_key,
       min(r.start_date)                       AS first_date,
       max(r.end_date)                         AS last_date,
       CAST(count(*) AS INTEGER)               AS runs,
       CAST(sum(r.chart_days) AS INTEGER)      AS chart_days,
       max(r.span_days)                        AS longest_run_days,
       min(r.peak_position)                    AS peak_position,
       sum(r.streams)                          AS streams
FROM longevity_runs r
LEFT JOIN tracks t USING (track_id)
GROUP BY r.country, r.track_id, t.name;

CREATE OR REPLACE TABLE longevity_artists AS
WITH credits AS (
    SELECT tc.*, ta.artist_id, ta.position = 0 AS is_lead
    FROM longevity_track_country tc
    JOIN track_artists ta USING (track_id)
),
by_country AS (
    SELECT country AS scope, artist_id,
           CAST(count(DISTINCT title_key) AS INTEGER)                        AS titles,
           CAST(count(DISTINCT title_key) FILTER (WHERE is_lead) AS INTEGER) AS lead_titles,
           CAST(count(DISTINCT track_id) AS INTEGER)                         AS track_ids,
           arg_max(track_id, streams)                                        AS top_track_id,
           max(longest_run_days)                                             AS longest_run_days,
           sum(chart_days)                                                   AS chart_days,
           min(peak_position)                                                AS peak_position,
           sum(streams)                                                      AS streams,
           min(first_date)                                                   AS first_date,
           CAST(1 AS INTEGER)                                                AS countries
    FROM credits GROUP BY country, artist_id
),
credits_all AS (  -- per (artist, track) across every chart
    SELECT artist_id, track_id, any_value(title_key) AS title_key, bool_or(is_lead) AS is_lead,
           max(longest_run_days) AS longest_run_days, sum(chart_days) AS chart_days,
           min(peak_position) AS peak_position, sum(streams) AS streams, min(first_date) AS first_date
    FROM credits GROUP BY artist_id, track_id
),
all_scope AS (
    SELECT 'all' AS scope, a.artist_id,
           CAST(count(DISTINCT title_key) AS INTEGER)                        AS titles,
           CAST(count(DISTINCT title_key) FILTER (WHERE is_lead) AS INTEGER) AS lead_titles,
           CAST(count(DISTINCT track_id) AS INTEGER)                         AS track_ids,
           arg_max(track_id, streams)                                        AS top_track_id,
           max(longest_run_days)                                             AS longest_run_days,
           sum(chart_days)                                                   AS chart_days,
           min(peak_position)                                                AS peak_position,
           sum(streams)                                                      AS streams,
           min(first_date)                                                   AS first_date,
           any_value(c.countries)                                            AS countries
    FROM credits_all a
    JOIN (SELECT artist_id, CAST(count(DISTINCT country) AS INTEGER) AS countries FROM credits GROUP BY artist_id) c
      USING (artist_id)
    GROUP BY a.artist_id
)
SELECT s.scope, s.artist_id, coalesce(ar.name, s.artist_id) AS artist_name,
       s.titles, s.lead_titles, s.track_ids, s.countries,
       s.top_track_id, t.name AS top_track_name, t.primary_artist_name AS top_track_artist,
       s.longest_run_days, s.chart_days, s.peak_position, s.streams, s.first_date
FROM (SELECT * FROM by_country UNION ALL SELECT * FROM all_scope) s
LEFT JOIN artists ar USING (artist_id)
LEFT JOIN tracks t ON t.track_id = s.top_track_id;

INSERT OR REPLACE INTO table_registry VALUES
    ('longevity_track_country', 'public', 'derived',
     'Per (country, track) Top 200 summary: first/last date, runs, chart days, longest run, peak, streams'),
    ('longevity_artists', 'public', 'derived',
     'Per (scope = country or all, artist): distinct charting titles (one-hit wonders = 1), top track, longest run');
