"""`explore-spotify` command-line interface.

Sub-command groups are discovered automatically so features can be added without editing this file:

* every module in ``explore_spotify.ingest`` exposing ``app: typer.Typer`` becomes
  ``explore-spotify ingest <CLI_NAME>`` (``CLI_NAME`` defaults to the module name). A module can set
  ``CLI_PARENT = "root"`` to be mounted at the top level instead (e.g. ``explore-spotify api ...``).
* every module in ``explore_spotify.commands`` exposing ``app`` becomes ``explore-spotify <CLI_NAME>``.
"""

from __future__ import annotations

import importlib
import pkgutil
import subprocess
import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from explore_spotify import db, resolve
from explore_spotify.config import get_settings

app = typer.Typer(help="Explore Spotify data with DuckDB.", no_args_is_help=True, add_completion=False)
ingest_app = typer.Typer(help="Load data sources into DuckDB.", no_args_is_help=True)
app.add_typer(ingest_app, name="ingest")
console = Console()


def _discover(package: str, default_parent: str) -> None:
    pkg = importlib.import_module(package)
    for info in sorted(pkgutil.iter_modules(pkg.__path__), key=lambda m: m.name):
        if info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{package}.{info.name}")
        sub = getattr(module, "app", None)
        if not isinstance(sub, typer.Typer):
            continue
        name = getattr(module, "CLI_NAME", info.name)
        parent = getattr(module, "CLI_PARENT", default_parent)
        (app if parent == "root" else ingest_app).add_typer(sub, name=name)


_discover("explore_spotify.ingest", "ingest")
_discover("explore_spotify.commands", "root")


@app.command()
def init() -> None:
    """Create the database and apply the schema (idempotent)."""
    path = get_settings().database
    con = db.init_db(path)
    n = con.execute("SELECT count(*) FROM table_registry").fetchone()[0]
    con.close()
    console.print(f"[green]Initialised[/] {path} ({n} registered tables)")


@app.command()
def build() -> None:
    """Re-apply the schema and rebuild all SQL marts."""
    con = db.connect()
    schema = db.apply_schema(con)
    marts = db.build_marts(con)
    con.close()
    console.print(f"[green]Applied[/] {len(schema)} schema files, built {len(marts)} marts")


@app.command()
def query(
    sql: str = typer.Argument(..., help="SQL to run against the project database."),
    limit: int = typer.Option(50, help="Max rows to print."),
) -> None:
    """Run a SQL query and print the result."""
    con = db.connect(read_only=True)
    rel = con.sql(sql)
    if rel is None:
        console.print("[green]OK[/]")
        return
    df = rel.limit(limit).df()
    table = Table(show_lines=False)
    for col in df.columns:
        table.add_column(str(col))
    for row in df.itertuples(index=False):
        table.add_row(*("" if v is None else str(v) for v in row))
    console.print(table)


@app.command()
def doctor() -> None:
    """Show configuration, every registered table with its privacy level and row count, and track
    resolution coverage per source."""
    s = get_settings()
    console.print(f"Database: [bold]{s.database}[/] ({'exists' if s.database.exists() else 'missing'})")
    console.print(
        f"Spotify API credentials: {'[green]set[/]' if s.spotify_configured else '[yellow]not set[/]'}"
    )
    con = db.connect(read_only=True)
    table = Table("table", "visibility", "source", "rows")
    for name, vis, source in con.execute(
        "SELECT table_name, visibility, source FROM table_registry ORDER BY source, table_name"
    ).fetchall():
        colour = "red" if vis == "private" else "green"
        table.add_row(name, f"[{colour}]{vis}[/]", source, f"{db.row_count(con, name):,}")
    console.print(table)
    resolve.print_coverage(con, console)


@app.command(name="app")
def run_app(port: int = typer.Option(8501, help="Port for the Streamlit server.")) -> None:
    """Launch the Streamlit dashboard."""
    home = Path(__file__).parent / "app" / "Home.py"
    raise typer.Exit(
        subprocess.call([sys.executable, "-m", "streamlit", "run", str(home), "--server.port", str(port)])
    )


def main() -> None:
    app()


if __name__ == "__main__":
    main()
