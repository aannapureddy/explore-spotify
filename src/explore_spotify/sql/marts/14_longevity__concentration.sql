-- Page 14 (Longevity & Dominance): market concentration of Top 200 streams by artist, per country-month.
--
-- Streams are credited to the LEAD artist only (track_artists.position = 0) so totals are not double
-- counted. Everything is measured among *charting* artists (the Top 200 is a truncated distribution),
-- so the Gini here is "inequality among the artists who made the chart", not the whole catalogue.
--
-- longevity_artist_month: (country, month, artist) streams - feeds the Lorenz curve on the page.
-- longevity_concentration: (country, month) days, total_streams, artists, top10_share (share of streams
--   going to the month's 10 biggest artists), gini (sorted-rank formula, 0 = equal, -> 1 = one artist
--   takes everything) and hhi (Herfindahl index, sum of squared shares).
CREATE OR REPLACE TABLE longevity_artist_month AS
SELECT e.country, CAST(date_trunc('month', e.chart_date) AS DATE) AS month,
       coalesce(ta.artist_id, 'track:' || e.track_id) AS artist_id,
       sum(e.streams) AS streams
FROM chart_entries e
LEFT JOIN track_artists ta ON ta.track_id = e.track_id AND ta.position = 0
WHERE e.chart = 'top200' AND e.streams IS NOT NULL
GROUP BY ALL;

CREATE OR REPLACE TABLE longevity_concentration AS
WITH ranked AS (
    SELECT country, month, streams,
           row_number() OVER (PARTITION BY country, month ORDER BY streams, artist_id)           AS asc_rank,
           row_number() OVER (PARTITION BY country, month ORDER BY streams DESC, artist_id)      AS desc_rank,
           sum(streams) OVER (PARTITION BY country, month)                                       AS total
    FROM longevity_artist_month
    WHERE streams > 0
),
days AS (
    SELECT country, CAST(date_trunc('month', chart_date) AS DATE) AS month,
           count(DISTINCT chart_date) AS days
    FROM chart_entries WHERE chart = 'top200' GROUP BY ALL
)
SELECT r.country, r.month, any_value(d.days) AS days,
       any_value(r.total)                                                    AS total_streams,
       CAST(count(*) AS INTEGER)                                             AS artists,
       sum(r.streams) FILTER (WHERE r.desc_rank <= 10) / any_value(r.total)  AS top10_share,
       2.0 * sum(r.asc_rank * r.streams) / (count(*) * any_value(r.total))
           - (count(*) + 1.0) / count(*)                                     AS gini,
       sum((r.streams / r.total) ^ 2)                                        AS hhi
FROM ranked r
LEFT JOIN days d USING (country, month)
GROUP BY r.country, r.month;

INSERT OR REPLACE INTO table_registry VALUES
    ('longevity_artist_month', 'public', 'derived',
     'Top 200 streams per (country, month, lead artist)'),
    ('longevity_concentration', 'public', 'derived',
     'Per (country, month): top-10 artists share of Top 200 streams, Gini and HHI of artist streams');
