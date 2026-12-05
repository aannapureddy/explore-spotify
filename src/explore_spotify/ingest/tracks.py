"""Load track audio features + genres from the public Hugging Face Spotify Tracks Dataset.

Spotify removed ``audio-features`` for new API apps, so features come from
`maharshipandya/spotify-tracks-dataset <https://huggingface.co/datasets/maharshipandya/spotify-tracks-dataset>`_
(~114k rows, ~90k unique tracks, 114 genres). The source has one row per (track, genre), so a track
filed under several genres appears several times; we keep every genre in ``track_genres`` and one
row per track everywhere else (the most popular copy wins).

Tables written (all public, ``source = 'tracks'``): ``track_features``, ``tracks``, ``artists``
(id = ``artist_key(name)``), ``track_artists`` (artists split on ``;``, position 0 = primary) and
``track_genres``.

The file is downloaded once into ``data/raw/`` and re-used, so re-runs work offline. CSV and Parquet
are both accepted (chosen by file extension). All the work happens in bulk SQL inside one transaction.
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from urllib.parse import urlparse

import duckdb
import requests
import typer
from rich.console import Console

from explore_spotify import db
from explore_spotify.config import get_settings

CLI_NAME = "tracks"
SOURCE = "tracks"
DEFAULT_URL = "https://huggingface.co/datasets/maharshipandya/spotify-tracks-dataset/resolve/main/dataset.csv"
DEFAULT_CACHE_NAME = "spotify_tracks_dataset.csv"

app = typer.Typer(help="Track audio features + genres from the public Hugging Face dataset.")
console = Console()


def _https_url(url: str) -> str:
    """Translate ``hf://datasets/<owner>/<name>/<file>`` to its plain HTTPS download URL."""
    if url.startswith("hf://datasets/"):
        owner, name, *rest = url.removeprefix("hf://datasets/").split("/")
        if "@" in name:
            name, revision = name.split("@", 1)
        else:
            revision = "main"
        return f"https://huggingface.co/datasets/{owner}/{name}/resolve/{revision}/{'/'.join(rest)}"
    return url


def cache_path(url: str, raw_dir: Path) -> Path:
    """Where a download of ``url`` is cached. The default URL gets a stable, readable name."""
    if url == DEFAULT_URL:
        return raw_dir / DEFAULT_CACHE_NAME
    basename = Path(urlparse(_https_url(url)).path).name or "dataset.csv"
    digest = hashlib.sha1(url.encode()).hexdigest()[:8]
    return raw_dir / f"spotify_tracks_{digest}_{basename}"


def fetch(url: str = DEFAULT_URL, raw_dir: Path | None = None, *, refresh: bool = False) -> Path:
    """Download ``url`` into ``raw_dir`` (default ``data/raw``) unless it is already cached."""
    raw_dir = raw_dir if raw_dir is not None else get_settings().raw_dir
    dest = cache_path(url, raw_dir)
    if dest.exists() and not refresh:
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    with requests.get(_https_url(url), stream=True, timeout=60) as resp:
        resp.raise_for_status()
        with tmp.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=1 << 20):
                fh.write(chunk)
    tmp.replace(dest)
    return dest


def _reader_sql(path: Path) -> str:
    literal = "'" + str(path).replace("'", "''") + "'"
    if path.suffix.lower() == ".parquet":
        return f"read_parquet({literal})"
    # all_varchar keeps parsing identical between the tiny fixtures and the real file; we cast below.
    return f"read_csv({literal}, header = true, all_varchar = true)"


def load(con: duckdb.DuckDBPyConnection, path: str | Path) -> dict[str, int]:
    """Load a local copy of the dataset (CSV or Parquet). Idempotent. Returns row counts."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)
    db.apply_schema(con)  # make sure track_features exists on databases created before this loader

    con.execute("BEGIN TRANSACTION")
    try:
        # 1. Typed staging: one row per (track, genre) as in the source.
        con.execute(
            f"""
            CREATE OR REPLACE TEMP TABLE _trk_raw AS
            SELECT
                trim(CAST(track_id AS VARCHAR))                         AS track_id,
                nullif(trim(CAST(artists AS VARCHAR)), '')              AS artists,
                nullif(trim(CAST(album_name AS VARCHAR)), '')           AS album_name,
                nullif(trim(CAST(track_name AS VARCHAR)), '')           AS track_name,
                TRY_CAST(popularity AS INTEGER)                         AS popularity,
                TRY_CAST(duration_ms AS INTEGER)                        AS duration_ms,
                TRY_CAST(explicit AS BOOLEAN)                           AS explicit,
                TRY_CAST(danceability AS DOUBLE)                        AS danceability,
                TRY_CAST(energy AS DOUBLE)                              AS energy,
                TRY_CAST("key" AS INTEGER)                              AS "key",
                TRY_CAST(loudness AS DOUBLE)                            AS loudness,
                TRY_CAST("mode" AS INTEGER)                             AS "mode",
                TRY_CAST(speechiness AS DOUBLE)                         AS speechiness,
                TRY_CAST(acousticness AS DOUBLE)                        AS acousticness,
                TRY_CAST(instrumentalness AS DOUBLE)                    AS instrumentalness,
                TRY_CAST(liveness AS DOUBLE)                            AS liveness,
                TRY_CAST(valence AS DOUBLE)                             AS valence,
                TRY_CAST(tempo AS DOUBLE)                               AS tempo,
                TRY_CAST(time_signature AS INTEGER)                     AS time_signature,
                nullif(lower(trim(CAST(track_genre AS VARCHAR))), '')   AS genre
            FROM {_reader_sql(path)}
            WHERE nullif(trim(CAST(track_id AS VARCHAR)), '') IS NOT NULL
            """
        )

        # 2. One row per track. Duplicates differ only in genre and (sometimes) popularity/album.
        con.execute(
            """
            CREATE OR REPLACE TEMP TABLE _trk_one AS
            SELECT * EXCLUDE (genre) FROM _trk_raw
            QUALIFY row_number() OVER (
                PARTITION BY track_id
                ORDER BY popularity DESC NULLS LAST, (track_name IS NULL), album_name, genre
            ) = 1
            """
        )

        # 3. Artist credits: split on ';', drop blanks/duplicates, renumber positions densely.
        con.execute(
            """
            CREATE OR REPLACE TEMP TABLE _trk_artists AS
            WITH split AS (
                SELECT track_id, trim(unnest(parts)) AS name, unnest(range(len(parts))) AS pos
                FROM (SELECT track_id, string_split(artists, ';') AS parts FROM _trk_one
                      WHERE artists IS NOT NULL)
            ), keyed AS (
                SELECT track_id, artist_key(name) AS artist_id, name, pos
                FROM split WHERE norm_text(name) <> ''
            ), firsts AS (
                SELECT track_id, artist_id, min(pos) AS pos, arg_min(name, pos) AS name
                FROM keyed GROUP BY ALL
            )
            SELECT track_id, artist_id, name,
                   (row_number() OVER (PARTITION BY track_id ORDER BY pos) - 1)::INTEGER AS position
            FROM firsts
            """
        )

        con.execute(
            """
            INSERT OR REPLACE INTO track_features
                (track_id, danceability, energy, "key", loudness, "mode", speechiness, acousticness,
                 instrumentalness, liveness, valence, tempo, time_signature, duration_ms, popularity,
                 explicit, source)
            SELECT track_id, danceability, energy, "key", loudness, "mode", speechiness, acousticness,
                   instrumentalness, liveness, valence, tempo, time_signature, duration_ms, popularity,
                   explicit, ?
            FROM _trk_one
            """,
            [SOURCE],
        )

        # Richer source: overwrite descriptive columns, but never blank out a known value.
        con.execute(
            """
            INSERT INTO tracks (track_id, name, primary_artist_name, album_name, duration_ms, explicit,
                                popularity, source)
            SELECT o.track_id, o.track_name, a.name, o.album_name, o.duration_ms, o.explicit,
                   o.popularity, ?
            FROM _trk_one o LEFT JOIN _trk_artists a ON a.track_id = o.track_id AND a.position = 0
            ON CONFLICT (track_id) DO UPDATE SET
                name                = coalesce(excluded.name, tracks.name),
                primary_artist_name = coalesce(excluded.primary_artist_name, tracks.primary_artist_name),
                album_name          = coalesce(excluded.album_name, tracks.album_name),
                duration_ms         = coalesce(excluded.duration_ms, tracks.duration_ms),
                explicit            = coalesce(excluded.explicit, tracks.explicit),
                popularity          = coalesce(excluded.popularity, tracks.popularity),
                source              = excluded.source
            """,
            [SOURCE],
        )

        # Several spellings can share a key ("Beyonce"/"Beyoncé"): keep the most frequent one.
        con.execute(
            """
            INSERT INTO artists (artist_id, name, source)
            SELECT artist_id, first(name ORDER BY n DESC, name), ?
            FROM (SELECT artist_id, name, count(*) AS n FROM _trk_artists GROUP BY ALL)
            GROUP BY artist_id
            ON CONFLICT (artist_id) DO UPDATE SET
                name   = excluded.name,
                source = coalesce(artists.source, excluded.source)
            """,
            [SOURCE],
        )

        con.execute(
            """
            INSERT OR REPLACE INTO track_artists (track_id, artist_id, position)
            SELECT track_id, artist_id, position FROM _trk_artists
            """
        )

        con.execute(
            """
            INSERT OR REPLACE INTO track_genres (track_id, genre, source)
            SELECT DISTINCT track_id, genre, ? FROM _trk_raw WHERE genre IS NOT NULL
            """,
            [SOURCE],
        )

        stats = {
            "rows_read": con.execute("SELECT count(*) FROM _trk_raw").fetchone()[0],
            "tracks": con.execute("SELECT count(*) FROM _trk_one").fetchone()[0],
            "artists": con.execute("SELECT count(DISTINCT artist_id) FROM _trk_artists").fetchone()[0],
            "track_artists": con.execute("SELECT count(*) FROM _trk_artists").fetchone()[0],
            "track_genres": con.execute(
                "SELECT count(DISTINCT (track_id, genre)) FROM _trk_raw WHERE genre IS NOT NULL"
            ).fetchone()[0],
            "genres": con.execute("SELECT count(DISTINCT genre) FROM _trk_raw").fetchone()[0],
        }
        for t in ("_trk_raw", "_trk_one", "_trk_artists"):
            con.execute(f"DROP TABLE IF EXISTS {t}")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return {k: int(v) for k, v in stats.items()}


@app.callback(invoke_without_command=True)
def main(
    url: str = typer.Option(
        None, "--url", help=f"Dataset URL (CSV or Parquet; https:// or hf://). Default: {DEFAULT_URL}"
    ),
    path: Path = typer.Option(
        None, "--path", exists=True, dir_okay=False, help="Load a local CSV/Parquet file instead."
    ),
    refresh: bool = typer.Option(False, "--refresh", help="Re-download even if a cached copy exists."),
) -> None:
    """Load audio features, tracks, artists and genres (downloads once into data/raw/)."""
    if url and path:
        raise typer.BadParameter("Use either --url or --path, not both.")
    started = time.perf_counter()
    if path is None:
        url = url or DEFAULT_URL
        cached = cache_path(url, get_settings().raw_dir)
        if refresh or not cached.exists():
            console.print(f"Downloading {url} ...")
        path = fetch(url, refresh=refresh)
    console.print(f"Loading {path}")
    con = db.connect()
    try:
        stats = load(con, path)
    finally:
        con.close()
    elapsed = time.perf_counter() - started
    console.print(
        f"[green]Loaded[/] {stats['tracks']:,} tracks ({stats['rows_read']:,} rows), "
        f"{stats['artists']:,} artists, {stats['track_genres']:,} track-genre pairs across "
        f"{stats['genres']:,} genres in {elapsed:.1f}s"
    )
