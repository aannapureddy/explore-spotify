from pathlib import Path

from typer.testing import CliRunner

from explore_spotify import db, docs_gen
from explore_spotify.cli import app

COMMITTED = Path(__file__).parent.parent / "docs" / "data_dictionary.md"
runner = CliRunner()


def test_generator_lists_every_registered_table(con):
    text = docs_gen.generate(con)
    registered = db.table_visibility(con)
    assert registered, "registry is empty"
    for name, visibility in registered.items():
        assert f"### `{name}`" in text, f"{name} missing from the data dictionary"
        section = text.split(f"### `{name}`", 1)[1].split("\n### ", 1)[0]
        assert f"| **Visibility** | {visibility} |" in section
    assert "unregistered" not in text


def test_columns_types_and_sql_comments(con):
    rels = {r.name: r for r in docs_gen.collect(con)}
    entries = rels["chart_entries"]
    assert entries.kind == "table" and entries.visibility == "public" and entries.source == "charts"
    assert entries.defined_in == "schema/10_charts.sql"
    cols = {c.name: c for c in entries.columns}
    assert cols["chart_date"].type == "DATE"
    assert "viral50" in cols["streams"].description  # inline `-- NULL for viral50`
    # A mart header comment (`--   peak_position   best position ...`) documents its column.
    peak = {c.name: c for c in rels["chartexp_track_summary"].columns}["peak_position"]
    assert peak.description.startswith("best position")
    assert rels["plays_enriched"].kind == "view" and rels["plays_enriched"].visibility == "private"


def test_row_counts_only_when_asked(con):
    assert "**Rows**" not in docs_gen.generate(con)
    with_rows = docs_gen.generate(con, row_counts=True)
    assert "| **Rows** |" in with_rows
    assert docs_gen.strip_row_counts(with_rows) == docs_gen.generate(con)


def test_committed_data_dictionary_is_up_to_date():
    """Fails when the schema/marts change without `uv run explore-spotify docs` being re-run."""
    fresh = docs_gen.generate()
    committed = COMMITTED.read_text(encoding="utf-8")
    assert docs_gen.strip_row_counts(committed) == docs_gen.strip_row_counts(fresh), (
        "docs/data_dictionary.md is stale - run `uv run explore-spotify docs` and commit the result"
    )


def test_docs_cli_writes_and_checks(db_file, tmp_path):
    out = tmp_path / "dd.md"
    result = runner.invoke(app, ["docs", "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert out.read_text().startswith("# Data dictionary")
    assert runner.invoke(app, ["docs", "--out", str(out), "--check"]).exit_code == 0
    out.write_text("stale\n")
    assert runner.invoke(app, ["docs", "--out", str(out), "--check"]).exit_code == 1
    result = runner.invoke(app, ["docs", "--out", str(out), "--from-db"])
    assert result.exit_code == 0, result.output
    assert "| **Rows** |" in out.read_text()
