-- Core, source-agnostic tables shared by every loader.
-- Idempotent: runs on every `explore-spotify init` / `build`.

CREATE TABLE IF NOT EXISTS table_registry (
    table_name  VARCHAR PRIMARY KEY,
    visibility  VARCHAR NOT NULL CHECK (visibility IN ('public', 'private')),
    source      VARCHAR NOT NULL,          -- core | charts | tracks | history | api | derived
    description VARCHAR
);

-- Text normalisation used for cross-source matching (lowercase, accents stripped,
-- punctuation removed, whitespace collapsed). Non-Latin letters (CJK, Cyrillic, Thai, ...) are kept so
-- e.g. '아이유' and 'Король и Шут' get distinct keys instead of all collapsing to ''.
CREATE OR REPLACE MACRO norm_text(s) AS
    trim(regexp_replace(regexp_replace(lower(strip_accents(coalesce(s, ''))), '[^\p{L}\p{M}\p{N} ]', ' ', 'g'), '\s+', ' ', 'g'));

-- Synthetic artist key for sources that only carry names (charts, history, features dataset).
-- Spotify artist ids (22 chars base62) are used as-is when known.
CREATE OR REPLACE MACRO artist_key(name) AS 'name:' || norm_text(name);

CREATE TABLE IF NOT EXISTS countries (
    iso2      VARCHAR PRIMARY KEY,         -- lowercase ISO-3166 alpha-2; 'global' for the worldwide chart
    iso3      VARCHAR,                     -- ISO-3166 alpha-3 (Plotly choropleths); NULL for 'global'
    name      VARCHAR NOT NULL,
    region    VARCHAR NOT NULL,            -- Europe | North America | Latin America | Asia | Oceania | Africa | Middle East | Global
    subregion VARCHAR,
    lat       DOUBLE,
    lon       DOUBLE,
    aliases   VARCHAR[]                    -- alternative names seen in source data
);

CREATE TABLE IF NOT EXISTS artists (
    artist_id   VARCHAR PRIMARY KEY,       -- Spotify id, or artist_key(name)
    name        VARCHAR NOT NULL,
    followers   BIGINT,
    popularity  INTEGER,
    image_url   VARCHAR,
    source      VARCHAR
);

CREATE TABLE IF NOT EXISTS tracks (
    track_id            VARCHAR PRIMARY KEY,   -- Spotify base62 track id
    name                VARCHAR,
    primary_artist_name VARCHAR,
    album_name          VARCHAR,
    duration_ms         INTEGER,
    explicit            BOOLEAN,
    popularity          INTEGER,
    source              VARCHAR
);

CREATE TABLE IF NOT EXISTS track_artists (
    track_id  VARCHAR NOT NULL,
    artist_id VARCHAR NOT NULL,
    position  INTEGER NOT NULL DEFAULT 0,   -- 0 = primary artist
    PRIMARY KEY (track_id, artist_id)
);

CREATE TABLE IF NOT EXISTS artist_genres (
    artist_id VARCHAR NOT NULL,
    genre     VARCHAR NOT NULL,
    source    VARCHAR,
    PRIMARY KEY (artist_id, genre)
);

CREATE TABLE IF NOT EXISTS track_genres (
    track_id VARCHAR NOT NULL,
    genre    VARCHAR NOT NULL,
    source   VARCHAR,
    PRIMARY KEY (track_id, genre)
);

INSERT OR REPLACE INTO table_registry VALUES
    ('table_registry', 'public', 'core', 'Privacy level of every table'),
    ('countries',      'public', 'core', 'Country dimension (ISO codes, region, centroid)'),
    ('artists',        'public', 'core', 'Artists from every source'),
    ('tracks',         'public', 'core', 'Tracks from every source'),
    ('track_artists',  'public', 'core', 'Track to artist bridge'),
    ('artist_genres',  'private', 'api', 'Artist genres from API enrichment (artist set reflects personal listening)'),
    ('track_genres',   'public', 'core', 'Track genres (from the features dataset)');
