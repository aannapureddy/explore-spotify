-- Chart Explorer (page 10): one row per (chart, track) that ever charted, for the fast search box and
-- the search-result table. Materialised because it aggregates the whole of chart_entries.
--   countries         distinct countries charted in, excluding the 'global' chart
--   peak_position     best position on any chart of this type (global or a country)
--   global_peak       best position on the Global chart (NULL if it never charted globally)
--   days_on_chart     distinct dates on which it was on at least one chart of this type
--   streams_global    streams counted while on the Global Top 200 (NULL for viral50)
--   streams_countries streams counted while on country Top 200s, excluding Global (NULL for viral50)
--   name_key / artist_key / search_key   norm_text() forms used by the fuzzy search

CREATE OR REPLACE TABLE chartexp_track_summary AS
WITH credits AS (
    SELECT ta.track_id,
           string_agg(a.name, ', ' ORDER BY ta.position) AS artists,
           arg_min(a.name, ta.position)                  AS primary_artist
    FROM track_artists ta
    JOIN artists a USING (artist_id)
    WHERE ta.track_id IN (SELECT DISTINCT track_id FROM chart_entries)
    GROUP BY ta.track_id
),
agg AS (
    SELECT chart,
           track_id,
           count(DISTINCT country) FILTER (WHERE country <> 'global')  AS countries,
           min(position)                                               AS peak_position,
           min(position) FILTER (WHERE country = 'global')             AS global_peak,
           min(chart_date)                                             AS first_date,
           max(chart_date)                                             AS last_date,
           count(DISTINCT chart_date)                                  AS days_on_chart,
           sum(streams) FILTER (WHERE country = 'global')              AS streams_global,
           sum(streams) FILTER (WHERE country <> 'global')             AS streams_countries
    FROM chart_entries
    GROUP BY chart, track_id
)
SELECT agg.chart,
       agg.track_id,
       coalesce(t.name, agg.track_id)                               AS name,
       coalesce(c.primary_artist, t.primary_artist_name)            AS primary_artist,
       coalesce(c.artists, t.primary_artist_name)                   AS artists,
       CAST(agg.countries AS INTEGER)                               AS countries,
       agg.peak_position,
       agg.global_peak,
       agg.first_date,
       agg.last_date,
       CAST(agg.days_on_chart AS INTEGER)                           AS days_on_chart,
       CAST(agg.streams_global AS BIGINT)                           AS streams_global,
       CAST(agg.streams_countries AS BIGINT)                        AS streams_countries,
       norm_text(t.name)                                            AS name_key,
       norm_text(coalesce(c.primary_artist, t.primary_artist_name)) AS artist_key,
       norm_text(coalesce(t.name, '') || ' ' || coalesce(c.artists, t.primary_artist_name, '')) AS search_key
FROM agg
LEFT JOIN tracks t USING (track_id)
LEFT JOIN credits c USING (track_id)
ORDER BY agg.chart, agg.days_on_chart DESC, agg.track_id;

INSERT OR REPLACE INTO table_registry VALUES
    ('chartexp_track_summary', 'public', 'derived',
     'Chart Explorer: per (chart, track) peak, days on chart, countries, streams + search keys');
