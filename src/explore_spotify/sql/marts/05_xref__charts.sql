-- Entity resolution, public half (issue #10): map every public track_id (chart ids included) to a
-- track_id that has audio features, so charts can be joined with features & genres.
--
-- The same recording has different Spotify ids per market / release, so only ~29% of Top 200 streams
-- have an exact id match in track_features. Resolution order for each source track:
--   1. exact - the id itself has features                                        (confidence 1.0)
--   2. name  - same norm_text(title) + norm_text(primary artist)                 (confidence 0.9)
--   3. name  - same norm_title(title) + norm_text(primary artist), i.e. equal    (confidence 0.75)
--              after dropping "feat./ft./with" credits and remaster / radio-edit / version suffixes
-- Ties are broken deterministically: highest popularity, then smallest track_id.
--
-- Objects (all PUBLIC - derived only from charts + the features dataset):
--   norm_title(s)            macro
--   track_name_key(t, a)     macro: 'name:<artist>|<title>' key for sources without a track id
--   track_name_index         best features track per (kind, artist_key, title_key)
--   track_xref_public        (source = 'charts', source_key, track_id, method, confidence)
--   track_features_resolved  any public track_id -> features (+ genres list)
--   chart_entries_enriched   VIEW: chart_entries + track name/artist + resolved features + genres

-- Title normalisation for matching: lowercase + accent fold, drop credit / version decorations, then
-- norm_text (punctuation removed, whitespace collapsed). Remixes, live and acoustic versions are kept
-- (different recordings). Falls back to norm_text(s) if stripping would leave nothing.
CREATE OR REPLACE MACRO norm_title(s) AS coalesce(nullif(norm_text(
    regexp_replace(
        regexp_replace(
            lower(strip_accents(coalesce(s, ''))),
            -- bracketed: (feat. X) [ft. X] (with X) (Remastered 2011) (2011 Remaster) (Radio Edit) (Mono) (From "Film")
            '\s*[\(\[]\s*(?:feat\b|ft\b|featuring\b|with\b|prod\b|remaster|\d{4}\s+(?:digital(?:ly)?\s+)?remaster|radio\s+(?:edit|version|mix)\b|single\s+(?:edit|version)\b|album\s+version\b|original\s+version\b|mono\b|stereo\b|from\s)[^\)\]]*[\)\]]',
            ' ', 'g'),
        -- dash suffixes: " - Remastered 2011", " - 2011 Remaster", " - Radio Edit", " - feat. X", " - From "Film""
        '\s+[-\x{2013}\x{2014}]\s+(?:feat\b|ft\b|featuring\b|with\b|remaster|\d{4}\s+(?:digital(?:ly)?\s+)?remaster|radio\s+(?:edit|version|mix)\b|single\s+(?:edit|version)\b|album\s+version\b|original\s+version\b|mono\b|stereo\b|from\s).*$',
        '')
), ''), norm_text(s));

CREATE OR REPLACE MACRO track_name_key(title, artist) AS 'name:' || norm_text(artist) || '|' || norm_text(title);

CREATE OR REPLACE TABLE track_name_index AS
WITH f AS (
    SELECT tf.track_id,
           norm_text(t.primary_artist_name)          AS artist_key,
           norm_text(t.name)                         AS text_key,
           norm_title(t.name)                        AS title_key,
           coalesce(tf.popularity, t.popularity, -1) AS pop
    FROM track_features tf
    JOIN tracks t USING (track_id)
    WHERE norm_text(t.primary_artist_name) <> '' AND norm_text(t.name) <> ''
)
SELECT 'text' AS kind, artist_key, text_key AS title_key,
       first(track_id ORDER BY pop DESC, track_id) AS track_id, count(*) AS candidates
FROM f GROUP BY artist_key, text_key
UNION ALL
SELECT 'title' AS kind, artist_key, title_key,
       first(track_id ORDER BY pop DESC, track_id) AS track_id, count(*) AS candidates
FROM f GROUP BY artist_key, title_key;

CREATE OR REPLACE TABLE track_xref_public AS
WITH src AS (
    SELECT t.track_id AS source_key, t.name, t.primary_artist_name,
           t.track_id IN (SELECT track_id FROM track_features) AS has_features
    FROM (SELECT DISTINCT track_id FROM chart_entries) c
    JOIN tracks t USING (track_id)
),
keyed AS (
    SELECT source_key,
           norm_text(primary_artist_name) AS artist_key,
           norm_text(name)                AS text_key,
           norm_title(name)               AS title_key
    FROM src
    WHERE NOT has_features
)
SELECT 'charts' AS source, source_key, source_key AS track_id, 'exact' AS method, 1.0::DOUBLE AS confidence
FROM src WHERE has_features
UNION ALL
SELECT 'charts', k.source_key, coalesce(it.track_id, ii.track_id), 'name',
       CASE WHEN it.track_id IS NOT NULL THEN 0.9 ELSE 0.75 END::DOUBLE
FROM keyed k
LEFT JOIN track_name_index it ON it.kind = 'text'  AND it.artist_key = k.artist_key AND it.title_key = k.text_key
LEFT JOIN track_name_index ii ON ii.kind = 'title' AND ii.artist_key = k.artist_key AND ii.title_key = k.title_key
WHERE k.artist_key <> '' AND coalesce(it.track_id, ii.track_id) IS NOT NULL;

-- Any public track_id (features ids + resolved chart ids) -> audio features of its resolved track.
-- One row per track_id; join on track_id and read features / genres without caring how it matched.
CREATE OR REPLACE TABLE track_features_resolved AS
WITH ids AS (
    SELECT track_id, track_id AS features_track_id, 'exact' AS match_method, 1.0::DOUBLE AS match_confidence
    FROM track_features
    UNION ALL
    SELECT source_key, track_id, method, confidence
    FROM track_xref_public
    WHERE method = 'name' AND source_key NOT IN (SELECT track_id FROM track_features)
),
g AS (SELECT track_id, list(genre ORDER BY genre) AS genres FROM track_genres GROUP BY track_id)
SELECT ids.track_id, ids.features_track_id, ids.match_method, ids.match_confidence,
       f.danceability, f.energy, f."key", f.loudness, f."mode", f.speechiness, f.acousticness,
       f.instrumentalness, f.liveness, f.valence, f.tempo, f.time_signature, f.duration_ms,
       f.popularity, f.explicit, g.genres
FROM ids
JOIN track_features f ON f.track_id = ids.features_track_id
LEFT JOIN g ON g.track_id = ids.features_track_id
ORDER BY ids.track_id;

-- Chart rows with the track's name / primary artist and resolved features + genres (NULL when the
-- track could not be resolved). A VIEW: materialising 26M wide rows would cost far more than the join.
CREATE OR REPLACE VIEW chart_entries_enriched AS
SELECT c.chart_date, c.country, c.chart, c.position, c.track_id, c.streams, c.trend,
       t.name AS track_name, t.primary_artist_name AS artist_name,
       r.features_track_id, r.match_method, r.match_confidence,
       r.danceability, r.energy, r."key", r.loudness, r."mode", r.speechiness, r.acousticness,
       r.instrumentalness, r.liveness, r.valence, r.tempo, r.time_signature, r.duration_ms,
       r.popularity, r.explicit, r.genres
FROM chart_entries c
LEFT JOIN tracks t ON t.track_id = c.track_id
LEFT JOIN track_features_resolved r ON r.track_id = c.track_id;

INSERT OR REPLACE INTO table_registry VALUES
    ('track_name_index',        'public', 'derived', 'Best audio-features track per normalised (primary artist, title) key'),
    ('track_xref_public',       'public', 'derived', 'Chart track ids resolved to a track with audio features (exact id or name match)'),
    ('track_features_resolved', 'public', 'derived', 'Any public track_id (chart ids included) -> resolved audio features + genres'),
    ('chart_entries_enriched',  'public', 'derived', 'Chart entries + track name/artist + resolved audio features + genres');
