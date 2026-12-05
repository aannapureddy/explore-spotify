-- Page 40 (Live Top & Genres): top-item snapshots joined to their API metadata.
-- PRIVATE: derived from the live Web API tables (13_api.sql).
-- One row per (snapshot_date, kind, term, rank). Artist rows carry followers + genres; track rows carry
-- album, release date and the album artwork (image_url).

CREATE OR REPLACE VIEW livetop_items AS
SELECT
    t.snapshot_date,
    t.kind,
    t.term,
    t.rank,
    t.item_id,
    coalesce(a.name, tr.name, t.name)                       AS name,
    CASE WHEN t.kind = 'track' THEN array_to_string(tr.artist_names, ', ') END AS artist_names,
    tr.album_name,
    tr.release_date,
    TRY_CAST(left(tr.release_date, 4) AS INTEGER)           AS release_year,
    coalesce(a.image_url, tr.image_url)                     AS image_url,
    coalesce(a.popularity, tr.popularity)                   AS popularity,
    a.followers,
    a.genres
FROM api_top_items t
LEFT JOIN api_artists a ON t.kind = 'artist' AND a.artist_id = t.item_id
LEFT JOIN api_tracks tr ON t.kind = 'track' AND tr.track_id = t.item_id;

INSERT OR REPLACE INTO table_registry VALUES
    ('livetop_items', 'private', 'derived',
     'Your top artists/tracks per snapshot and term with artwork, popularity, followers, genres (Web API)');
