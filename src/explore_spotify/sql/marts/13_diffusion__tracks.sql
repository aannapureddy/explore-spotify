-- Hit Diffusion (page 13): one row per track whose spread is observable (diffusion_first_seen.track_eligible
-- and at least one uncensored country). Names come from chartexp_track_summary (page 10's search mart).
--
-- origin_country      earliest uncensored country (global excluded); ties -> most streams there, then iso2
-- n_origin_ties       countries sharing that first day (big releases often debut in many at once)
-- countries_reached   countries with an uncensored first appearance (global excluded)
-- countries_charted   all countries it ever charted in, censored or not (global excluded)
-- days_to_half        days from origin until half (rounded up) of countries_reached had charted it
-- days_to_all         days from origin to the last uncensored first appearance
-- global_first_date   first day on the Global Top 200 (NULL if never, or censored)
-- global_peak         best Global Top 200 position (NULL if never)
-- origin_lead_days    global_first_date - origin_date
-- days_observed       days between origin and the end of the data (short = spread may be unfinished)

CREATE OR REPLACE TABLE diffusion_tracks AS
WITH f AS (
    SELECT * FROM diffusion_first_seen WHERE track_eligible
),
c AS (
    SELECT *,
           row_number() OVER (PARTITION BY track_id ORDER BY days_after_origin, country) AS k,
           count(*) OVER (PARTITION BY track_id)                                      AS n
    FROM f
    WHERE days_after_origin IS NOT NULL
),
origin AS (
    SELECT track_id, country AS origin_country
    FROM c
    WHERE days_after_origin = 0
    QUALIFY row_number() OVER (PARTITION BY track_id ORDER BY streams DESC NULLS LAST, country) = 1
),
agg AS (
    SELECT track_id,
           any_value(origin_date)                                         AS origin_date,
           count(*) FILTER (WHERE days_after_origin = 0)                  AS n_origin_ties,
           count(*)                                                       AS countries_reached,
           max(days_after_origin) FILTER (WHERE k = (n + 1) // 2)         AS days_to_half,
           max(days_after_origin)                                         AS days_to_all,
           sum(streams)                                                   AS streams_countries
    FROM c
    GROUP BY track_id
),
other AS (
    SELECT track_id,
           count(*) FILTER (WHERE country <> 'global')                    AS countries_charted,
           min(first_date) FILTER (WHERE country = 'global' AND NOT censored) AS global_first_date,
           min(peak_position) FILTER (WHERE country = 'global')           AS global_peak,
           sum(streams) FILTER (WHERE country = 'global')                 AS streams_global,
           any_value(track_origin_date)                                   AS track_origin_date
    FROM f
    GROUP BY track_id
),
data_end AS (SELECT max(data_end) AS d FROM diffusion_coverage WHERE country <> 'global')
SELECT a.track_id,
       coalesce(s.name, t.name, a.track_id)                          AS name,
       coalesce(s.artists, t.primary_artist_name)                    AS artists,
       og.origin_country,
       coalesce(co.name, og.origin_country)                           AS origin_country_name,
       a.origin_date,
       o.track_origin_date,
       CAST(a.n_origin_ties AS INTEGER)                              AS n_origin_ties,
       CAST(a.countries_reached AS INTEGER)                          AS countries_reached,
       CAST(o.countries_charted AS INTEGER)                          AS countries_charted,
       CAST(a.days_to_half AS INTEGER)                               AS days_to_half,
       CAST(a.days_to_all AS INTEGER)                                AS days_to_all,
       o.global_first_date,
       o.global_peak,
       CAST(o.global_first_date - a.origin_date AS INTEGER)          AS origin_lead_days,
       CAST(o.streams_global AS BIGINT)                              AS streams_global,
       CAST(a.streams_countries AS BIGINT)                           AS streams_countries,
       CAST((SELECT d FROM data_end) - a.origin_date AS INTEGER)     AS days_observed
FROM agg a
JOIN other o USING (track_id)
JOIN origin og USING (track_id)
LEFT JOIN chartexp_track_summary s ON s.chart = 'top200' AND s.track_id = a.track_id
LEFT JOIN tracks t ON t.track_id = a.track_id
LEFT JOIN countries co ON co.iso2 = og.origin_country
ORDER BY a.countries_reached DESC, a.days_to_half, a.track_id;

INSERT OR REPLACE INTO table_registry VALUES
    ('diffusion_tracks', 'public', 'derived',
     'Hit Diffusion: per observable track origin country, countries reached, days to 50%, global lead');
