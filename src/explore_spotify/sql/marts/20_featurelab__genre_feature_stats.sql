-- Audio Feature Lab (page 20): long-format per-(genre, feature) distribution summary used by the
-- genre ranking strip (mean with inter-quartile range). Public: features dataset only.

CREATE OR REPLACE TABLE featurelab_genre_feature_stats AS
WITH long AS (
    UNPIVOT (
        SELECT
            g.genre,
            f.danceability::DOUBLE      AS danceability,
            f.energy::DOUBLE            AS energy,
            f.loudness::DOUBLE          AS loudness,
            f.speechiness::DOUBLE       AS speechiness,
            f.acousticness::DOUBLE      AS acousticness,
            f.instrumentalness::DOUBLE  AS instrumentalness,
            f.liveness::DOUBLE          AS liveness,
            f.valence::DOUBLE           AS valence,
            f.tempo::DOUBLE             AS tempo,
            f.duration_ms / 60000.0     AS duration_min,
            f.popularity::DOUBLE        AS popularity
        FROM track_genres g
        JOIN track_features f USING (track_id)
    )
    ON danceability, energy, loudness, speechiness, acousticness, instrumentalness, liveness, valence,
       tempo, duration_min, popularity
    INTO NAME feature VALUE value
)
SELECT
    genre,
    feature,
    count(*)                       AS n,
    avg(value)                     AS mean,
    stddev_samp(value)             AS std,
    quantile_cont(value, 0.25)     AS q25,
    median(value)                  AS median,
    quantile_cont(value, 0.75)     AS q75,
    min(value)                     AS min,
    max(value)                     AS max
FROM long
GROUP BY genre, feature
ORDER BY feature, genre;

INSERT OR REPLACE INTO table_registry VALUES
    ('featurelab_genre_feature_stats', 'public', 'derived',
     'Per-genre, per-feature mean / std / quartiles (Audio Feature Lab ranking strip)');
