-- My Habits (page 31): per-play behaviour flags, keyed by play_key so they join 1:1 onto
-- `mylistening_plays` (page 30's normalised plays, which carries times / creator / item keys).
-- PRIVATE: derived from personal streaming history. Materialised (cheap: one pass over `plays`).
-- (`skipped`, `platform`, `ms_played` already live in mylistening_plays and are not repeated here.)
--
-- * is_skip: a play is a SKIP when Spotify flagged it `skipped`, OR it ended with the forward button
--   (reason_end = 'fwdbtn'), OR less than 30 s were played (i.e. it is not a stream).
-- * reason_start / reason_end: lower-cased, NULL / '' -> 'unknown'.
-- * platform_family: the raw platform string (e.g. 'iOS 14.4 (iPhone12,1)', 'Android OS 9 API 28 (...)',
--   'web_player windows 10;chrome ...', 'Partner sonos_ws Sonos;Play:1') normalised to
--   ios | android | desktop | web | cast & speakers | other | unknown (no platform, e.g. account data).
--   Order matters: web players mention their host OS, and partner devices mention android.

CREATE OR REPLACE TABLE myhabits_plays AS
WITH p AS (
    SELECT play_key, ms_played, reason_start, reason_end, shuffle, skipped,
           lower(trim(coalesce(platform, ''))) AS plat
    FROM plays
    WHERE ts IS NOT NULL
)
SELECT
    play_key,
    coalesce(nullif(lower(trim(reason_start)), ''), 'unknown')          AS reason_start,
    coalesce(nullif(lower(trim(reason_end)), ''), 'unknown')            AS reason_end,
    shuffle,
    coalesce(skipped, false)
        OR coalesce(lower(reason_end), '') = 'fwdbtn'
        OR coalesce(ms_played, 0) < 30000                               AS is_skip,
    CASE
        WHEN plat = '' OR plat IN ('unknown', 'not_applicable') THEN 'unknown'
        WHEN regexp_matches(plat, 'web.?player|^web|websocket|browser') THEN 'web'
        WHEN regexp_matches(plat, 'cast|sonos|speaker|amazon|echo|alexa|google.?home|nest|bose|yamaha|denon|marantz|harman|bang|bluesound|connect')
            THEN 'cast & speakers'
        WHEN regexp_matches(plat, 'partner|\btv\b|_tv|tvos|playstation|ps[345]|xbox|\bcar\b|carplay|android.?auto|wear|watch|tizen|webos|roku')
            THEN 'other'
        WHEN regexp_matches(plat, '^ios|iphone|ipad|ipod|\bios\b') THEN 'ios'
        WHEN regexp_matches(plat, 'android') THEN 'android'
        WHEN regexp_matches(plat, 'windows|os x|osx|macos|mac os|darwin|linux|desktop') THEN 'desktop'
        ELSE 'other'
    END                                                                 AS platform_family
FROM p;

INSERT OR REPLACE INTO table_registry VALUES
    ('myhabits_plays', 'private', 'history',
     'My Habits: per-play skip flag, normalised reasons, shuffle and platform family (joins mylistening_plays on play_key)');
