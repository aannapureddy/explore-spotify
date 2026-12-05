-- Chart Explorer (page 10): one row per (chart, artist) credited on a charting track, for artist search.
-- Built from chart_entries x track_artists (every credited artist, not just the primary one).
--   tracks            distinct charting tracks credited to the artist
--   countries         distinct countries charted in, excluding the 'global' chart
--   peak_position     best position of any of their tracks on any chart of this type
--   days_on_chart     distinct dates with at least one of their tracks on a chart of this type
--   streams_global    streams of their tracks while on the Global Top 200 (NULL for viral50)

CREATE OR REPLACE TABLE chartexp_artist_summary AS
WITH agg AS (
    SELECT ce.chart,
           ta.artist_id,
           count(DISTINCT ce.track_id)                                      AS tracks,
           count(DISTINCT ce.country) FILTER (WHERE ce.country <> 'global') AS countries,
           min(ce.position)                                                 AS peak_position,
           min(ce.chart_date)                                               AS first_date,
           max(ce.chart_date)                                               AS last_date,
           count(DISTINCT ce.chart_date)                                    AS days_on_chart,
           sum(ce.streams) FILTER (WHERE ce.country = 'global')             AS streams_global
    FROM chart_entries ce
    JOIN track_artists ta USING (track_id)
    GROUP BY ce.chart, ta.artist_id
)
SELECT agg.chart,
       agg.artist_id,
       coalesce(a.name, agg.artist_id)    AS name,
       CAST(agg.tracks AS INTEGER)        AS tracks,
       CAST(agg.countries AS INTEGER)     AS countries,
       agg.peak_position,
       agg.first_date,
       agg.last_date,
       CAST(agg.days_on_chart AS INTEGER) AS days_on_chart,
       CAST(agg.streams_global AS BIGINT) AS streams_global,
       norm_text(a.name)                  AS name_key
FROM agg
LEFT JOIN artists a USING (artist_id)
ORDER BY agg.chart, agg.days_on_chart DESC, agg.artist_id;

INSERT OR REPLACE INTO table_registry VALUES
    ('chartexp_artist_summary', 'public', 'derived',
     'Chart Explorer: per (chart, artist) charting tracks, peak, days on chart, countries + search key');
