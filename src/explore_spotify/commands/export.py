"""`explore-spotify export ...` - write tables out of DuckDB."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console

from explore_spotify import db

CLI_NAME = "export"
app = typer.Typer(help="Export tables to files.", no_args_is_help=True)
console = Console()

FORMATS = {"csv": "(FORMAT csv, HEADER true)", "parquet": "(FORMAT parquet, COMPRESSION zstd)"}


def export_table(con, table: str, out: Path, fmt: str = "parquet") -> Path:
    if fmt not in FORMATS:
        raise ValueError(f"format must be one of {sorted(FORMATS)}")
    if not db.table_exists(con, table):
        raise ValueError(f"unknown table or view: {table}")
    out.parent.mkdir(parents=True, exist_ok=True)
    con.execute(f"COPY (SELECT * FROM \"{table}\") TO '{out.as_posix()}' {FORMATS[fmt]}")
    return out


@app.command("table")
def table_cmd(
    name: str = typer.Argument(..., help="Table or view name."),
    fmt: str = typer.Option("parquet", "--format", "-f", help="csv or parquet"),
    out: Path | None = typer.Option(
        None, "--out", "-o", help="Output path (default: data/exports/<name>.<fmt>)"
    ),
) -> None:
    """Export one table or view to CSV or Parquet."""
    from explore_spotify.config import get_settings

    con = db.connect(read_only=True)
    target = out or get_settings().data_dir / "exports" / f"{name}.{fmt}"
    export_table(con, name, target, fmt)
    console.print(f"[green]Wrote[/] {target}")
