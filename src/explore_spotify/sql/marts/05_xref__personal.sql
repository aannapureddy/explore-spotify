-- Entity resolution, private half (issue #10): resolve tracks from your streaming history and the
-- Web API tables to a track with audio features. PRIVATE - these rows reveal what you listen to.
-- Runs after 05_xref__charts.sql (uses norm_title, track_name_key, track_name_index and
-- track_features_resolved from there).
--
-- Resolution order per source track:
--   1. its track_id is a public id in track_features_resolved -> inherit that mapping
--      (method 'exact' / confidence 1.0 if it has features itself, else the chart's name match)
--   2. name - norm_text(title) + norm_text(primary artist)   (confidence 0.9)
--   3. name - norm_title(title) + norm_text(primary artist)  (confidence 0.75)
-- source_key is the source's track_id, or track_name_key(title, artist) = 'name:<artist>|<title>' for
-- rows without one (account-data history, local playlist files).
--
-- Objects:
--   track_xref_private  VIEW (source, source_key, track_id, method, confidence); sources
--                       'plays' | 'api_tracks' | 'playlist_tracks' | 'recent_plays'
--   track_xref          VIEW over track_xref_public + track_xref_private (private because of the latter)
--   plays_enriched      VIEW plays + resolved features + genres
-- Views (not tables) so API syncs, which do not rebuild marts, are reflected immediately.

CREATE OR REPLACE VIEW track_xref_private AS
WITH src AS (
    SELECT 'plays' AS source,
           coalesce(track_id, track_name_key(track_name, artist_name)) AS source_key,
           track_id, min(track_name) AS title, min(artist_name) AS artist
    FROM plays
    WHERE content_type = 'track' AND (track_id IS NOT NULL OR norm_text(track_name) <> '')
    GROUP BY ALL
    UNION ALL
    SELECT 'api_tracks', track_id, track_id, name, artist_names[1]
    FROM api_tracks
    UNION ALL
    SELECT 'playlist_tracks',
           coalesce(track_id, track_name_key(track_name, artist_names[1])),
           track_id, min(track_name), min(artist_names[1])
    FROM playlist_tracks
    WHERE track_id IS NOT NULL OR norm_text(track_name) <> ''
    GROUP BY ALL
    UNION ALL
    SELECT 'recent_plays', coalesce(track_id, track_name_key(track_name, artist_names[1])),
           track_id, min(track_name), min(artist_names[1])
    FROM recent_plays
    WHERE track_id IS NOT NULL OR norm_text(track_name) <> ''
    GROUP BY ALL
),
keyed AS (
    SELECT s.source, s.source_key,
           r.features_track_id, r.match_method, r.match_confidence,
           norm_text(s.artist) AS artist_key,
           norm_text(s.title)  AS text_key,
           CASE WHEN r.features_track_id IS NULL THEN norm_title(s.title) END AS title_key
    FROM src s
    LEFT JOIN track_features_resolved r ON r.track_id = s.track_id
)
SELECT k.source, k.source_key,
       coalesce(k.features_track_id, it.track_id, ii.track_id) AS track_id,
       CASE WHEN k.features_track_id IS NOT NULL THEN k.match_method ELSE 'name' END AS method,
       CASE WHEN k.features_track_id IS NOT NULL THEN k.match_confidence
            WHEN it.track_id IS NOT NULL THEN 0.9
            ELSE 0.75 END::DOUBLE AS confidence
FROM keyed k
LEFT JOIN track_name_index it
       ON k.features_track_id IS NULL AND it.kind = 'text'
      AND it.artist_key = k.artist_key AND it.title_key = k.text_key
LEFT JOIN track_name_index ii
       ON k.features_track_id IS NULL AND ii.kind = 'title'
      AND ii.artist_key = k.artist_key AND ii.title_key = k.title_key
WHERE coalesce(k.features_track_id, it.track_id, ii.track_id) IS NOT NULL;

CREATE OR REPLACE VIEW track_xref AS
SELECT source, source_key, track_id, method, confidence FROM track_xref_public
UNION ALL
SELECT source, source_key, track_id, method, confidence FROM track_xref_private;

-- Every play with its resolved features + genres (NULL when unresolved or not a music track).
CREATE OR REPLACE VIEW plays_enriched AS
SELECT p.*,
       x.track_id AS features_track_id, x.method AS match_method, x.confidence AS match_confidence,
       r.danceability, r.energy, r."key", r.loudness, r."mode", r.speechiness, r.acousticness,
       r.instrumentalness, r.liveness, r.valence, r.tempo, r.time_signature,
       r.duration_ms AS features_duration_ms, r.popularity, r.explicit, r.genres
FROM plays p
LEFT JOIN track_xref_private x
       ON x.source = 'plays' AND p.content_type = 'track'
      AND x.source_key = coalesce(p.track_id, track_name_key(p.track_name, p.artist_name))
LEFT JOIN track_features_resolved r ON r.track_id = x.track_id;

INSERT OR REPLACE INTO table_registry VALUES
    ('track_xref_private', 'private', 'derived', 'History / Web API tracks resolved to a track with audio features'),
    ('track_xref',         'private', 'derived', 'All track resolutions (public charts + private history / API)'),
    ('plays_enriched',     'private', 'derived', 'Your plays + resolved audio features + genres');
