-- Page 15 (Seasonality): per-track yearly seasonality profile + December streams per country.
--
-- seasonality_track_year - one row per (track, calendar year) with any Top 200 streams, pooled over
--   every country chart EXCEPT 'global' (which would double count). Months without streams count as 0
--   (the track was off the charts - chart data is censored at #200).
--   * peak_month      month with the most streams that year (ties -> earliest month)
--   * peak_streams    streams in the peak month; year_streams = whole year
--   * median_other    median monthly streams over the 11 other months (zero-filled)
--   * peak_share      peak_streams / year_streams
--   * peak_ratio      peak_streams / greatest(median_other, 1)
--   * pre_peak_streams streams two months BEFORE the peak month (may fall in the previous year; 0 when
--                    off-chart or before the data starts). Low = the peak is a (re-)entry, which
--                    separates a December comeback from the January tail of an autumn release.
--   * months_charted  months with any streams; peak_countries = countries charting it in the peak month
--   A track is "seasonal" when the same peak month dominates in >= 2 years (see analytics/seasonality.py);
--   peak_month = 12 => holiday track ("All I Want for Christmas Is You", "Last Christmas", ...).
--
-- seasonality_december_tracks - one row per (country, year, track) of December Top 200 streams,
--   'global' included. The page joins it with the detected holiday tracks for the "Christmas index".
CREATE OR REPLACE TABLE seasonality_track_year AS
WITH m AS (
    SELECT track_id,
           CAST(year(chart_date) AS INTEGER)  AS year,
           CAST(month(chart_date) AS INTEGER) AS month,
           sum(streams)                       AS streams,
           count(DISTINCT country)            AS countries,
           min(position)                      AS best_position
    FROM chart_entries
    WHERE chart = 'top200' AND streams IS NOT NULL AND country <> 'global'
    GROUP BY ALL
),
ty AS (
    SELECT track_id, year,
           sum(streams)                          AS year_streams,
           count(*)                              AS months_charted,
           min(best_position)                    AS best_position,
           arg_max(month, streams * 100 - month) AS peak_month   -- ties -> earliest month
    FROM m GROUP BY track_id, year
),
filled AS (   -- zero-fill the 12 months of every track-year
    SELECT ty.track_id, ty.year, mo.month, coalesce(m.streams, 0) AS streams, ty.peak_month
    FROM ty
    CROSS JOIN (SELECT CAST(range AS INTEGER) AS month FROM range(1, 13)) mo
    LEFT JOIN m ON m.track_id = ty.track_id AND m.year = ty.year AND m.month = mo.month
),
other AS (
    SELECT track_id, year,
           max(streams) FILTER (WHERE month = peak_month)                 AS peak_streams,
           quantile_cont(streams, 0.5) FILTER (WHERE month <> peak_month) AS median_other
    FROM filled GROUP BY track_id, year
)
SELECT
    ty.track_id,
    ty.year,
    ty.peak_month,
    o.peak_streams,
    o.median_other,
    ty.year_streams,
    o.peak_streams / ty.year_streams             AS peak_share,
    o.peak_streams / greatest(o.median_other, 1) AS peak_ratio,
    coalesce(pre.streams, 0)                     AS pre_peak_streams,
    ty.months_charted,
    pm.countries                                 AS peak_countries,
    ty.best_position
FROM ty
JOIN other o ON o.track_id = ty.track_id AND o.year = ty.year
LEFT JOIN m pm ON pm.track_id = ty.track_id AND pm.year = ty.year AND pm.month = ty.peak_month
LEFT JOIN m pre
       ON pre.track_id = ty.track_id
      AND pre.year * 12 + pre.month = ty.year * 12 + ty.peak_month - 2
ORDER BY ty.track_id, ty.year;

CREATE OR REPLACE TABLE seasonality_december_tracks AS
SELECT country,
       CAST(year(chart_date) AS INTEGER) AS year,
       track_id,
       sum(streams)                      AS streams,
       count(*)                          AS days,
       min(position)                     AS best_position
FROM chart_entries
WHERE chart = 'top200' AND streams IS NOT NULL AND month(chart_date) = 12
GROUP BY ALL
ORDER BY country, year, track_id;

INSERT OR REPLACE INTO table_registry VALUES
    ('seasonality_track_year', 'public', 'derived',
     'Per track and year: peak month, peak/median-other-month streams (pooled Top 200, ex-global)'),
    ('seasonality_december_tracks', 'public', 'derived',
     'Per country, year and track: December Top 200 streams (for the holiday "Christmas index")');
