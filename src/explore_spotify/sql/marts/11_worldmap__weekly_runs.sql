-- Page 11 (World Map): consecutive-week runs of the same weekly #1 track per country
-- (gaps-and-islands over worldmap_weekly; a missing week breaks a run).
-- `end_week` is the Monday of the run's last week; `weeks` is the run length.
CREATE OR REPLACE TABLE worldmap_no1_runs AS
WITH w AS (
    SELECT country, country_name, iso3, week, top_track_id, top_track_name, top_track_artist,
           top_track_streams,
           CAST(date_diff('day', DATE '2000-01-03', week) / 7 AS BIGINT)
             - row_number() OVER (PARTITION BY country, top_track_id ORDER BY week) AS island
    FROM worldmap_weekly
    WHERE top_track_id IS NOT NULL
)
SELECT
    country,
    any_value(country_name)        AS country_name,
    any_value(iso3)                AS iso3,
    top_track_id                   AS track_id,
    any_value(top_track_name)      AS track_name,
    any_value(top_track_artist)    AS artist_name,
    min(week)                      AS start_week,
    max(week)                      AS end_week,
    count(*)                       AS weeks,
    sum(top_track_streams)         AS streams
FROM w
GROUP BY country, top_track_id, island
ORDER BY country, start_week;

INSERT OR REPLACE INTO table_registry VALUES
    ('worldmap_no1_runs', 'public', 'derived',
     'Runs of consecutive weeks at #1 (by weekly Top 200 streams) per country and track');
