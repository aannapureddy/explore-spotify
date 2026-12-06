-- Chart Explorer (page 10): weekly chart per (chart, country, ISO week), top 20 kept, for bump charts.
--
-- Weekly rank = tracks ordered by their AVERAGE daily position over the chart days published that
-- week, where a day the track was off the chart counts as (chart size + 1), i.e. 201 for top200 and 51
-- for viral50. This rewards staying power: one day at #1 does not beat seven days at #3.
-- Ties break on best position, then streams, then track_id.
--   week          Monday of the ISO week (date_trunc('week', chart_date))
--   week_days     distinct chart dates published for this chart/country that week (1..7)
--   days_on       days this track was on the chart that week
--   avg_position  the ranking score described above
--   best_position best daily position that week

CREATE OR REPLACE TABLE chartexp_weekly_top AS
WITH daily AS (
    SELECT chart, country, chart_date, position, track_id, streams,
           CAST(date_trunc('week', chart_date) AS DATE) AS week
    FROM chart_entries
),
week_size AS (
    SELECT chart, country, week,
           count(DISTINCT chart_date) AS week_days,
           max(position)              AS chart_size
    FROM daily
    GROUP BY chart, country, week
),
per_track AS (
    SELECT chart, country, week, track_id,
           count(*)      AS days_on,
           sum(position) AS pos_sum,
           min(position) AS best_position,
           sum(streams)  AS streams
    FROM daily
    GROUP BY chart, country, week, track_id
),
scored AS (
    SELECT p.chart, p.country, p.week, p.track_id,
           CAST(w.week_days AS INTEGER) AS week_days,
           CAST(p.days_on AS INTEGER)   AS days_on,
           (p.pos_sum + (w.week_days - p.days_on)
               * (CASE p.chart WHEN 'viral50' THEN 50 WHEN 'top200' THEN 200 ELSE w.chart_size END + 1))
               / w.week_days            AS avg_position,
           p.best_position,
           CAST(p.streams AS BIGINT)    AS streams
    FROM per_track p
    JOIN week_size w USING (chart, country, week)
)
SELECT chart, country, week,
       CAST(row_number() OVER (
           PARTITION BY chart, country, week
           ORDER BY avg_position, best_position, streams DESC NULLS LAST, track_id) AS INTEGER) AS weekly_rank,
       track_id, week_days, days_on, round(avg_position, 2) AS avg_position, best_position, streams
FROM scored
QUALIFY weekly_rank <= 20
ORDER BY chart, country, week, weekly_rank;

INSERT OR REPLACE INTO table_registry VALUES
    ('chartexp_weekly_top', 'public', 'derived',
     'Chart Explorer: weekly top 20 per chart/country/ISO week by mean daily position (off-chart days = size+1)');
