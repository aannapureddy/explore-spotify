-- Page 21 (Sound of a Country): what each country's Top 200 *sounds* like, month by month.
--
-- Joins daily Top 200 streams (chart_entries) to audio features via track_features_resolved (issue #10;
-- about 44% of Top 200 streams resolve to a features row). Every mean is STREAM-WEIGHTED over the
-- streams that have features, so a track streamed 1M times counts 1000x a track streamed 1k times.
--
-- countrysound_monthly: one row per (country, month). 'global' (the worldwide chart) is kept.
--   month            first day of the month (DATE)
--   days             chart days present that month
--   total_streams    all Top 200 streams that month
--   feat_streams     streams of tracks with resolved audio features
--   coverage         feat_streams / total_streams (page warns / hides below 30%)
--   valence, energy, danceability, acousticness, speechiness, loudness
--                    stream-weighted means over feat_streams
--   tempo            stream-weighted mean BPM over tempo_streams (rows with tempo = 0 are white noise /
--                    bad analyses and are excluded from the tempo average only)
--   tempo_streams    streams with features and tempo > 0
--   major_share      share of feat_streams in major mode (mode = 1)
--   iso3, country_name, region, lat, lon from `countries` (iso3 NULL for 'global').
-- Regions / years are re-aggregated in the page by weighting each mean with its stream base.
--
-- countrysound_keymode: one row per (country, year, key, mode) with the streams of tracks in that key
-- and mode (key = -1 'not detected' is dropped). Feeds the circle-of-fifths chart.
CREATE OR REPLACE TABLE countrysound_monthly AS
WITH e AS (
    SELECT c.country,
           CAST(date_trunc('month', c.chart_date) AS DATE) AS month,
           c.chart_date,
           c.streams,
           r.track_id IS NOT NULL AS has_features,
           r.valence, r.energy, r.danceability, r.acousticness, r.speechiness, r.loudness,
           CASE WHEN r.tempo > 0 THEN r.tempo END AS tempo,
           r."mode"
    FROM chart_entries c
    LEFT JOIN track_features_resolved r ON r.track_id = c.track_id
    WHERE c.chart = 'top200' AND c.streams IS NOT NULL
),
agg AS (
    SELECT country, month,
           count(DISTINCT chart_date)                                      AS days,
           sum(streams)                                                    AS total_streams,
           coalesce(sum(streams) FILTER (WHERE has_features), 0)           AS feat_streams,
           sum(valence * streams)      FILTER (WHERE has_features)         AS s_valence,
           sum(energy * streams)       FILTER (WHERE has_features)         AS s_energy,
           sum(danceability * streams) FILTER (WHERE has_features)         AS s_danceability,
           sum(acousticness * streams) FILTER (WHERE has_features)         AS s_acousticness,
           sum(speechiness * streams)  FILTER (WHERE has_features)         AS s_speechiness,
           sum(loudness * streams)     FILTER (WHERE has_features)         AS s_loudness,
           sum(tempo * streams)        FILTER (WHERE tempo IS NOT NULL)    AS s_tempo,
           coalesce(sum(streams) FILTER (WHERE tempo IS NOT NULL), 0)      AS tempo_streams,
           coalesce(sum(streams) FILTER (WHERE "mode" = 1), 0)             AS major_streams
    FROM e
    GROUP BY country, month
)
SELECT a.country, co.iso3, co.name AS country_name, co.region, co.lat, co.lon, a.month,
       CAST(a.days AS INTEGER)                                AS days,
       a.total_streams,
       a.feat_streams,
       a.feat_streams / nullif(a.total_streams, 0)            AS coverage,
       a.s_valence      / nullif(a.feat_streams, 0)           AS valence,
       a.s_energy       / nullif(a.feat_streams, 0)           AS energy,
       a.s_danceability / nullif(a.feat_streams, 0)           AS danceability,
       a.s_acousticness / nullif(a.feat_streams, 0)           AS acousticness,
       a.s_speechiness  / nullif(a.feat_streams, 0)           AS speechiness,
       a.s_loudness     / nullif(a.feat_streams, 0)           AS loudness,
       a.s_tempo        / nullif(a.tempo_streams, 0)          AS tempo,
       a.tempo_streams,
       a.major_streams  / nullif(a.feat_streams, 0)           AS major_share
FROM agg a
JOIN countries co ON co.iso2 = a.country
ORDER BY a.country, a.month;

CREATE OR REPLACE TABLE countrysound_keymode AS
SELECT c.country,
       CAST(year(c.chart_date) AS INTEGER) AS year,
       CAST(r."key" AS INTEGER)            AS "key",
       CAST(r."mode" AS INTEGER)           AS "mode",
       sum(c.streams)                      AS streams
FROM chart_entries c
JOIN track_features_resolved r ON r.track_id = c.track_id
WHERE c.chart = 'top200' AND c.streams IS NOT NULL AND r."key" BETWEEN 0 AND 11 AND r."mode" IN (0, 1)
GROUP BY ALL
ORDER BY ALL;

INSERT OR REPLACE INTO table_registry VALUES
    ('countrysound_monthly', 'public', 'derived',
     'Per country and month: stream-weighted Top 200 audio-feature means, major-mode share, feature coverage'),
    ('countrysound_keymode', 'public', 'derived',
     'Per country, year, key and mode: Top 200 streams of tracks with resolved audio features');
