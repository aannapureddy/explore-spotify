"""Historical Spotify Charts: daily Top 200 + Viral 50 for ~70 regions, 2017-01-01 .. 2021-12-31.

Source: the Kaggle dataset *Spotify Charts* by Dhruvil Dave (``dhruvildave/spotify-charts``), a single
``charts.csv`` (~3.5 GB, ~26.2M rows; ~1 GB zipped) with the columns
``title, rank, date, artist, url, region, chart, trend, streams``.

Usage::

    explore-spotify ingest charts                     # download (no credentials needed) + load everything
    explore-spotify ingest charts --sample 200000     # first 200k rows only (quick dev load)
    explore-spotify ingest charts --since 2021-01-01  # a date range
    explore-spotify ingest charts path/to/charts.csv  # or .zip / .csv.gz you already have
    explore-spotify ingest charts --kaggle            # download via the Kaggle API (`kaggle` extra + creds)
    explore-spotify ingest charts --url URL           # any other public mirror (.zip/.csv/.csv.gz)

Everything happens in DuckDB SQL (``read_csv`` -> staging -> upserts) inside one transaction, so a full
load takes well under a minute and re-loading the same file leaves identical row counts.

Writes ``chart_entries`` and ``charts_load_log`` and upserts the public shared dimensions ``tracks``,
``artists`` (``artist_key(name)`` ids) and ``track_artists`` without overwriting values that richer
sources already set.
"""

from __future__ import annotations

import os
import shutil
import time
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlparse

import duckdb
import typer
from rich.console import Console
from rich.table import Table

from explore_spotify import db
from explore_spotify.config import get_settings

CLI_NAME = "charts"
KAGGLE_DATASET = "dhruvildave/spotify-charts"
# Kaggle's public download endpoint serves public datasets without credentials (it redirects to a
# signed storage URL). It is the default source; `--kaggle` (authenticated API) and `--url` are fallbacks.
DEFAULT_URL = f"https://www.kaggle.com/api/v1/datasets/download/{KAGGLE_DATASET}"
DEFAULT_FILE = "spotify-charts.zip"
REQUIRED_COLUMNS = ("title", "rank", "date", "artist", "url", "region", "chart", "trend", "streams")
CSV_TYPES = {
    "title": "VARCHAR",
    "rank": "INTEGER",
    "date": "DATE",
    "artist": "VARCHAR",
    "url": "VARCHAR",
    "region": "VARCHAR",
    "chart": "VARCHAR",
    "trend": "VARCHAR",
    "streams": "DOUBLE",
}
# Artist names that themselves contain ", " (the source's credit separator). Seen in the real data:
# Tyler, The Creator / Earth, Wind & Fire / Francisco, el Hombre; the rest are well-known extras.
COMMA_ARTISTS = (
    "Tyler, The Creator",
    "Earth, Wind & Fire",
    "Francisco, el Hombre",
    "Crosby, Stills, Nash & Young",
    "Crosby, Stills & Nash",
    "Emerson, Lake & Palmer",
    "Blood, Sweat & Tears",
    "Peter, Paul and Mary",
)
_SEP = chr(31)  # placeholder for the protected ", " inside COMMA_ARTISTS

app = typer.Typer(help="Historical Spotify Charts (daily Top 200 + Viral 50, 2017-2021).")
console = Console()


@dataclass
class LoadResult:
    source_file: str
    rows_read: int = 0
    rows_loaded: int = 0
    rows_skipped: int = 0
    unmatched_regions: dict[str, int] = field(default_factory=dict)
    missing_track_id: int = 0
    duplicate_keys: int = 0
    min_date: date | None = None
    max_date: date | None = None
    tracks: int = 0
    artists: int = 0
    seconds: float = 0.0


def _lit(s: str) -> str:
    """SQL string literal."""
    return "'" + s.replace("'", "''") + "'"


def _split_artists_sql(col: str) -> str:
    """SQL expression splitting a credit string 'A, B, C' into a list, keeping COMMA_ARTISTS intact.

    The elements still contain the ``_SEP`` placeholder; pass each through :func:`_unprotect_sql`.
    (No lambdas: their syntax differs between DuckDB 1.x and 2.x.)
    """
    protected = col
    for name in COMMA_ARTISTS:
        protected = f"replace({protected}, {_lit(name)}, {_lit(name.replace(', ', _SEP))})"
    return f"string_split({protected}, ', ')"


def _unprotect_sql(expr: str) -> str:
    return f"trim(replace({expr}, {_lit(_SEP)}, ', '))"


def _extract_zip(path: Path, dest_dir: Path) -> Path:
    """Extract the CSV member of a zip (once; reused while the size matches) and return its path."""
    with zipfile.ZipFile(path) as zf:
        members = [m for m in zf.infolist() if m.filename.lower().endswith((".csv", ".csv.gz"))]
        if not members:
            raise ValueError(f"{path.name} contains no .csv file")
        member = next((m for m in members if Path(m.filename).name == "charts.csv"), members[0])
        dest_dir.mkdir(parents=True, exist_ok=True)
        out = dest_dir / Path(member.filename).name
        if out.exists() and out.stat().st_size == member.file_size:
            return out
        console.print(f"Extracting {member.filename} ({member.file_size / 1e9:.2f} GB) to {out} ...")
        tmp = out.with_name(out.name + ".part")
        with zf.open(member) as src, open(tmp, "wb") as dst:
            shutil.copyfileobj(src, dst, length=16 * 1024 * 1024)
        tmp.replace(out)
        return out


def _resolve_csv(path: Path, extract_dir: Path | None) -> Path:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(path)
    if path.suffix.lower() == ".zip":
        return _extract_zip(path, extract_dir or (get_settings().raw_dir / "charts"))
    return path


def _check_columns(con: duckdb.DuckDBPyConnection, csv_sql: str) -> None:
    cols = {r[0].lower() for r in con.execute(f"DESCRIBE SELECT * FROM {csv_sql}").fetchall()}
    missing = [c for c in REQUIRED_COLUMNS if c not in cols]
    if missing:
        raise ValueError(f"Not a Spotify Charts file: missing column(s) {', '.join(missing)}")


def load(
    con: duckdb.DuckDBPyConnection,
    path: str | Path,
    *,
    sample: int | None = None,
    since: date | None = None,
    until: date | None = None,
    extract_dir: Path | None = None,
) -> LoadResult:
    """Load a ``charts.csv`` (or ``.csv.gz`` / ``.zip``) into ``chart_entries`` and the shared dims.

    ``sample`` keeps the first N rows of the file (after the ``since``/``until`` date filter).
    Re-loading the same data is idempotent: chart rows are upserted on
    ``(chart_date, country, chart, position)``.
    """
    started = time.perf_counter()
    src_path = Path(path)
    csv_path = _resolve_csv(src_path, extract_dir)
    types = "{" + ", ".join(f"{_lit(k)}: {_lit(v)}" for k, v in CSV_TYPES.items()) + "}"
    csv_sql = f"read_csv({_lit(str(csv_path))}, header = true, types = {types})"
    _check_columns(con, f"read_csv({_lit(str(csv_path))}, header = true)")

    where = []
    params: list = []
    if since:
        where.append("date >= ?")
        params.append(since)
    if until:
        where.append("date <= ?")
        params.append(until)
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    limit_sql = f"LIMIT {int(sample)}" if sample else ""

    result = LoadResult(source_file=src_path.name)
    con.execute("BEGIN TRANSACTION")
    try:
        # Region name -> iso2 via countries.name / countries.aliases / iso2 (case-insensitive).
        con.execute(
            """
            CREATE OR REPLACE TEMP TABLE _charts_region_map AS
            SELECT key, min(iso2) AS iso2 FROM (
                SELECT lower(trim(name)) AS key, iso2 FROM countries
                UNION ALL SELECT lower(trim(unnest(aliases))), iso2 FROM countries
                UNION ALL SELECT lower(iso2), iso2 FROM countries
            ) GROUP BY key
            """
        )
        con.execute(
            f"""
            CREATE OR REPLACE TEMP TABLE _charts_raw AS
            SELECT
                date                                               AS chart_date,
                trim(region)                                       AS region,
                lower(trim(chart))                                 AS chart,
                rank                                               AS position,
                nullif(regexp_extract(trim(url), '([^/?#]+)/?(?:[?#].*)?$', 1), '') AS track_id,
                CAST(round(streams) AS BIGINT)                     AS streams,
                nullif(trim(trend), '')                            AS trend,
                title,
                artist
            FROM (SELECT * FROM {csv_sql} {where_sql} {limit_sql})
            """,
            params,
        )
        result.rows_read = db.row_count(con, "_charts_raw")
        result.unmatched_regions = dict(
            con.execute(
                """
                SELECT coalesce(r.region, '<empty>'), count(*) FROM _charts_raw r
                LEFT JOIN _charts_region_map m ON m.key = lower(r.region)
                WHERE m.iso2 IS NULL GROUP BY 1 ORDER BY 2 DESC
                """
            ).fetchall()
        )
        result.missing_track_id = con.execute(
            "SELECT count(*) FROM _charts_raw WHERE track_id IS NULL"
        ).fetchone()[0]

        # Valid rows, one per primary key (the real file has no duplicates; keep the busiest if any).
        con.execute(
            """
            CREATE OR REPLACE TEMP TABLE _charts_stage AS
            SELECT r.chart_date, m.iso2 AS country, r.chart, r.position, r.track_id, r.streams, r.trend,
                   r.title, r.artist
            FROM _charts_raw r JOIN _charts_region_map m ON m.key = lower(r.region)
            WHERE r.track_id IS NOT NULL AND r.chart_date IS NOT NULL AND r.position IS NOT NULL
              AND r.chart IS NOT NULL
            QUALIFY row_number() OVER (
                PARTITION BY r.chart_date, m.iso2, r.chart, r.position
                ORDER BY r.streams DESC NULLS LAST, r.track_id) = 1
            ORDER BY r.chart_date, m.iso2, r.chart, r.position
            """
        )
        con.execute("DROP TABLE _charts_raw")
        result.rows_loaded, result.min_date, result.max_date = con.execute(
            "SELECT count(*), min(chart_date), max(chart_date) FROM _charts_stage"
        ).fetchone()
        unmatched_rows = sum(result.unmatched_regions.values())
        result.rows_skipped = result.rows_read - result.rows_loaded
        result.duplicate_keys = max(0, result.rows_skipped - unmatched_rows - result.missing_track_id)

        con.execute(
            """
            INSERT OR REPLACE INTO chart_entries
                (chart_date, country, chart, position, track_id, streams, trend)
            SELECT chart_date, country, chart, position, track_id, streams, trend FROM _charts_stage
            """
        )

        # One representative (latest) title + credit string per track.
        con.execute(
            f"""
            CREATE OR REPLACE TEMP TABLE _charts_tracks AS
            SELECT track_id, latest.title AS title, {_split_artists_sql("latest.artist")} AS artists
            FROM (
                SELECT track_id, arg_max({{'title': title, 'artist': artist}}, chart_date) AS latest
                FROM _charts_stage GROUP BY track_id
            )
            """
        )
        result.tracks = db.row_count(con, "_charts_tracks")
        con.execute(
            f"""
            INSERT INTO tracks (track_id, name, primary_artist_name, source)
            SELECT track_id, title, nullif({_unprotect_sql("artists[1]")}, ''), 'charts' FROM _charts_tracks
            ON CONFLICT (track_id) DO UPDATE SET
                name                = coalesce(tracks.name, excluded.name),
                primary_artist_name = coalesce(tracks.primary_artist_name, excluded.primary_artist_name),
                source              = coalesce(tracks.source, excluded.source)
            """
        )
        con.execute(
            f"""
            CREATE OR REPLACE TEMP TABLE _charts_credits AS
            SELECT track_id, artist_id, name,
                   CAST(row_number() OVER (PARTITION BY track_id ORDER BY pos) - 1 AS INTEGER) AS position
            FROM (
                SELECT track_id, artist_key(name) AS artist_id, arg_min(name, pos) AS name, min(pos) AS pos
                FROM (
                    SELECT track_id, {_unprotect_sql("part")} AS name, pos
                    FROM (SELECT track_id, unnest(artists) AS part, unnest(range(len(artists))) AS pos
                          FROM _charts_tracks)
                )
                WHERE norm_text(name) <> ''
                GROUP BY track_id, artist_id
            )
            """
        )
        con.execute(
            """
            INSERT INTO artists (artist_id, name, source)
            SELECT artist_id, mode(name), 'charts' FROM _charts_credits GROUP BY artist_id
            ON CONFLICT (artist_id) DO UPDATE SET source = coalesce(artists.source, excluded.source)
            """
        )
        result.artists = con.execute("SELECT count(DISTINCT artist_id) FROM _charts_credits").fetchone()[0]
        # Only credit tracks that have no credits yet, so richer (Spotify-id) credits are never mixed
        # with name-key duplicates of the same artists.
        con.execute(
            """
            INSERT INTO track_artists (track_id, artist_id, position)
            SELECT c.track_id, c.artist_id, c.position FROM _charts_credits c
            WHERE NOT EXISTS (SELECT 1 FROM track_artists t WHERE t.track_id = c.track_id)
            """
        )

        result.seconds = round(time.perf_counter() - started, 2)
        con.execute(
            """
            INSERT INTO charts_load_log VALUES
                (current_localtimestamp(), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                result.source_file,
                sample,
                since,
                until,
                result.rows_read,
                result.rows_loaded,
                result.rows_skipped,
                list(result.unmatched_regions),
                result.min_date,
                result.max_date,
                result.seconds,
            ],
        )
        for t in ("_charts_stage", "_charts_tracks", "_charts_credits", "_charts_region_map"):
            con.execute(f"DROP TABLE IF EXISTS {t}")
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise
    return result


# --------------------------------------------------------------------------------------- downloads


def _file_name_for(url: str) -> str:
    name = Path(urlparse(url).path).name
    return name if name.lower().endswith((".zip", ".csv", ".gz")) else DEFAULT_FILE


def download(url: str, dest: Path) -> Path:
    """Stream ``url`` to ``dest`` (via a ``.part`` file). No credentials are sent."""
    import requests
    from rich.progress import DownloadColumn, Progress, TransferSpeedColumn

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    with requests.get(url, stream=True, timeout=60, allow_redirects=True) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("content-length") or 0) or None
        with Progress(*Progress.get_default_columns(), DownloadColumn(), TransferSpeedColumn()) as progress:
            task = progress.add_task(f"Downloading {dest.name}", total=total)
            with open(tmp, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=8 * 1024 * 1024):
                    fh.write(chunk)
                    progress.advance(task, len(chunk))
    tmp.replace(dest)
    return dest


def kaggle_credentials_present() -> bool:
    if os.environ.get("KAGGLE_API_TOKEN") or (
        os.environ.get("KAGGLE_USERNAME") and os.environ.get("KAGGLE_KEY")
    ):
        return True
    config_dir = Path(os.environ.get("KAGGLE_CONFIG_DIR") or Path.home() / ".kaggle")
    return (config_dir / "kaggle.json").exists() or (config_dir / "access_token").exists()


KAGGLE_HELP = f"""\
[bold]Kaggle download needs the `kaggle` extra and API credentials.[/]

  1. uv sync --extra kaggle
  2. Create a token at https://www.kaggle.com/settings (API -> Create New Token) and save it as
     ~/.kaggle/kaggle.json (chmod 600), or export KAGGLE_USERNAME and KAGGLE_KEY.
  3. explore-spotify ingest charts --kaggle

No credentials? [bold]explore-spotify ingest charts[/] (no arguments) downloads the same public
dataset anonymously from {DEFAULT_URL}
Or download it in a browser from https://www.kaggle.com/datasets/{KAGGLE_DATASET} and run
[bold]explore-spotify ingest charts path/to/archive.zip[/]"""


def download_with_kaggle(dest_dir: Path) -> Path | None:
    """Download via the authenticated Kaggle API. Returns ``None`` (after printing help) if unavailable."""
    if not kaggle_credentials_present():
        console.print(KAGGLE_HELP)
        return None
    try:
        import kaggle  # noqa: F401  (import side effect: authenticates, raises without creds)
    except ImportError:
        console.print(KAGGLE_HELP)
        return None
    except Exception as exc:  # kaggle raises OSError / ValueError when credentials are missing
        console.print(f"[yellow]Kaggle authentication failed:[/] {exc}\n")
        console.print(KAGGLE_HELP)
        return None
    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()
    dest_dir.mkdir(parents=True, exist_ok=True)
    api.dataset_download_files(KAGGLE_DATASET, path=str(dest_dir), unzip=False, quiet=False)
    return dest_dir / f"{KAGGLE_DATASET.split('/')[1]}.zip"


def _print_result(r: LoadResult) -> None:
    t = Table("metric", "value", title=f"Spotify Charts <- {r.source_file}")
    for k, v in [
        ("rows read", f"{r.rows_read:,}"),
        ("rows loaded", f"{r.rows_loaded:,}"),
        ("rows skipped", f"{r.rows_skipped:,}"),
        ("  unmatched region", f"{sum(r.unmatched_regions.values()):,}"),
        ("  missing track id", f"{r.missing_track_id:,}"),
        ("  duplicate key", f"{r.duplicate_keys:,}"),
        ("dates", f"{r.min_date} .. {r.max_date}"),
        ("distinct tracks", f"{r.tracks:,}"),
        ("distinct artists", f"{r.artists:,}"),
        ("seconds", f"{r.seconds:.1f}"),
    ]:
        t.add_row(k, v)
    console.print(t)
    if r.unmatched_regions:
        console.print(
            "[yellow]Unmatched regions[/] (add them to countries.csv aliases): "
            + ", ".join(f"{k} ({v:,} rows)" for k, v in r.unmatched_regions.items())
        )


@app.callback(invoke_without_command=True, context_settings={"allow_interspersed_args": True})
def charts(
    path: Path | None = typer.Argument(
        None, help="charts.csv / .csv.gz / Kaggle .zip. Omit to download the public dataset."
    ),
    kaggle: bool = typer.Option(False, "--kaggle", help="Download with the Kaggle API (needs creds)."),
    url: str | None = typer.Option(None, "--url", help=f"Download from this URL [default: {DEFAULT_URL}]"),
    sample: int | None = typer.Option(None, "--sample", min=1, help="Load only the first N rows."),
    since: datetime | None = typer.Option(None, formats=["%Y-%m-%d"], help="Only dates >= this."),
    until: datetime | None = typer.Option(None, formats=["%Y-%m-%d"], help="Only dates <= this."),
    refresh: bool = typer.Option(False, "--refresh", help="Re-download even if a cached copy exists."),
) -> None:
    """Load the historical Spotify Charts into DuckDB (idempotent)."""
    raw = get_settings().raw_dir / "charts"
    if path is None:
        if kaggle:
            path = raw / f"{KAGGLE_DATASET.split('/')[1]}.zip"
            if refresh or not path.exists():
                path = download_with_kaggle(raw)
                if path is None:
                    raise typer.Exit(1)
        else:
            src = url or DEFAULT_URL
            path = raw / _file_name_for(src)
            if refresh or not path.exists():
                console.print(f"Downloading {src}\n  -> {path}")
                download(src, path)
            else:
                console.print(f"Using cached {path} (--refresh to re-download)")
    elif kaggle or url:
        raise typer.BadParameter("Give either PATH or --kaggle/--url, not both.")

    con = db.connect()
    try:
        db.apply_schema(con)
        result = load(
            con,
            path,
            sample=sample,
            since=since.date() if since else None,
            until=until.date() if until else None,
            extract_dir=raw,
        )
        db.build_marts(con)
    finally:
        con.close()
    _print_result(result)
