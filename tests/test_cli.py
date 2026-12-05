from typer.testing import CliRunner

from explore_spotify.cli import app

runner = CliRunner()


def test_init_and_doctor(db_file):
    assert runner.invoke(app, ["init"]).exit_code == 0
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0, result.output
    assert "countries" in result.output


def test_query(db_file):
    result = runner.invoke(app, ["query", "SELECT count(*) AS n FROM countries"])
    assert result.exit_code == 0, result.output


def test_build(db_file):
    assert runner.invoke(app, ["build"]).exit_code == 0


def test_export_table(db_file, tmp_path):
    out = tmp_path / "countries.csv"
    result = runner.invoke(app, ["export", "table", "countries", "--format", "csv", "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert out.read_text().startswith("iso2,")
