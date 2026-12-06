"""Static-site data export: an explicit allowlist of public, aggregated datasets written as zstd Parquet.

Every dataset is a name, a SQL query, a row cap and an explicit list of the objects the query reads.
Before anything is written, every declared source is checked against ``table_registry``: a source that
is ``private`` or unregistered aborts the whole export. The query text is also scanned for
``FROM``/``JOIN`` targets as a safety net, so a query cannot read an object it did not declare.

Files are staged in a temporary directory, the total size is checked against a budget, and only then
moved into the output directory together with ``manifest.json``.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import duckdb

DEFAULT_BUDGET_BYTES = 50 * 1024 * 1024
ROW_GROUP_SIZE = 100_000
MANIFEST = "manifest.json"

ATTRIBUTIONS = [
    {
        "name": "Spotify Charts (2017-2021)",
        "author": "dhruvildave",
        "url": "https://www.kaggle.com/datasets/dhruvildave/spotify-charts",
        "used_for": "Daily Top 200 / Viral 50 charts per country",
    },
    {
        "name": "Spotify Tracks Dataset",
        "author": "maharshipandya",
        "url": "https://huggingface.co/datasets/maharshipandya/spotify-tracks-dataset",
        "used_for": "Audio features and genres",
    },
]


class ExportError(RuntimeError):
    """Raised when the export would leak private data or break its budget. Nothing is written."""


@dataclass(frozen=True)
class Dataset:
    name: str
    sql: str
    max_rows: int
    sources: tuple[str, ...]
    description: str = ""
    ctes: tuple[str, ...] = field(default=())  # names defined in the query's WITH clause

    @property
    def file(self) -> str:
        return f"{self.name}.parquet"


# --------------------------------------------------------------------------------------------------
# The allowlist. Only public, aggregated or sampled data designed for the static site.
# --------------------------------------------------------------------------------------------------

DATASETS: tuple[Dataset, ...] = (
    Dataset(
        name="countries",
        description="Chart countries: lowercase ISO2 code ('global' = worldwide), ISO3, name, region",
        sources=("countries", "worldmap_weekly"),
        max_rows=500,
        sql="""
            SELECT iso2, iso3, name, region, subregion, lat, lon
            FROM countries
            WHERE iso2 IN (SELECT DISTINCT country FROM worldmap_weekly) OR iso2 = 'global'
            ORDER BY iso2
        """,
    ),
    Dataset(
        name="worldmap_weekly",
        description=(
            "Per ISO week (Monday) and country: the #1 Top 200 track and top lead artist by weekly "
            "streams, total streams, shares and the share of streams from tracks not on the Global chart"
        ),
        sources=("worldmap_weekly",),
        max_rows=60_000,
        sql="""
            SELECT week, iso_week, country, iso3, country_name, region, days,
                   total_streams, top_track_id, top_track_name, top_track_artist, top_track_streams,
                   CAST(top_track_share AS FLOAT) AS top_track_share, top_track_days_at_1,
                   top_artist_name, top_artist_streams,
                   CAST(top_artist_share AS FLOAT) AS top_artist_share,
                   CAST(local_share AS FLOAT) AS local_share
            FROM worldmap_weekly
            ORDER BY week, country
        """,
    ),
    Dataset(
        name="chart_tracks",
        description=(
            "Top 200 tracks: the 20,000 with the most chart streams plus every track in the exported "
            "weekly/daily chart tables; peak, days on chart, countries, streams"
        ),
        sources=("chartexp_track_summary", "chartexp_weekly_top", "chart_entries"),
        ctes=("needed", "ranked"),
        max_rows=60_000,
        sql="""
            WITH needed AS (
                SELECT DISTINCT track_id FROM chartexp_weekly_top WHERE chart = 'top200' AND weekly_rank <= 10
                UNION
                SELECT DISTINCT track_id FROM chart_entries
                WHERE chart = 'top200' AND (country = 'global' OR position <= 10)
            ),
            ranked AS (
                SELECT s.*, coalesce(s.streams_global, 0) + coalesce(s.streams_countries, 0) AS streams_total,
                       row_number() OVER (
                           ORDER BY coalesce(s.streams_global, 0) + coalesce(s.streams_countries, 0) DESC,
                                    s.track_id) AS stream_rank
                FROM chartexp_track_summary s
                WHERE s.chart = 'top200'
            )
            SELECT track_id, name, primary_artist, artists, countries, peak_position, global_peak,
                   first_date, last_date, days_on_chart, streams_global, streams_countries, streams_total
            FROM ranked
            WHERE stream_rank <= 20000 OR track_id IN (SELECT track_id FROM needed)
            ORDER BY streams_total DESC, track_id
        """,
    ),
    Dataset(
        name="chart_weekly_top10",
        description=(
            "Weekly Top 10 per country and ISO week (Monday), ranked by mean daily Top 200 position "
            "(off-chart days count as 201)"
        ),
        sources=("chartexp_weekly_top",),
        max_rows=300_000,
        sql="""
            SELECT country, week, CAST(weekly_rank AS TINYINT) AS weekly_rank, track_id,
                   CAST(days_on AS TINYINT) AS days_on, CAST(avg_position AS FLOAT) AS avg_position,
                   CAST(best_position AS SMALLINT) AS best_position, streams
            FROM chartexp_weekly_top
            WHERE chart = 'top200' AND weekly_rank <= 10
            ORDER BY country, week, weekly_rank
        """,
    ),
    Dataset(
        name="chart_daily_top10",
        description="Daily Top 10 of the Top 200 chart for every country (and Global)",
        sources=("chart_entries",),
        max_rows=1_500_000,
        sql="""
            SELECT country, chart_date, CAST(position AS TINYINT) AS position, track_id, streams
            FROM chart_entries
            WHERE chart = 'top200' AND position <= 10
            ORDER BY country, chart_date, position
        """,
    ),
    Dataset(
        name="chart_global_daily",
        description="The full daily Global Top 200 (position and streams per day)",
        sources=("chart_entries",),
        max_rows=400_000,
        sql="""
            SELECT chart_date, CAST(position AS SMALLINT) AS position, track_id, streams
            FROM chart_entries
            WHERE chart = 'top200' AND country = 'global'
            ORDER BY chart_date, position
        """,
    ),
    Dataset(
        name="genre_fingerprint",
        description="Per genre: number of tracks and the mean of every audio feature",
        sources=("featurelab_genre_fingerprint",),
        max_rows=1_000,
        sql="SELECT * FROM featurelab_genre_fingerprint ORDER BY genre",
    ),
    Dataset(
        name="feature_tracks",
        description=(
            "A deterministic ~15k-track sample of the features dataset, stratified by first genre "
            "(about 130 tracks per genre), with names, artist, genres and audio features"
        ),
        sources=("featurelab_tracks",),
        ctes=("t",),
        max_rows=16_000,
        sql="""
            WITH t AS (
                SELECT *, split_part(genres, ', ', 1) AS genre,
                       row_number() OVER (PARTITION BY split_part(genres, ', ', 1)
                                          ORDER BY hash(track_id), track_id) AS rn,
                       count(DISTINCT split_part(genres, ', ', 1)) OVER () AS n_genre
                FROM featurelab_tracks
            )
            SELECT track_id, name, artist, genre, genres, popularity, explicit,
                   CAST(danceability AS FLOAT) AS danceability, CAST(energy AS FLOAT) AS energy,
                   CAST(loudness AS FLOAT) AS loudness, CAST(speechiness AS FLOAT) AS speechiness,
                   CAST(acousticness AS FLOAT) AS acousticness,
                   CAST(instrumentalness AS FLOAT) AS instrumentalness,
                   CAST(liveness AS FLOAT) AS liveness, CAST(valence AS FLOAT) AS valence,
                   CAST(tempo AS FLOAT) AS tempo, "key", "mode", time_signature,
                   CAST(duration_min AS FLOAT) AS duration_min
            FROM t
            WHERE rn <= ceil(15000.0 / greatest(n_genre, 1))
            ORDER BY genre, track_id
        """,
    ),
    Dataset(
        name="country_similarity",
        description=(
            "Per calendar year, every pair of countries (both directions): shared Top 200 tracks, Jaccard "
            "similarity of the track sets and cosine similarity of the stream vectors"
        ),
        sources=("similarity_pairs",),
        max_rows=100_000,
        sql="""
            SELECT period_label AS year, country_a, country_b, n_a, n_b, n_shared,
                   CAST(jaccard AS FLOAT) AS jaccard, CAST(cosine AS FLOAT) AS cosine,
                   CAST(min_coverage AS FLOAT) AS min_coverage
            FROM similarity_pairs
            WHERE grain = 'year' AND country_a <> 'global' AND country_b <> 'global'
            ORDER BY year, country_a, country_b
        """,
    ),
)


# --------------------------------------------------------------------------------------------------
# Privacy checks
# --------------------------------------------------------------------------------------------------

_FROM_JOIN = re.compile(r"\b(?:FROM|JOIN)\s+(\"[^\"]+\"|[A-Za-z_][\w.]*)", re.IGNORECASE)


def referenced_objects(sql: str) -> set[str]:
    """Names that appear after FROM / JOIN (subqueries ``FROM (`` are skipped). Lowercased, unquoted."""
    names = set()
    for m in _FROM_JOIN.finditer(sql):
        name = m.group(1).strip('"').lower()
        names.add(name.rsplit(".", 1)[-1])
    return names


def check_dataset(ds: Dataset, registry: dict[str, str]) -> None:
    """Raise ExportError unless every object the dataset reads is declared and registered public."""
    declared = {s.lower() for s in ds.sources}
    undeclared = referenced_objects(ds.sql) - declared - {c.lower() for c in ds.ctes}
    if undeclared:
        raise ExportError(f"dataset {ds.name!r} reads undeclared objects: {sorted(undeclared)}")
    for src in sorted(declared):
        vis = registry.get(src)
        if vis is None:
            raise ExportError(f"dataset {ds.name!r}: source {src!r} is not in table_registry")
        if vis != "public":
            raise ExportError(f"dataset {ds.name!r}: source {src!r} is {vis}; only public data is exported")


def check_allowlist(con: duckdb.DuckDBPyConnection, datasets: tuple[Dataset, ...] | list[Dataset]) -> None:
    names = [d.name for d in datasets]
    if len(set(names)) != len(names):
        raise ExportError("duplicate dataset names in the allowlist")
    registry = {
        str(t).lower(): v
        for t, v in con.execute("SELECT table_name, visibility FROM table_registry").fetchall()
    }
    for ds in datasets:
        check_dataset(ds, registry)


# --------------------------------------------------------------------------------------------------
# Export
# --------------------------------------------------------------------------------------------------


def _write_dataset(con: duckdb.DuckDBPyConnection, ds: Dataset, path: Path) -> dict:
    body = ds.sql.strip().rstrip(";")
    rel = con.sql(f"SELECT * FROM ({body}) AS q LIMIT {int(ds.max_rows) + 1}")
    total = int(con.execute(f"SELECT count(*) FROM ({body}) AS q").fetchone()[0])
    capped = total > ds.max_rows
    con.execute(
        f"COPY (SELECT * FROM ({body}) AS q LIMIT {int(ds.max_rows)}) TO '{path.as_posix()}' "
        f"(FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE {ROW_GROUP_SIZE})"
    )
    columns = [{"name": n, "type": str(t)} for n, t in zip(rel.columns, rel.types, strict=True)]
    return {
        "name": ds.name,
        "file": ds.file,
        "description": ds.description,
        "rows": min(total, ds.max_rows),
        "source_rows": total,
        "capped": capped,
        "bytes": path.stat().st_size,
        "columns": columns,
        "sources": list(ds.sources),
    }


def export_site(
    con: duckdb.DuckDBPyConnection,
    out: Path,
    *,
    datasets: tuple[Dataset, ...] | list[Dataset] = DATASETS,
    budget_bytes: int = DEFAULT_BUDGET_BYTES,
    generated_at: datetime | None = None,
) -> dict:
    """Write every allowlisted dataset to ``out`` as Parquet plus ``manifest.json``. Returns the manifest.

    Raises ``ExportError`` (writing nothing) if a source is private/unregistered or the budget is exceeded.
    """
    check_allowlist(con, datasets)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    entries = []
    with tempfile.TemporaryDirectory(prefix=".site-export-", dir=out.parent) as tmp:
        stage = Path(tmp)
        for ds in datasets:
            entries.append(_write_dataset(con, ds, stage / ds.file))
        total = sum(e["bytes"] for e in entries)
        if total > budget_bytes:
            sizes = ", ".join(f"{e['name']}={e['bytes'] / 1e6:.1f} MB" for e in entries)
            raise ExportError(
                f"export is {total / 1e6:.1f} MB, over the {budget_bytes / 1e6:.1f} MB budget ({sizes})"
            )
        manifest = {
            "generated_at": (generated_at or datetime.now(UTC)).isoformat(timespec="seconds"),
            "total_bytes": total,
            "budget_bytes": budget_bytes,
            "attributions": ATTRIBUTIONS,
            "datasets": entries,
        }
        out.mkdir(parents=True, exist_ok=True)
        _remove_stale(out, {e["file"] for e in entries})
        for e in entries:
            shutil.move(stage / e["file"], out / e["file"])
        (out / MANIFEST).write_text(json.dumps(manifest, indent=2, default=str) + "\n", encoding="utf-8")
    return manifest


def _remove_stale(out: Path, keep: set[str]) -> None:
    """Delete Parquet files listed in a previous manifest that this export no longer produces."""
    old = out / MANIFEST
    if not old.exists():
        return
    try:
        previous = json.loads(old.read_text(encoding="utf-8")).get("datasets", [])
    except (json.JSONDecodeError, AttributeError):
        return
    for entry in previous:
        name = entry.get("file") if isinstance(entry, dict) else None
        if name and name not in keep and "/" not in name and name.endswith(".parquet"):
            (out / name).unlink(missing_ok=True)


def verify_site(con: duckdb.DuckDBPyConnection, out: Path) -> list[str]:
    """Independent pre-deploy check of an exported ``site/data`` folder. Returns a list of problems.

    * every dataset's declared sources must be registered ``public`` right now;
    * the folder may contain only ``manifest.json`` and the Parquet files the manifest lists.
    """
    out = Path(out)
    manifest_path = out / MANIFEST
    if not manifest_path.exists():
        return [f"missing {manifest_path}"]
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    registry = {
        str(t).lower(): v
        for t, v in con.execute("SELECT table_name, visibility FROM table_registry").fetchall()
    }
    problems = []
    listed = {MANIFEST}
    for entry in manifest.get("datasets", []):
        listed.add(entry["file"])
        for src in entry.get("sources", []):
            vis = registry.get(src.lower())
            if vis != "public":
                problems.append(f"{entry['name']}: source {src!r} is {vis or 'unregistered'}")
    for f in out.iterdir():
        if f.name not in listed:
            problems.append(f"unexpected file in {out}: {f.name}")
    return problems
