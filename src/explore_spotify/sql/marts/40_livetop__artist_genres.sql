-- Page 40 (Live Top & Genres): genres of your top artists, grouped into coarse families.
-- PRIVATE: derived from the live Web API tables (13_api.sql) and the private artist_genres table.

-- Genre family by simple whole-word keyword matching on Spotify's micro-genres ('edmonton indie' is not
-- 'edm'). The first match wins, so the order matters: 'trip hop' is electronic before 'hip hop' is
-- checked, 'latin pop' is latin before 'pop', ...
CREATE OR REPLACE MACRO livetop_genre_family(g) AS
    CASE
        WHEN g IS NULL OR trim(g) = '' THEN 'other'
        WHEN regexp_matches(lower(g), '\b(?:trip hop|electronic|electronica|edm|house|techno|trance|dubstep|drum and bass|dnb|ambient|idm|synthwave|downtempo|big room|breakbeat|uk garage|hardstyle|bass music|future bass|chillwave|lo-fi beats|lofi|indietronica)\b')
            THEN 'electronic'
        WHEN regexp_matches(lower(g), '\b(?:hip hop|rap|trap|drill|grime|boom bap|phonk)\b')
            THEN 'hip hop'
        WHEN regexp_matches(lower(g), '\b(?:r&b|rnb|soul|funk|gospel|motown|quiet storm|new jack swing)\b')
            THEN 'r&b & soul'
        WHEN regexp_matches(lower(g), '\b(?:metal|djent|grindcore|deathcore|metalcore|doom|sludge)\b')
            THEN 'metal'
        WHEN regexp_matches(lower(g), '\b(?:rock|punk|grunge|emo|shoegaze|post-hardcore|hardcore|new wave|britpop|post-punk|math rock|rockabilly|permanent wave)\b')
            THEN 'rock'
        WHEN regexp_matches(lower(g), '\b(?:latin|reggaeton|salsa|bachata|cumbia|bossa|samba|sertanejo|corrido|mariachi|banda|mpb|tango|urbano|flamenco|forro|pagode|ranchera|norteno|dembow)\b')
            THEN 'latin'
        WHEN regexp_matches(lower(g), '\b(?:jazz|blues|swing|bebop|bop|big band)\b')
            THEN 'jazz & blues'
        WHEN regexp_matches(lower(g), '\b(?:classical|orchestra|orchestral|baroque|opera|soundtrack|score|compositional|romantic era|minimalism|choral)\b')
            THEN 'classical & score'
        WHEN regexp_matches(lower(g), '\b(?:country|folk|americana|bluegrass|singer-songwriter|cantautor|stomp and holler)\b')
            THEN 'country & folk'
        WHEN regexp_matches(lower(g), '\b(?:reggae|dancehall|ska|dub|afrobeat|afrobeats|afroswing|afropop|amapiano|highlife|soca)\b')
            THEN 'reggae & afro'
        WHEN regexp_matches(lower(g), '\b(?:pop|indie|boy band|girl group|idol|adult standards|easy listening|bedroom|singer|electropop|synthpop|hyperpop|europop|mellow|dance)\b')
            THEN 'pop'
        ELSE 'other'
    END;

CREATE OR REPLACE VIEW livetop_artist_genres AS
WITH g AS (
    SELECT artist_id, lower(genre) AS genre FROM artist_genres
    UNION
    SELECT artist_id, lower(unnest(genres)) AS genre FROM api_artists
)
SELECT
    t.snapshot_date,
    t.term,
    t.rank,
    t.item_id                              AS artist_id,
    coalesce(a.name, t.name)               AS artist_name,
    g.genre,
    livetop_genre_family(g.genre)          AS family
FROM api_top_items t
JOIN g ON g.artist_id = t.item_id
LEFT JOIN api_artists a ON a.artist_id = t.item_id
WHERE t.kind = 'artist' AND g.genre IS NOT NULL AND g.genre <> '';

INSERT OR REPLACE INTO table_registry VALUES
    ('livetop_artist_genres', 'private', 'derived',
     'One row per (snapshot, term, top artist, genre) with a keyword-based genre family (Web API)');
