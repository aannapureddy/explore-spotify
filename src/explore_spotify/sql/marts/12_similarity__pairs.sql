-- Page 12 (Country Similarity), step 3: pairwise similarity for every country pair and period.
--
-- Stored in BOTH directions (country_a -> country_b and back) so "similarity to X" is one filter; every
-- pair of countries that charted in the same period has a row, including pairs with no shared track.
-- * jaccard  |A ∩ B| / |A ∪ B| of the two Top 200 track sets (similarity_country_tracks)
-- * cosine   cosine similarity of the two stream vectors over tracks (= cosine of stream-share vectors,
--            since cosine ignores scale): big shared hits count more than one-day overlaps.
-- * min_coverage  the lower of the two countries' chart-day coverage (pages filter on it).
CREATE OR REPLACE TABLE similarity_pairs AS
WITH shared AS (
    SELECT a.grain, a.period, a.country AS country_a, b.country AS country_b,
           count(*) AS n_shared,
           sum(CAST(a.streams AS DOUBLE) * b.streams) AS dot
    FROM similarity_country_tracks a
    JOIN similarity_country_tracks b
      ON a.grain = b.grain AND a.period = b.period AND a.track_id = b.track_id AND a.country < b.country
    GROUP BY a.grain, a.period, a.country, b.country
),
both_ways AS (
    SELECT * FROM shared
    UNION ALL
    SELECT grain, period, country_b AS country_a, country_a AS country_b, n_shared, dot FROM shared
)
SELECT a.grain, a.period, a.period_label,
       a.country AS country_a, b.country AS country_b,
       a.n_tracks AS n_a, b.n_tracks AS n_b,
       coalesce(s.n_shared, 0) AS n_shared,
       coalesce(s.n_shared, 0) / CAST(a.n_tracks + b.n_tracks - coalesce(s.n_shared, 0) AS DOUBLE) AS jaccard,
       CASE WHEN a.norm > 0 AND b.norm > 0 THEN coalesce(s.dot, 0) / (a.norm * b.norm) END AS cosine,
       least(a.coverage, b.coverage) AS min_coverage
FROM similarity_country_periods a
JOIN similarity_country_periods b
  ON a.grain = b.grain AND a.period = b.period AND a.country <> b.country
LEFT JOIN both_ways s
  ON s.grain = a.grain AND s.period = a.period AND s.country_a = a.country AND s.country_b = b.country;

INSERT OR REPLACE INTO table_registry VALUES
    ('similarity_pairs', 'public', 'derived',
     'Jaccard (track sets) and cosine (stream vectors) similarity of every country pair per period');
