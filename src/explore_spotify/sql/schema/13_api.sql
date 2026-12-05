-- Live Spotify Web API (`explore-spotify api ...`, see ingest/api.py).
-- Everything here reflects one person's account and listening, so every table is PRIVATE.
-- This loader never writes to the shared public tracks / artists / track_artists / track_genres tables;
-- it only adds API genres to the (private) shared artist_genres table with source = 'api'.

-- Top artists / tracks snapshots. item_id joins to api_artists.artist_id (kind = 'artist')
-- or api_tracks.track_id (kind = 'track').
CREATE TABLE IF NOT EXISTS api_top_items (
    snapshot_date DATE    NOT NULL,
    kind          VARCHAR NOT NULL CHECK (kind IN ('artist', 'track')),
    term          VARCHAR NOT NULL CHECK (term IN ('short_term', 'medium_term', 'long_term')),
    rank          INTEGER NOT NULL,          -- 1 = top
    item_id       VARCHAR NOT NULL,          -- Spotify artist or track id
    name          VARCHAR,
    PRIMARY KEY (snapshot_date, kind, term, rank)
);

-- Recently played (the API only exposes the last 50 plays; synced incrementally via the `after` cursor).
CREATE TABLE IF NOT EXISTS recent_plays (
    played_at    TIMESTAMPTZ PRIMARY KEY,
    track_id     VARCHAR,
    track_name   VARCHAR,
    artist_ids   VARCHAR[],
    artist_names VARCHAR[],
    album_name   VARCHAR,
    duration_ms  INTEGER,
    context_type VARCHAR,                    -- playlist | album | artist | NULL
    context_uri  VARCHAR
);

CREATE TABLE IF NOT EXISTS playlists (
    playlist_id   VARCHAR PRIMARY KEY,
    name          VARCHAR,
    owner_id      VARCHAR,
    owner_name    VARCHAR,
    public        BOOLEAN,
    collaborative BOOLEAN,
    description   VARCHAR,
    snapshot_id   VARCHAR,                   -- unchanged snapshot_id => tracks are not re-fetched
    tracks_total  INTEGER,
    synced_at     TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS playlist_tracks (
    playlist_id  VARCHAR NOT NULL,
    position     INTEGER NOT NULL,           -- 0-based position in the playlist
    track_id     VARCHAR,                    -- NULL for local files
    track_name   VARCHAR,
    artist_ids   VARCHAR[],
    artist_names VARCHAR[],
    album_name   VARCHAR,
    duration_ms  INTEGER,
    added_at     TIMESTAMPTZ,
    added_by     VARCHAR,                    -- user id
    is_local     BOOLEAN,
    PRIMARY KEY (playlist_id, position)
);

-- Track metadata cache, filled from every API response that carries a full track object.
CREATE TABLE IF NOT EXISTS api_tracks (
    track_id     VARCHAR PRIMARY KEY,
    name         VARCHAR,
    artist_ids   VARCHAR[],
    artist_names VARCHAR[],
    album_name   VARCHAR,
    album_id     VARCHAR,
    release_date VARCHAR,                    -- as given by Spotify: YYYY, YYYY-MM or YYYY-MM-DD
    duration_ms  INTEGER,
    explicit     BOOLEAN,
    popularity   INTEGER,
    image_url    VARCHAR
);

-- Artist metadata from `api enrich artists` (and from top-artist responses).
CREATE TABLE IF NOT EXISTS api_artists (
    artist_id  VARCHAR PRIMARY KEY,
    name       VARCHAR,
    genres     VARCHAR[],
    followers  BIGINT,
    popularity INTEGER,
    image_url  VARCHAR,
    fetched_at TIMESTAMPTZ
);

INSERT OR REPLACE INTO table_registry VALUES
    ('api_top_items',   'private', 'api', 'Your top artists/tracks per time range (Web API snapshots)'),
    ('recent_plays',    'private', 'api', 'Your recently played tracks (Web API)'),
    ('playlists',       'private', 'api', 'Your playlists (Web API)'),
    ('playlist_tracks', 'private', 'api', 'Tracks in your playlists (Web API)'),
    ('api_tracks',      'private', 'api', 'Track metadata cache for tracks seen via the Web API'),
    ('api_artists',     'private', 'api', 'Artist metadata (genres, followers, popularity) via the Web API');
