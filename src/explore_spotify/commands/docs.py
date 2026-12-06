"""`explore-spotify docs` - regenerate docs/data_dictionary.md."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console

from explore_spotify import db, docs_gen

CLI_NAME = "docs"
app = typer.Typer(help="Generate documentation.", invoke_without_command=True)
console = Console()


@app.callback()
def docs(
    out: Path = typer.Option(docs_gen.DEFAULT_OUT, "--out", "-o", help="Where to write the data dictionary."),
    from_db: bool = typer.Option(
        False,
        "--from-db",
        help="Describe the configured database and include row counts, instead of a fresh empty one.",
    ),
    check: bool = typer.Option(
        False, "--check", help="Don't write; exit 1 if OUT is out of date (row counts ignored)."
    ),
) -> None:
    """Write the data dictionary (every table/view, its visibility, description and columns).

    By default it is generated from a fresh, empty database so the output is deterministic and contains
    nothing personal. That is the version committed to the repo.
    """
    if from_db:
        con = db.connect(read_only=True)
        try:
            text = docs_gen.generate(con, row_counts=True)
        finally:
            con.close()
    else:
        text = docs_gen.generate()

    if check:
        current = out.read_text(encoding="utf-8") if out.exists() else ""
        if docs_gen.strip_row_counts(current) != docs_gen.strip_row_counts(text):
            console.print(f"[red]{out} is out of date.[/] Run `uv run explore-spotify docs`.")
            raise typer.Exit(1)
        console.print(f"[green]OK[/] {out} is up to date")
        return

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    n = text.count("\n### ")
    console.print(f"[green]Wrote[/] {out} ({n} tables and views)")
