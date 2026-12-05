-- My Listening (page 30): one normalised row per play from the private `plays` table.
-- PRIVATE: derived from personal streaming history. Materialised (rebuilt on every `build` and after
-- `ingest history`) because the name normalisation is ~6x slower as a view (100k plays: 0.2 s build).
--
-- * started_at / ended_at are UTC instants (TIMESTAMPTZ). `plays.ts` is when the stream ENDED, so the
--   start is ts - ms_played. Pages convert with timezone(<tz>, started_at) BEFORE bucketing by day/hour.
-- * is_stream follows Spotify's convention: a play counts as a stream when >= 30 s were played.
--   Minutes are always summed over every play.
-- * creator / title / item_key unify music (artist / track), podcasts (show / episode) and audiobooks
--   so the same queries work with or without podcasts. item_key is name-based ('name:<creator>/<title>',
--   normalised) so account-data rows (no URIs) and extended rows of the same song count as one track,
--   as do re-releases of a song by the same artist; it falls back to the URI when names are missing.

CREATE OR REPLACE TABLE mylistening_plays AS
SELECT
    play_key,
    ts - to_milliseconds(coalesce(ms_played, 0))                       AS started_at,
    ts                                                                  AS ended_at,
    coalesce(ms_played, 0)                                              AS ms_played,
    content_type,
    content_type IN ('episode', 'video')                                AS is_podcast,
    coalesce(ms_played, 0) >= 30000                                     AS is_stream,
    coalesce(artist_name, show_name, audiobook_title)                   AS creator,
    artist_key(coalesce(artist_name, show_name, audiobook_title))       AS creator_key,
    coalesce(track_name, episode_name, audiobook_chapter_title)         AS title,
    CASE WHEN coalesce(artist_name, show_name, audiobook_title) IS NOT NULL
              AND coalesce(track_name, episode_name, audiobook_chapter_title) IS NOT NULL
         THEN 'name:' || norm_text(coalesce(artist_name, show_name, audiobook_title))
                      || '/' || norm_text(coalesce(track_name, episode_name, audiobook_chapter_title))
         ELSE coalesce(track_uri, episode_uri, audiobook_chapter_uri, audiobook_uri) END
                                                                        AS item_key,
    album_name,
    upper(conn_country)                                                 AS conn_country,
    platform,
    skipped
FROM plays
WHERE ts IS NOT NULL;

INSERT OR REPLACE INTO table_registry VALUES
    ('mylistening_plays', 'private', 'history',
     'My Listening: normalised plays (UTC start/end, stream flag, unified creator/title keys)');
