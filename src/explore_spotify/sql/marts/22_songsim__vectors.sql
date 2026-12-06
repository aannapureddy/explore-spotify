-- Song Similarity (page 22): standardised audio-feature vectors for nearest-neighbour search.
-- PUBLIC - derived only from the public features dataset (track_features + shared track dims).
--
-- songsim_feature_stats  one row per raw feature: mean / std (population) / min / max over track_features
-- songsim_vectors        one row per features track: display columns + `vec FLOAT[12]`
--
-- Vector layout (1-based, see analytics/songsim.py VECTOR_DIMS - keep the two in sync):
--   1 danceability  2 energy  3 loudness  4 speechiness  5 acousticness  6 instrumentalness
--   7 liveness  8 valence  9 tempo          -- z-scores (x - mean) / std; NULL -> 0 (the mean)
--   10 key_sin  11 key_cos                  -- key on the circle of FIFTHS (C-G-D-..), so keys a fifth
--                                              apart are neighbours; unit circle * sqrt(2) gives each
--                                              coordinate ~unit variance; key -1 (unknown) -> (0, 0)
--   12 mode                                 -- z-scored 1 = major / 0 = minor
-- Pages query it with array_cosine_similarity(vec, ?::FLOAT[12]); per-feature weights are applied at
-- query time by rebuilding the array ([vec[1] * w1, ...]), so the table stays weight-agnostic.
-- song_key = norm_text(primary artist) | norm_title(title): the features dataset lists the same song
-- under several track ids (album / single / compilation), so results are de-duplicated on it.

CREATE OR REPLACE TABLE songsim_feature_stats AS
WITH s AS (
    SELECT
        avg(danceability) AS danceability_mean,      stddev_pop(danceability) AS danceability_std,
        min(danceability) AS danceability_min,       max(danceability) AS danceability_max,
        avg(energy) AS energy_mean,                  stddev_pop(energy) AS energy_std,
        min(energy) AS energy_min,                   max(energy) AS energy_max,
        avg(loudness) AS loudness_mean,              stddev_pop(loudness) AS loudness_std,
        min(loudness) AS loudness_min,               max(loudness) AS loudness_max,
        avg(speechiness) AS speechiness_mean,        stddev_pop(speechiness) AS speechiness_std,
        min(speechiness) AS speechiness_min,         max(speechiness) AS speechiness_max,
        avg(acousticness) AS acousticness_mean,      stddev_pop(acousticness) AS acousticness_std,
        min(acousticness) AS acousticness_min,       max(acousticness) AS acousticness_max,
        avg(instrumentalness) AS instrumentalness_mean, stddev_pop(instrumentalness) AS instrumentalness_std,
        min(instrumentalness) AS instrumentalness_min,  max(instrumentalness) AS instrumentalness_max,
        avg(liveness) AS liveness_mean,              stddev_pop(liveness) AS liveness_std,
        min(liveness) AS liveness_min,               max(liveness) AS liveness_max,
        avg(valence) AS valence_mean,                stddev_pop(valence) AS valence_std,
        min(valence) AS valence_min,                 max(valence) AS valence_max,
        avg(tempo) AS tempo_mean,                    stddev_pop(tempo) AS tempo_std,
        min(tempo) AS tempo_min,                     max(tempo) AS tempo_max,
        avg("mode") AS mode_mean,                    stddev_pop("mode") AS mode_std,
        min("mode") AS mode_min,                     max("mode") AS mode_max
    FROM track_features
)
SELECT feature, mean, std, min, max
FROM (
    SELECT 'danceability' AS feature, danceability_mean AS mean, danceability_std AS std,
           danceability_min AS min, danceability_max AS max, 1 AS ord FROM s
    UNION ALL SELECT 'energy', energy_mean, energy_std, energy_min, energy_max, 2 FROM s
    UNION ALL SELECT 'loudness', loudness_mean, loudness_std, loudness_min, loudness_max, 3 FROM s
    UNION ALL SELECT 'speechiness', speechiness_mean, speechiness_std, speechiness_min, speechiness_max, 4 FROM s
    UNION ALL SELECT 'acousticness', acousticness_mean, acousticness_std, acousticness_min, acousticness_max, 5 FROM s
    UNION ALL SELECT 'instrumentalness', instrumentalness_mean, instrumentalness_std,
                     instrumentalness_min, instrumentalness_max, 6 FROM s
    UNION ALL SELECT 'liveness', liveness_mean, liveness_std, liveness_min, liveness_max, 7 FROM s
    UNION ALL SELECT 'valence', valence_mean, valence_std, valence_min, valence_max, 8 FROM s
    UNION ALL SELECT 'tempo', tempo_mean, tempo_std, tempo_min, tempo_max, 9 FROM s
    UNION ALL SELECT 'mode', mode_mean, mode_std, mode_min, mode_max, 12 FROM s
) u
ORDER BY ord;

CREATE OR REPLACE TABLE songsim_vectors AS
WITH st AS (
    PIVOT (SELECT feature, mean, nullif(std, 0) AS std FROM songsim_feature_stats)
    ON feature IN ('danceability', 'energy', 'loudness', 'speechiness', 'acousticness',
                   'instrumentalness', 'liveness', 'valence', 'tempo', 'mode')
    USING first(mean) AS m, first(std) AS s
),
art AS (
    SELECT ta.track_id,
           list(ta.artist_id ORDER BY ta.position, ta.artist_id) AS artist_ids,
           string_agg(a.name, ', ' ORDER BY ta.position, ta.artist_id) AS artists
    FROM track_artists ta
    JOIN artists a USING (artist_id)
    WHERE ta.track_id IN (SELECT track_id FROM track_features)
    GROUP BY ta.track_id
),
g AS (
    SELECT track_id, list(genre ORDER BY genre) AS genres
    FROM track_genres
    WHERE track_id IN (SELECT track_id FROM track_features)
    GROUP BY track_id
)
SELECT
    f.track_id,
    coalesce(t.name, f.track_id)                                        AS name,
    coalesce(t.primary_artist_name, '')                                 AS artist,
    coalesce(art.artists, t.primary_artist_name, '')                    AS artists,
    coalesce(art.artist_ids, [artist_key(t.primary_artist_name)])       AS artist_ids,
    coalesce(g.genres, []::VARCHAR[])                                   AS genres,
    coalesce(f.popularity, t.popularity)                                AS popularity,
    norm_text(t.primary_artist_name) || '|' || norm_title(t.name)       AS song_key,
    f.danceability, f.energy, f.loudness, f.speechiness, f.acousticness, f.instrumentalness,
    f.liveness, f.valence, f.tempo, f."key", f."mode",
    [
        coalesce((f.danceability     - st.danceability_m)     / st.danceability_s,     0),
        coalesce((f.energy           - st.energy_m)           / st.energy_s,           0),
        coalesce((f.loudness         - st.loudness_m)         / st.loudness_s,         0),
        coalesce((f.speechiness      - st.speechiness_m)      / st.speechiness_s,      0),
        coalesce((f.acousticness     - st.acousticness_m)     / st.acousticness_s,     0),
        coalesce((f.instrumentalness - st.instrumentalness_m) / st.instrumentalness_s, 0),
        coalesce((f.liveness         - st.liveness_m)         / st.liveness_s,         0),
        coalesce((f.valence          - st.valence_m)          / st.valence_s,          0),
        coalesce((f.tempo            - st.tempo_m)            / st.tempo_s,            0),
        CASE WHEN f."key" BETWEEN 0 AND 11 THEN sqrt(2) * sin(2 * pi() * ((f."key" * 7) % 12) / 12) ELSE 0 END,
        CASE WHEN f."key" BETWEEN 0 AND 11 THEN sqrt(2) * cos(2 * pi() * ((f."key" * 7) % 12) / 12) ELSE 0 END,
        coalesce((f."mode"           - st.mode_m)             / st.mode_s,             0)
    ]::FLOAT[12]                                                        AS vec
FROM track_features f
CROSS JOIN st
LEFT JOIN tracks t USING (track_id)
LEFT JOIN art USING (track_id)
LEFT JOIN g USING (track_id)
ORDER BY f.track_id;

INSERT OR REPLACE INTO table_registry VALUES
    ('songsim_feature_stats', 'public', 'derived', 'Mean / std / range of each audio feature (Song Similarity standardisation)'),
    ('songsim_vectors',       'public', 'derived', 'Standardised audio-feature vectors FLOAT[12] per track for nearest-neighbour search');
