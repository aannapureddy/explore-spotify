-- My Taste (page 32): the Top 200's audio-feature profile per (month, country), weighted by streams.
-- PUBLIC: derived from charts + the features dataset only. The page compares it with your own
-- (minutes-weighted) profile over the same months.
--
-- Features come from track_features_resolved (#10), so only ~44% of Top 200 streams are covered;
-- `covered_streams` is the denominator of every mean and `streams` the month's total.
-- Monthly means can be recombined exactly over any set of months as
-- sum(mean * covered_streams) / sum(covered_streams).

CREATE OR REPLACE TABLE mytaste_chart_profile AS
SELECT
    date_trunc('month', e.chart_date)::DATE                                     AS month,
    e.country,
    sum(e.streams)                                                              AS streams,
    coalesce(sum(e.streams) FILTER (WHERE r.valence IS NOT NULL), 0)            AS covered_streams,
    sum(r.danceability * e.streams)     / sum(e.streams) FILTER (WHERE r.valence IS NOT NULL) AS danceability,
    sum(r.energy * e.streams)           / sum(e.streams) FILTER (WHERE r.valence IS NOT NULL) AS energy,
    sum(r.valence * e.streams)          / sum(e.streams) FILTER (WHERE r.valence IS NOT NULL) AS valence,
    sum(r.acousticness * e.streams)     / sum(e.streams) FILTER (WHERE r.valence IS NOT NULL) AS acousticness,
    sum(r.instrumentalness * e.streams) / sum(e.streams) FILTER (WHERE r.valence IS NOT NULL) AS instrumentalness,
    sum(r.speechiness * e.streams)      / sum(e.streams) FILTER (WHERE r.valence IS NOT NULL) AS speechiness,
    sum(r.liveness * e.streams)         / sum(e.streams) FILTER (WHERE r.valence IS NOT NULL) AS liveness,
    sum(r.tempo * e.streams)            / sum(e.streams) FILTER (WHERE r.valence IS NOT NULL) AS tempo,
    sum(r.loudness * e.streams)         / sum(e.streams) FILTER (WHERE r.valence IS NOT NULL) AS loudness
FROM chart_entries e
LEFT JOIN track_features_resolved r ON r.track_id = e.track_id
WHERE e.chart = 'top200' AND e.streams IS NOT NULL
GROUP BY ALL
ORDER BY month, country;

INSERT OR REPLACE INTO table_registry VALUES
    ('mytaste_chart_profile', 'public', 'derived',
     'My Taste: stream-weighted audio-feature profile of each Top 200 chart per month');
