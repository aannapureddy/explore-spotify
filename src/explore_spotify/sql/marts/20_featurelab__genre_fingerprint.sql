-- Audio Feature Lab (page 20): per-genre "fingerprint" - the mean of every audio feature.
-- A track filed under several genres counts once in each of them. Public: features dataset only.

CREATE OR REPLACE TABLE featurelab_genre_fingerprint AS
SELECT
    g.genre,
    count(*)                                  AS n_tracks,
    avg(f.danceability)                       AS danceability,
    avg(f.energy)                             AS energy,
    avg(f.loudness)                           AS loudness,
    avg(f.speechiness)                        AS speechiness,
    avg(f.acousticness)                       AS acousticness,
    avg(f.instrumentalness)                   AS instrumentalness,
    avg(f.liveness)                           AS liveness,
    avg(f.valence)                            AS valence,
    avg(f.tempo)                              AS tempo,
    avg(f.duration_ms) / 60000.0              AS duration_min,
    avg(f.popularity)                         AS popularity,
    avg(f."mode")                             AS share_major,
    avg(f.explicit::INTEGER)                  AS share_explicit
FROM track_genres g
JOIN track_features f USING (track_id)
GROUP BY g.genre
ORDER BY g.genre;

INSERT OR REPLACE INTO table_registry VALUES
    ('featurelab_genre_fingerprint', 'public', 'derived',
     'Per-genre mean of every audio feature (Audio Feature Lab genre fingerprint)');
