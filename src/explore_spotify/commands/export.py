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


@app.command("site")
def site_cmd(
    out: Path = typer.Option(Path("site/data"), "--out", "-o", help="Output directory for the site data."),
    budget_mb: float = typer.Option(50.0, "--budget-mb", help="Fail if the export is bigger than this."),
) -> None:
    """Export the public, allowlisted datasets for the static site (Parquet + manifest.json)."""
    from explore_spotify.export import ExportError, export_site

    con = db.connect(read_only=True)
    try:
        manifest = export_site(con, out, budget_bytes=int(budget_mb * 1024 * 1024))
    except ExportError as exc:
        console.print(f"[red]Export refused:[/] {exc}")
        raise typer.Exit(1) from exc
    finally:
        con.close()
    for d in manifest["datasets"]:
        capped = " [yellow](capped)[/]" if d["capped"] else ""
        console.print(f"  {d['name']:<22} {d['rows']:>10,} rows {d['bytes'] / 1e6:>7.2f} MB{capped}")
    console.print(
        f"[green]Wrote[/] {len(manifest['datasets'])} datasets to {out} "
        f"({manifest['total_bytes'] / 1e6:.1f} MB)"
    )


@app.command("verify-site")
def verify_site_cmd(
    out: Path = typer.Argument(Path("site/data"), help="Exported site data folder to check."),
) -> None:
    """Fail (exit 1) if the exported site data contains anything not provably public."""
    from explore_spotify.export import verify_site

    con = db.connect(read_only=True)
    problems = verify_site(con, out)
    if problems:
        for p in problems:
            console.print(f"[red]✗[/] {p}")
        raise typer.Exit(1)
    console.print(f"[green]OK[/] {out}: every dataset comes from public tables only")
