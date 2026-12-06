"""DuckDB plumbing: connections, idempotent schema, the SQL "marts" builder and the table registry.

Conventions
-----------
* ``sql/schema/*.sql`` - idempotent DDL (``CREATE TABLE IF NOT EXISTS``), applied in filename order.
  Each file also registers its tables in ``table_registry`` as ``public`` or ``private``.
* ``sql/marts/*.sql`` - derived views/tables (``CREATE OR REPLACE ...``), applied in filename order
  after the schema. Because every schema file runs on every ``init``, all base tables exist (possibly
  empty), so marts always compile even when a data source has not been loaded.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from importlib import resources
from pathlib import Path

import duckdb

from explore_spotify.config import get_settings

SQL_PACKAGE = "explore_spotify.sql"
VISIBILITIES = ("public", "private")


def connect(path: str | Path | None = None, *, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    """Open the project database (``:memory:`` is allowed). Creates the parent directory if needed."""
    if path is None:
        path = get_settings().database
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        if read_only and not Path(path).exists():
            # A read-only open of a missing file fails; create an initialised empty DB first.
            init_db(path).close()
    con = duckdb.connect(str(path), read_only=read_only)
    limit = get_settings().duckdb_memory_limit
    if limit:
        con.execute(f"SET memory_limit = '{limit}'")
    return con


def _sql_files(subdir: str) -> list[tuple[str, str]]:
    root = resources.files(SQL_PACKAGE).joinpath(subdir)
    files = sorted((p for p in root.iterdir() if p.name.endswith(".sql")), key=lambda p: p.name)
    return [(p.name, p.read_text(encoding="utf-8")) for p in files]


def _run_script(con: duckdb.DuckDBPyConnection, name: str, sql: str) -> None:
    try:
        con.execute(sql)
    except duckdb.Error as exc:  # pragma: no cover - re-raised with context
        raise RuntimeError(f"Error running {name}: {exc}") from exc


def apply_schema(con: duckdb.DuckDBPyConnection) -> list[str]:
    """Apply every schema file. Safe to call repeatedly."""
    applied = []
    for name, sql in _sql_files("schema"):
        _run_script(con, name, sql)
        applied.append(name)
    seed_countries(con)
    return applied


def build_marts(con: duckdb.DuckDBPyConnection) -> list[str]:
    """(Re)build every mart. Call after loading data."""
    built = []
    for name, sql in _sql_files("marts"):
        _run_script(con, name, sql)
        built.append(name)
    return built


def init_db(path: str | Path | None = None) -> duckdb.DuckDBPyConnection:
    """Connect, apply schema and build marts. Returns a read-write connection."""
    con = connect(path)
    apply_schema(con)
    build_marts(con)
    return con


def seed_countries(con: duckdb.DuckDBPyConnection) -> None:
    """Load the packaged countries dimension (idempotent)."""
    text = resources.files("explore_spotify.resources").joinpath("countries.csv").read_text(encoding="utf-8")
    rows = list(csv.DictReader(text.splitlines()))
    con.executemany(
        """
        INSERT OR REPLACE INTO countries (iso2, iso3, name, region, subregion, lat, lon, aliases)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                r["iso2"],
                r["iso3"] or None,
                r["name"],
                r["region"],
                r["subregion"] or None,
                float(r["lat"]) if r["lat"] else None,
                float(r["lon"]) if r["lon"] else None,
                [a for a in r["aliases"].split("|") if a],
            )
            for r in rows
        ],
    )


def register_table(
    con: duckdb.DuckDBPyConnection, name: str, visibility: str, source: str, description: str = ""
) -> None:
    """Record a table's privacy level. Prefer doing this in the schema SQL file itself."""
    if visibility not in VISIBILITIES:
        raise ValueError(f"visibility must be one of {VISIBILITIES}")
    con.execute(
        "INSERT OR REPLACE INTO table_registry VALUES (?, ?, ?, ?)", [name, visibility, source, description]
    )


def table_exists(con: duckdb.DuckDBPyConnection, name: str) -> bool:
    return bool(
        con.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_name = ? AND table_schema = 'main'",
            [name],
        ).fetchone()[0]
    )


def row_count(con: duckdb.DuckDBPyConnection, name: str) -> int:
    if not table_exists(con, name):
        return 0
    return int(con.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0])


def has_rows(con: duckdb.DuckDBPyConnection, names: Iterable[str]) -> dict[str, bool]:
    return {n: row_count(con, n) > 0 for n in names}


def table_visibility(con: duckdb.DuckDBPyConnection) -> dict[str, str]:
    return dict(con.execute("SELECT table_name, visibility FROM table_registry").fetchall())


def private_tables(con: duckdb.DuckDBPyConnection) -> set[str]:
    return {t for t, v in table_visibility(con).items() if v == "private"}
