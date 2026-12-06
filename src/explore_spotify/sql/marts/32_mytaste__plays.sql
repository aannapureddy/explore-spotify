-- My Taste (page 32): one row per music play with its resolved audio features, genres and whether the
-- song was on a Top 200 chart around the time you played it. PRIVATE: derived from your history.
-- Runs after 05_xref__* (plays_enriched, norm_title, track_name_key) and 30_mylistening__plays.
--
-- Columns
--   started_at / ms_played / is_stream / creator / creator_key / title   from mylistening_plays
--   country          lower-case conn_country (matches chart_entries.country)
--   song_key         the play's track_id, or track_name_key(title, artist) when it has none
--                    (same key as track_xref_private.source_key)
--   has_features     the track resolved to a row of the features dataset (#10)
--   <features>       danceability ... loudness of the resolved track; genres = its genre list
--   chart_eligible   the play's date lies inside the Top 200 data (2017-01-01 .. 2021-12-31); the
--                    mainstream flags are only meaningful for these plays
--   on_local_chart   the song was on the Top 200 of the country you played it in, within +-7 days
--   on_global_chart  ... on the Global Top 200 within +-7 days
--   on_chart         either of the two (the "mainstream" flag)
--
-- A play matches a chart track when any of these agree: the raw track_id, the resolved features
-- track (track_features_resolved), or norm_text(primary artist) + norm_title(title) - the last one
-- catches chart tracks that have no audio features (~56% of Top 200 streams).
-- Chart days are collapsed to islands per (song, country) - consecutive chart days at most 15 days
-- apart, whose +-7 day windows touch - so the range join with plays stays small.

CREATE OR REPLACE TABLE mytaste_plays AS
WITH p AS (
    SELECT m.play_key, m.started_at, m.ms_played, m.is_stream, m.creator, m.creator_key, m.title,
           lower(m.conn_country)                                         AS country,
           timezone('UTC', m.started_at)::DATE                           AS play_date,
           coalesce(e.track_id, track_name_key(e.track_name, e.artist_name)) AS song_key,
           e.track_id, e.track_name, e.artist_name,
           e.features_track_id, e.match_method, e.match_confidence,
           e.danceability, e.energy, e.valence, e.acousticness, e.instrumentalness, e.speechiness,
           e.liveness, e.tempo, e.loudness, e.popularity, e.genres
    FROM mylistening_plays m
    JOIN plays_enriched e USING (play_key)
    WHERE m.content_type = 'track' AND m.ms_played > 0
),
bounds AS (
    SELECT min(chart_date) AS first_day, max(chart_date) AS last_day
    FROM chart_entries WHERE chart = 'top200'
),
songs AS (
    SELECT song_key, any_value(track_id) AS track_id, any_value(features_track_id) AS features_track_id,
           norm_text(any_value(artist_name)) AS artist_key, norm_title(any_value(track_name)) AS title_key
    FROM p
    WHERE song_key IS NOT NULL AND play_date BETWEEN (SELECT first_day - 7 FROM bounds)
                                                 AND (SELECT last_day + 7 FROM bounds)
    GROUP BY song_key
),
chart_tracks AS (
    SELECT c.track_id, r.features_track_id, norm_text(t.primary_artist_name) AS artist_key, t.name
    FROM (SELECT DISTINCT track_id FROM chart_entries WHERE chart = 'top200') c
    LEFT JOIN tracks t USING (track_id)
    LEFT JOIN track_features_resolved r USING (track_id)
),
chart_named AS (  -- title keys only for chart tracks by artists you played (norm_title is costly)
    SELECT track_id, artist_key, norm_title(name) AS title_key
    FROM chart_tracks
    WHERE artist_key IN (SELECT artist_key FROM songs WHERE artist_key <> '')
),
pairs AS (
    SELECT s.song_key, c.track_id AS chart_track_id FROM songs s JOIN chart_tracks c ON c.track_id = s.track_id
    UNION
    SELECT s.song_key, c.track_id FROM songs s JOIN chart_tracks c ON c.features_track_id = s.features_track_id
    UNION
    SELECT s.song_key, c.track_id FROM songs s
    JOIN chart_named c ON c.artist_key = s.artist_key AND c.title_key = s.title_key
    WHERE s.title_key <> ''
),
chart_days AS (
    SELECT DISTINCT pr.song_key, e.country, e.chart_date
    FROM pairs pr
    JOIN chart_entries e ON e.track_id = pr.chart_track_id
    WHERE e.chart = 'top200'
      AND (e.country = 'global' OR e.country IN (SELECT DISTINCT country FROM p WHERE country IS NOT NULL))
),
gaps AS (
    SELECT *, CASE WHEN chart_date - lag(chart_date) OVER w <= 15 THEN 0 ELSE 1 END AS new_island
    FROM chart_days
    WINDOW w AS (PARTITION BY song_key, country ORDER BY chart_date)
),
numbered AS (
    SELECT *, sum(new_island) OVER (PARTITION BY song_key, country ORDER BY chart_date
                                    ROWS UNBOUNDED PRECEDING) AS island
    FROM gaps
),
islands AS (
    SELECT song_key, country, min(chart_date) - 7 AS from_day, max(chart_date) + 7 AS to_day
    FROM numbered GROUP BY song_key, country, island
),
flags AS (
    SELECT p.play_key,
           bool_or(i.country = p.country)  AS on_local_chart,
           bool_or(i.country = 'global')   AS on_global_chart
    FROM p
    JOIN islands i ON i.song_key = p.song_key AND (i.country = p.country OR i.country = 'global')
                  AND p.play_date BETWEEN i.from_day AND i.to_day
    GROUP BY p.play_key
)
SELECT p.play_key, p.started_at, p.ms_played, p.is_stream, p.creator, p.creator_key, p.title, p.country,
       p.song_key, p.features_track_id, p.match_method, p.match_confidence,
       p.features_track_id IS NOT NULL                                           AS has_features,
       p.danceability, p.energy, p.valence, p.acousticness, p.instrumentalness, p.speechiness,
       p.liveness, p.tempo, p.loudness, p.popularity, p.genres,
       coalesce(p.play_date BETWEEN b.first_day AND b.last_day, false)           AS chart_eligible,
       coalesce(f.on_local_chart, false)                                         AS on_local_chart,
       coalesce(f.on_global_chart, false)                                        AS on_global_chart,
       coalesce(f.on_local_chart OR f.on_global_chart, false)                    AS on_chart
FROM p
CROSS JOIN bounds b
LEFT JOIN flags f USING (play_key)
ORDER BY p.started_at, p.play_key;

INSERT OR REPLACE INTO table_registry VALUES
    ('mytaste_plays', 'private', 'history',
     'My Taste: music plays + resolved audio features, genres and Top 200 (+-7 days) chart flags');
