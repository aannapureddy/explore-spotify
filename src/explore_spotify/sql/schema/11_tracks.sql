-- Audio features from the public Hugging Face "Spotify Tracks Dataset"
-- (maharshipandya/spotify-tracks-dataset, ~114k rows / ~90k unique tracks / 114 genres).
-- Loaded by `explore-spotify ingest tracks`, which also upserts the shared public dims
-- `tracks`, `artists`, `track_artists` and `track_genres` (source = 'tracks').
-- One row per track: a track listed under several genres keeps all genres in `track_genres`
-- but only one features row here.

CREATE TABLE IF NOT EXISTS track_features (
    track_id         VARCHAR PRIMARY KEY,   -- Spotify base62 track id (joins tracks.track_id)
    danceability     DOUBLE,                -- 0..1
    energy           DOUBLE,                -- 0..1
    key              INTEGER,               -- pitch class 0=C .. 11=B, -1 = not detected
    loudness         DOUBLE,                -- dB, typically -60..0
    mode             INTEGER,               -- 1 = major, 0 = minor
    speechiness      DOUBLE,                -- 0..1
    acousticness     DOUBLE,                -- 0..1
    instrumentalness DOUBLE,                -- 0..1
    liveness         DOUBLE,                -- 0..1
    valence          DOUBLE,                -- 0..1 (musical positiveness)
    tempo            DOUBLE,                -- BPM
    time_signature   INTEGER,               -- beats per bar (3..7)
    duration_ms      INTEGER,
    popularity       INTEGER,               -- 0..100 at dataset snapshot time
    explicit         BOOLEAN,
    source           VARCHAR
);

INSERT OR REPLACE INTO table_registry VALUES
    ('track_features', 'public', 'tracks', 'Audio features per track (Hugging Face Spotify Tracks Dataset)');
