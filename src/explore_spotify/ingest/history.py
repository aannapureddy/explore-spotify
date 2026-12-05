"""`explore-spotify ingest history PATH` - load your Spotify streaming-history privacy export.

Accepts the ``.zip`` Spotify emails you, the extracted folder, or a single JSON file. Two formats:

* **Extended Streaming History** (``Streaming_History_Audio_*.json``, ``Streaming_History_Video_*.json``
  and the older ``endsong_*.json``): one object per stream with ``ts``, ``ms_played``,
  ``master_metadata_*``, ``spotify_track_uri``, episode / audiobook fields, ``reason_*``, ``shuffle`` ...
  Keys missing in older variants (e.g. ``audiobook_*``) load as NULL.
* **Account data** (``StreamingHistory_music_*.json``, ``StreamingHistory_podcast_*.json``,
  ``StreamingHistory*.json``): the short one-year format with ``endTime``, ``artistName``,
  ``trackName``, ``msPlayed``. Best-effort: no URIs, platform or flags.

Everything is parsed by DuckDB's ``read_json`` with an explicit column list, so identifying fields
the export contains (``ip_addr``, ``username``, ``user_agent_decrypted`` ...) are never read.
Rows are keyed by a deterministic ``play_key`` and inserted with an anti-join, so re-importing the
same or an overlapping export only adds new rows. Data goes to the private ``plays`` table only -
never to the shared ``tracks`` / ``artists`` tables.
"""

from __future__ import annotations

import re
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import typer
from rich.console import Console

from explore_spotify import db

CLI_NAME = "history"
app = typer.Typer(help="Import your Spotify (Extended) Streaming History export.", no_args_is_help=True)
console = Console()

EXTENDED_RE = re.compile(r"^(streaming_history_(audio|video)_.*|endsong_?\d*)\.json$", re.IGNORECASE)
ACCOUNT_RE = re.compile(r"^streaminghistory(_music|_podcast)?_?\d*\.json$", re.IGNORECASE)

# Only these keys are ever read from the extended export; everything else (ip_addr, username,
# user_agent_decrypted, ...) is ignored by read_json.
EXTENDED_COLUMNS = {
    "ts": "VARCHAR",
    "platform": "VARCHAR",
    "ms_played": "BIGINT",
    "conn_country": "VARCHAR",
    "master_metadata_track_name": "VARCHAR",
    "master_metadata_album_artist_name": "VARCHAR",
    "master_metadata_album_album_name": "VARCHAR",
    "spotify_track_uri": "VARCHAR",
    "episode_name": "VARCHAR",
    "episode_show_name": "VARCHAR",
    "spotify_episode_uri": "VARCHAR",
    "audiobook_title": "VARCHAR",
    "audiobook_uri": "VARCHAR",
    "audiobook_chapter_uri": "VARCHAR",
    "audiobook_chapter_title": "VARCHAR",
    "reason_start": "VARCHAR",
    "reason_end": "VARCHAR",
    "shuffle": "VARCHAR",  # booleans read as text then TRY_CAST: tolerates true/false/0/1/null
    "skipped": "VARCHAR",
    "offline": "VARCHAR",
    "incognito_mode": "VARCHAR",
}
ACCOUNT_COLUMNS = {
    "endTime": "VARCHAR",
    "artistName": "VARCHAR",
    "trackName": "VARCHAR",
    "podcastName": "VARCHAR",
    "episodeName": "VARCHAR",
    "msPlayed": "BIGINT",
}

PLAYS_COLUMNS = (
    "play_key, ts, ms_played, content_type, track_uri, track_id, track_name, artist_name, album_name, "
    "episode_name, show_name, episode_uri, audiobook_title, audiobook_uri, audiobook_chapter_title, "
    "audiobook_chapter_uri, platform, conn_country, reason_start, reason_end, shuffle, skipped, offline, "
    "incognito, source_file"
)

_STAGE = "_history_stage"


@dataclass
class ImportResult:
    import_id: int
    path: str
    files: list[str] = field(default_factory=list)
    rows_read: int = 0
    rows_inserted: int = 0
    first_ts: datetime | None = None
    last_ts: datetime | None = None
    total_plays: int = 0


def classify(name: str) -> str | None:
    """'extended', 'account' or None for a history file's base name."""
    base = Path(name).name
    if base.startswith("._"):  # macOS resource forks inside zips
        return None
    if EXTENDED_RE.match(base):
        return "extended"
    if ACCOUNT_RE.match(base):
        return "account"
    return None


@contextmanager
def _history_files(path: Path) -> Iterator[dict[str, list[Path]]]:
    """Yield ``{'extended': [...], 'account': [...]}`` JSON files found in a zip, folder or file."""
    found: dict[str, list[Path]] = {"extended": [], "account": []}
    if path.is_file() and zipfile.is_zipfile(path):
        with (
            tempfile.TemporaryDirectory(prefix="explore_spotify_history_") as tmp,
            zipfile.ZipFile(path) as zf,
        ):
            members = sorted(
                (m for m in zf.infolist() if not m.is_dir() and classify(m.filename)),
                key=lambda m: Path(m.filename).name,
            )
            for i, m in enumerate(members):
                # Extract under a per-member directory using only the base name (no zip-slip, keeps
                # the original file name for `source_file`).
                dest = Path(tmp) / str(i) / Path(m.filename).name
                dest.parent.mkdir()
                with zf.open(m) as src, open(dest, "wb") as out:
                    out.write(src.read())
                found[classify(m.filename)].append(dest)
            yield found
        return
    if path.is_dir():
        candidates = sorted((p for p in path.rglob("*.json") if p.is_file()), key=lambda p: p.name)
    elif path.is_file():
        candidates = [path]
    else:
        raise FileNotFoundError(f"No such file or directory: {path}")
    for p in candidates:
        kind = classify(p.name)
        if kind:
            found[kind].append(p)
    yield found


def _sql_list(paths: list[Path]) -> str:
    return "[" + ", ".join("'" + p.as_posix().replace("'", "''") + "'" for p in paths) + "]"


def _sql_struct(columns: dict[str, str]) -> str:
    return "{" + ", ".join(f"'{k}': '{v}'" for k, v in columns.items()) + "}"


def _extended_select(files: list[Path]) -> str:
    return f"""
        SELECT
            CASE WHEN regexp_matches(ts, '(Z|[+-]\\d\\d:?\\d\\d)$') THEN try_cast(ts AS TIMESTAMPTZ)
                 ELSE timezone('UTC', try_cast(ts AS TIMESTAMP)) END                   AS ts,
            ms_played,
            CASE WHEN parse_filename(filename) ILIKE 'streaming_history_video%' THEN 'video'
                 WHEN spotify_track_uri IS NOT NULL THEN 'track'
                 WHEN spotify_episode_uri IS NOT NULL THEN 'episode'
                 WHEN coalesce(audiobook_uri, audiobook_chapter_uri) IS NOT NULL THEN 'audiobook'
                 ELSE 'unknown' END                                                    AS content_type,
            spotify_track_uri                                                          AS track_uri,
            nullif(regexp_extract(spotify_track_uri, '^spotify:track:([0-9A-Za-z]+)$', 1), '') AS track_id,
            master_metadata_track_name                                                 AS track_name,
            master_metadata_album_artist_name                                          AS artist_name,
            master_metadata_album_album_name                                           AS album_name,
            episode_name,
            episode_show_name                                                          AS show_name,
            spotify_episode_uri                                                        AS episode_uri,
            audiobook_title,
            audiobook_uri,
            audiobook_chapter_title,
            audiobook_chapter_uri,
            platform,
            conn_country,
            reason_start,
            reason_end,
            try_cast(shuffle AS BOOLEAN)                                               AS shuffle,
            try_cast(skipped AS BOOLEAN)                                               AS skipped,
            try_cast(offline AS BOOLEAN)                                               AS offline,
            try_cast(incognito_mode AS BOOLEAN)                                        AS incognito,
            parse_filename(filename)                                                   AS source_file
        FROM read_json({_sql_list(files)}, format = 'array', filename = true,
                       columns = {_sql_struct(EXTENDED_COLUMNS)})
    """


def _account_select(files: list[Path]) -> str:
    # endTime is 'YYYY-MM-DD HH:MM' in UTC (the time the stream ended, same meaning as `ts`).
    return f"""
        SELECT
            timezone('UTC', try_cast(endTime AS TIMESTAMP))                              AS ts,
            msPlayed                                                                     AS ms_played,
            CASE WHEN podcastName IS NOT NULL OR episodeName IS NOT NULL
                      OR contains(lower(parse_filename(filename)), '_podcast') THEN 'episode'
                 ELSE 'track' END                                                        AS content_type,
            NULL::VARCHAR AS track_uri, NULL::VARCHAR AS track_id,
            trackName AS track_name, artistName AS artist_name, NULL::VARCHAR AS album_name,
            episodeName AS episode_name, podcastName AS show_name, NULL::VARCHAR AS episode_uri,
            NULL::VARCHAR AS audiobook_title, NULL::VARCHAR AS audiobook_uri,
            NULL::VARCHAR AS audiobook_chapter_title, NULL::VARCHAR AS audiobook_chapter_uri,
            NULL::VARCHAR AS platform, NULL::VARCHAR AS conn_country,
            NULL::VARCHAR AS reason_start, NULL::VARCHAR AS reason_end,
            NULL::BOOLEAN AS shuffle, NULL::BOOLEAN AS skipped, NULL::BOOLEAN AS offline,
            NULL::BOOLEAN AS incognito,
            parse_filename(filename) AS source_file
        FROM read_json({_sql_list(files)}, format = 'array', filename = true,
                       columns = {_sql_struct(ACCOUNT_COLUMNS)})
    """


# Deterministic dedupe key: stream end time (ms) | content URI | ms_played | platform. Rows without
# any URI (account-data format, null-track rows) fall back to artist/show + track/episode names.
PLAY_KEY_SQL = """
    md5(concat_ws('|',
        epoch_ms(ts)::VARCHAR,
        coalesce(track_uri, episode_uri, audiobook_chapter_uri, audiobook_uri,
                 'name:' || coalesce(artist_name, show_name, '') || '/'
                         || coalesce(track_name, episode_name, '')),
        coalesce(ms_played::VARCHAR, ''),
        coalesce(platform, '')))
"""


def load(con: duckdb.DuckDBPyConnection, path: str | Path) -> ImportResult:
    """Import a streaming-history export (zip, folder or JSON file) into ``plays``. Idempotent."""
    path = Path(path).expanduser()
    with _history_files(path) as found:
        all_files = found["extended"] + found["account"]
        if not all_files:
            raise FileNotFoundError(
                f"No streaming history files (Streaming_History_Audio_*.json, StreamingHistory*.json, ...) "
                f"found in {path}"
            )
        selects = []
        if found["extended"]:
            selects.append(_extended_select(found["extended"]))
        if found["account"]:
            selects.append(_account_select(found["account"]))
        union = "\nUNION ALL\n".join(selects)
        con.execute(f"CREATE OR REPLACE TEMP TABLE {_STAGE} AS SELECT * FROM ({union})")

    try:
        rows_read = con.execute(f"SELECT count(*) FROM {_STAGE}").fetchone()[0]
        first_ts, last_ts = con.execute(f"SELECT min(ts), max(ts) FROM {_STAGE}").fetchone()
        con.execute("BEGIN TRANSACTION")
        try:
            before = db.row_count(con, "plays")
            con.execute(
                f"""
                INSERT INTO plays ({PLAYS_COLUMNS})
                SELECT {PLAYS_COLUMNS}
                FROM (SELECT {PLAY_KEY_SQL} AS play_key, * FROM {_STAGE} WHERE ts IS NOT NULL) s
                WHERE NOT EXISTS (SELECT 1 FROM plays p WHERE p.play_key = s.play_key)
                QUALIFY row_number() OVER (PARTITION BY play_key ORDER BY source_file, ts) = 1
                """
            )
            total = db.row_count(con, "plays")
            inserted = total - before
            import_id = con.execute(
                """
                INSERT INTO history_imports (path, files, rows_read, rows_inserted)
                VALUES (?, ?, ?, ?) RETURNING import_id
                """,
                [str(path.resolve()), len(all_files), rows_read, inserted],
            ).fetchone()[0]
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    finally:
        con.execute(f"DROP TABLE IF EXISTS {_STAGE}")

    return ImportResult(
        import_id=import_id,
        path=str(path.resolve()),
        files=sorted(p.name for p in all_files),
        rows_read=rows_read,
        rows_inserted=inserted,
        first_ts=first_ts,
        last_ts=last_ts,
        total_plays=total,
    )


@app.callback(invoke_without_command=True)
def history_cmd(
    path: Path = typer.Argument(
        ..., exists=True, help="The my_spotify_data.zip export, its extracted folder, or one JSON file."
    ),
) -> None:
    """Import Streaming_History_Audio_*.json / _Video_ (or StreamingHistory_music_*.json) into `plays`."""
    con = db.connect()
    try:
        db.apply_schema(con)
        try:
            result = load(con, path)
        except FileNotFoundError as exc:
            console.print(f"[red]{exc}[/]")
            raise typer.Exit(1) from exc
        db.build_marts(con)
    finally:
        con.close()

    def fmt(ts: datetime | None) -> str:
        return ts.astimezone(UTC).strftime("%Y-%m-%d") if ts else "-"

    console.print(f"[green]Imported[/] {path}")
    console.print(f"  files:     {len(result.files)}")
    console.print(f"  rows read: {result.rows_read:,}")
    console.print(f"  new rows:  {result.rows_inserted:,} (plays now {result.total_plays:,})")
    console.print(f"  range:     {fmt(result.first_ts)} -> {fmt(result.last_ts)}")
