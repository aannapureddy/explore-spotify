-- Historical Spotify Charts (Kaggle "Spotify Charts" by dhruvildave): daily Top 200 + Viral 50,
-- 2017-01-01 .. 2021-12-31, ~70 regions. Loaded by `explore-spotify ingest charts`.
-- Idempotent: runs on every `explore-spotify init` / `build`.

CREATE TABLE IF NOT EXISTS chart_entries (
    chart_date DATE    NOT NULL,           -- the source data is daily
    country    VARCHAR NOT NULL,           -- countries.iso2 ('global' for the worldwide chart)
    chart      VARCHAR NOT NULL,           -- 'top200' | 'viral50'
    position   INTEGER NOT NULL,           -- 1 = top of the chart
    track_id   VARCHAR NOT NULL,           -- Spotify base62 track id (tracks.track_id)
    streams    BIGINT,                     -- NULL for viral50
    trend      VARCHAR,                    -- MOVE_UP | MOVE_DOWN | SAME_POSITION | NEW_ENTRY
    PRIMARY KEY (chart_date, country, chart, position)
);

CREATE TABLE IF NOT EXISTS charts_load_log (
    loaded_at         TIMESTAMP NOT NULL,
    source_file       VARCHAR,             -- file name only (never a local path)
    sample            BIGINT,              -- --sample N, NULL for a full load
    date_from         DATE,                -- --since filter
    date_to           DATE,                -- --until filter
    rows_read         BIGINT,              -- rows selected from the file (after sample/date filters)
    rows_loaded       BIGINT,              -- rows written to chart_entries
    rows_skipped      BIGINT,              -- unmatched region, missing url, duplicate key
    unmatched_regions VARCHAR[],
    min_date          DATE,
    max_date          DATE,
    seconds           DOUBLE
);

INSERT OR REPLACE INTO table_registry VALUES
    ('chart_entries',   'public', 'charts', 'Daily Spotify Top 200 / Viral 50 positions by country, 2017-2021'),
    ('charts_load_log', 'public', 'charts', 'One row per `ingest charts` run (counts, unmatched regions)');
