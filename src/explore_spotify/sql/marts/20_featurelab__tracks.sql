-- Audio Feature Lab (page 20): one row per track with features, display names and genres.
-- A cheap view over the public features dataset; the page and `analytics/featurelab.py` read it.

CREATE OR REPLACE VIEW featurelab_tracks AS
SELECT
    f.track_id,
    coalesce(t.name, f.track_id)                    AS name,
    coalesce(t.primary_artist_name, '')             AS artist,
    coalesce(g.genres, '')                          AS genres,      -- 'acoustic, pop' (alphabetical)
    coalesce(g.n_genres, 0)                         AS n_genres,
    f.danceability, f.energy, f."key", f.loudness, f."mode", f.speechiness, f.acousticness,
    f.instrumentalness, f.liveness, f.valence, f.tempo, f.time_signature, f.duration_ms,
    f.duration_ms / 60000.0                         AS duration_min,
    f.popularity, f.explicit
FROM track_features f
LEFT JOIN tracks t USING (track_id)
LEFT JOIN (
    SELECT track_id, string_agg(genre, ', ' ORDER BY genre) AS genres, count(*) AS n_genres
    FROM track_genres GROUP BY track_id
) g USING (track_id);

INSERT OR REPLACE INTO table_registry VALUES
    ('featurelab_tracks', 'public', 'derived', 'Tracks with audio features, names and genres (Audio Feature Lab)');
