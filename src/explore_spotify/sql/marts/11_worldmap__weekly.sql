-- Page 11 (World Map): one row per (ISO week, country) from the daily Top 200.
--
-- * week          Monday of the ISO week (date_trunc('week', chart_date)); `iso_week` is e.g. '2020-W05'.
-- * days          chart days present that week (1..7; partial weeks at the edges / gaps in the source).
-- * total_streams sum of Top 200 streams over the week; `streams_per_day` = total_streams / days.
-- * top_track_*   the #1 track by streams summed over the week (ties -> smallest track_id).
-- * top_artist_*  the top lead artist (track_artists.position = 0) by summed weekly streams.
-- * local_share   share of the week's streams from tracks NOT on the Global Top 200 that same week
--                 (a proxy for "local hits"; language is not in the source). NULL for 'global' and for
--                 weeks without a global chart.
-- 'global' (no iso3) is kept so the page can show the worldwide #1 timeline; maps filter on iso3.
CREATE OR REPLACE TABLE worldmap_weekly AS
WITH e AS (
    SELECT CAST(date_trunc('week', chart_date) AS DATE) AS week, chart_date, country, track_id, position,
           streams
    FROM chart_entries
    WHERE chart = 'top200' AND streams IS NOT NULL
),
cw AS (
    SELECT week, country, count(DISTINCT chart_date) AS days, sum(streams) AS total_streams
    FROM e GROUP BY week, country
),
tw AS (
    SELECT week, country, track_id, sum(streams) AS streams, min(position) AS best_position,
           count(*) FILTER (WHERE position = 1) AS days_at_1
    FROM e GROUP BY week, country, track_id
),
global_weeks AS (SELECT DISTINCT week FROM tw WHERE country = 'global'),
global_tracks AS (SELECT week, track_id FROM tw WHERE country = 'global'),
local AS (
    SELECT tw.week, tw.country,
           coalesce(sum(tw.streams) FILTER (WHERE g.track_id IS NULL), 0) AS local_streams
    FROM tw
    LEFT JOIN global_tracks g ON g.week = tw.week AND g.track_id = tw.track_id
    WHERE tw.country <> 'global' AND tw.week IN (SELECT week FROM global_weeks)
    GROUP BY tw.week, tw.country
),
top_track AS (
    SELECT week, country, track_id, streams, best_position, days_at_1
    FROM tw
    QUALIFY row_number() OVER (PARTITION BY week, country ORDER BY streams DESC, track_id) = 1
),
lead AS (
    SELECT track_id, min(artist_id) AS artist_id FROM track_artists WHERE position = 0 GROUP BY track_id
),
aw AS (
    SELECT tw.week, tw.country, coalesce(l.artist_id, artist_key(t.primary_artist_name)) AS artist_id,
           sum(tw.streams) AS streams
    FROM tw
    LEFT JOIN lead l ON l.track_id = tw.track_id
    LEFT JOIN tracks t ON t.track_id = tw.track_id AND l.track_id IS NULL
    GROUP BY ALL
),
top_artist AS (
    SELECT week, country, artist_id, streams
    FROM aw
    WHERE artist_id IS NOT NULL
    QUALIFY row_number() OVER (PARTITION BY week, country ORDER BY streams DESC, artist_id) = 1
)
SELECT
    cw.week,
    strftime(cw.week, '%G-W%V')                                   AS iso_week,
    cw.country,
    c.iso3,
    c.name                                                        AS country_name,
    c.region,
    c.lat,
    c.lon,
    cw.days,
    cw.total_streams,
    cw.total_streams / cw.days                                    AS streams_per_day,
    tt.track_id                                                   AS top_track_id,
    coalesce(t.name, tt.track_id)                                 AS top_track_name,
    coalesce(la.name, t.primary_artist_name)                      AS top_track_artist,
    tt.streams                                                    AS top_track_streams,
    tt.streams / cw.total_streams                                 AS top_track_share,
    tt.days_at_1                                                  AS top_track_days_at_1,
    ta.artist_id                                                  AS top_artist_id,
    coalesce(a.name, ta.artist_id)                                AS top_artist_name,
    ta.streams                                                    AS top_artist_streams,
    ta.streams / cw.total_streams                                 AS top_artist_share,
    lo.local_streams / cw.total_streams                           AS local_share
FROM cw
JOIN countries c ON c.iso2 = cw.country
LEFT JOIN top_track tt ON tt.week = cw.week AND tt.country = cw.country
LEFT JOIN tracks t ON t.track_id = tt.track_id
LEFT JOIN lead l ON l.track_id = tt.track_id
LEFT JOIN artists la ON la.artist_id = l.artist_id
LEFT JOIN top_artist ta ON ta.week = cw.week AND ta.country = cw.country
LEFT JOIN artists a ON a.artist_id = ta.artist_id
LEFT JOIN local lo ON lo.week = cw.week AND lo.country = cw.country
ORDER BY cw.week, cw.country;

INSERT OR REPLACE INTO table_registry VALUES
    ('worldmap_weekly', 'public', 'derived',
     'Per ISO week and country: #1 track and top lead artist by Top 200 streams, totals, shares');
