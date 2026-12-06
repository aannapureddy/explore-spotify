-- Page 41 (Playlist Analyzer): one row per playlist entry with track metadata, a normalised song key for
-- duplicate detection and the resolved audio features (via track_xref_private, 05_xref__personal.sql).
-- PRIVATE: derived from the live Web API tables (13_api.sql).
-- A VIEW (like track_xref_private) so `explore-spotify api sync playlists`, which does not rebuild marts,
-- is reflected immediately.
--
-- Keys:
--   track_key  the Spotify track id, or track_name_key(title, artist) for local files (same key that
--              track_xref_private uses for source 'playlist_tracks')
--   song_key   'song:<norm artist>|<norm_title(title)>' - the same recording saved under different ids
--              (other market / album / "Remastered 2011") collapses to one key. Falls back to track_key.

CREATE OR REPLACE VIEW playlists_entries AS
WITH pt AS (
    SELECT p.*,
           coalesce(p.track_id, track_name_key(p.track_name, p.artist_names[1])) AS track_key
    FROM playlist_tracks p
),
x AS (
    SELECT source_key, track_id AS features_track_id, method, confidence
    FROM track_xref_private
    WHERE source = 'playlist_tracks'
),
j AS (
    SELECT pt.playlist_id, pt.position, pt.track_id, pt.track_key,
           coalesce(pt.track_name, a.name)                        AS track_name,
           coalesce(pt.artist_ids, a.artist_ids)                  AS artist_ids,
           coalesce(pt.artist_names, a.artist_names)              AS artist_names,
           coalesce(pt.album_name, a.album_name)                  AS album_name,
           coalesce(pt.duration_ms, a.duration_ms)                AS duration_ms,
           pt.added_at, pt.added_by, coalesce(pt.is_local, false) AS is_local,
           a.release_date,
           TRY_CAST(left(a.release_date, 4) AS INTEGER)           AS release_year,
           coalesce(a.explicit, r.explicit)                       AS explicit,
           a.popularity,
           x.features_track_id, x.method AS match_method, x.confidence AS match_confidence,
           r.danceability, r.energy, r.loudness, r.speechiness, r.acousticness, r.instrumentalness,
           r.liveness, r.valence, r.tempo,
           r.genres AS feature_genres
    FROM pt
    LEFT JOIN api_tracks a ON a.track_id = pt.track_id
    LEFT JOIN x ON x.source_key = pt.track_key
    LEFT JOIN track_features_resolved r ON r.track_id = x.features_track_id
)
SELECT j.*,
       artist_names[1] AS artist_name,
       CASE WHEN norm_text(track_name) = '' THEN track_key
            ELSE 'song:' || norm_text(artist_names[1]) || '|' || norm_title(track_name) END AS song_key
FROM j;

INSERT OR REPLACE INTO table_registry VALUES
    ('playlists_entries', 'private', 'derived',
     'Your playlist entries + track metadata, normalised song key and resolved audio features (Web API)');
