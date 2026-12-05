-- Personal Spotify listening history (privacy export). PRIVATE: never joined into the shared
-- tracks / artists tables; join via track_id / track_xref instead.
-- Loaded by `explore-spotify ingest history PATH` (src/explore_spotify/ingest/history.py).

CREATE TABLE IF NOT EXISTS plays (
    play_key                VARCHAR PRIMARY KEY,  -- md5(epoch_ms(ts) | uri | ms_played | platform); deterministic dedupe key
    ts                      TIMESTAMPTZ NOT NULL, -- when the stream ended (UTC instant)
    ms_played               BIGINT,
    content_type            VARCHAR NOT NULL CHECK (content_type IN ('track', 'episode', 'audiobook', 'video', 'unknown')),
    track_uri               VARCHAR,              -- spotify:track:<id>
    track_id                VARCHAR,              -- base62 id parsed from track_uri
    track_name              VARCHAR,
    artist_name             VARCHAR,              -- album artist as given by the export (single name)
    album_name              VARCHAR,
    episode_name            VARCHAR,
    show_name               VARCHAR,
    episode_uri             VARCHAR,
    audiobook_title         VARCHAR,
    audiobook_uri           VARCHAR,
    audiobook_chapter_title VARCHAR,
    audiobook_chapter_uri   VARCHAR,
    platform                VARCHAR,              -- raw platform string (e.g. 'ios', 'Android OS 9 API 28 (...)')
    conn_country            VARCHAR,              -- ISO alpha-2 as exported (upper case)
    reason_start            VARCHAR,
    reason_end              VARCHAR,
    shuffle                 BOOLEAN,
    skipped                 BOOLEAN,
    offline                 BOOLEAN,
    incognito               BOOLEAN,
    source_file             VARCHAR               -- file name inside the export (no directories)
);

CREATE SEQUENCE IF NOT EXISTS history_import_seq START 1;

CREATE TABLE IF NOT EXISTS history_imports (
    import_id     INTEGER PRIMARY KEY DEFAULT nextval('history_import_seq'),
    imported_at   TIMESTAMPTZ NOT NULL DEFAULT current_timestamp,
    path          VARCHAR NOT NULL,
    files         INTEGER NOT NULL,     -- number of history JSON files read
    rows_read     BIGINT NOT NULL,      -- rows in those files
    rows_inserted BIGINT NOT NULL       -- rows that were new to `plays`
);

INSERT OR REPLACE INTO table_registry VALUES
    ('plays',           'private', 'history', 'Every stream from your Spotify streaming history export'),
    ('history_imports', 'private', 'history', 'Audit log of streaming-history imports');
