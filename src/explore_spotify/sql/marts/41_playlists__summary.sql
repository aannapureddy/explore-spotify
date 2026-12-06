-- Page 41 (Playlist Analyzer): one row per synced playlist with size, duration, recency, duplicates and
-- the share of entries that resolve to audio features. PRIVATE: derived from the Web API tables.
-- n_tracks counts synced entries; tracks_total is what Spotify reported (they differ when a playlist
-- could not be read or contains unavailable tracks / podcast episodes, which the loader skips).

CREATE OR REPLACE VIEW playlists_summary AS
WITH t AS (
    SELECT playlist_id,
           count(*)                                       AS n_tracks,
           count(DISTINCT track_key)                      AS n_unique_tracks,
           count(DISTINCT song_key)                       AS n_unique_songs,
           count(DISTINCT artist_name)                    AS n_artists,
           sum(duration_ms)                               AS duration_ms,
           min(added_at)                                  AS first_added,
           max(added_at)                                  AS last_added,
           count(features_track_id)                       AS n_resolved,
           count(*) FILTER (WHERE is_local)               AS n_local,
           avg(CASE WHEN explicit THEN 1.0 WHEN NOT explicit THEN 0.0 END) AS explicit_share
    FROM playlists_entries
    GROUP BY playlist_id
)
SELECT p.playlist_id, p.name, p.owner_id, p.owner_name, p.public, p.collaborative, p.description,
       p.tracks_total,
       coalesce(t.n_tracks, 0)                                 AS n_tracks,
       coalesce(t.n_unique_tracks, 0)                          AS n_unique_tracks,
       coalesce(t.n_unique_songs, 0)                           AS n_unique_songs,
       coalesce(t.n_tracks - t.n_unique_tracks, 0)             AS n_exact_duplicates,
       coalesce(t.n_unique_tracks - t.n_unique_songs, 0)       AS n_song_duplicates,
       coalesce(t.n_artists, 0)                                AS n_artists,
       coalesce(t.duration_ms, 0)                              AS duration_ms,
       t.first_added, t.last_added,
       coalesce(t.n_resolved, 0)                               AS n_resolved,
       t.n_resolved / nullif(t.n_tracks, 0)                    AS pct_resolved,
       coalesce(t.n_local, 0)                                  AS n_local,
       t.explicit_share,
       p.synced_at
FROM playlists p
LEFT JOIN t USING (playlist_id);

INSERT OR REPLACE INTO table_registry VALUES
    ('playlists_summary', 'private', 'derived',
     'One row per playlist: size, duration, last added, duplicates, % resolved to audio features (Web API)');
