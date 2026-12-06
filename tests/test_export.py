"""Static-site export (#26): allowlist, privacy refusal, budget and manifest on tiny fixtures."""

import json
from datetime import UTC, datetime

import duckdb
import pytest
from typer.testing import CliRunner

from explore_spotify import db
from explore_spotify import export as ex
from explore_spotify.cli import app
from explore_spotify.ingest import charts, tracks


@pytest.fixture
def loaded(con, fixtures_dir, tmp_path):
    charts.load(con, fixtures_dir / "worldmap_charts.csv", extract_dir=tmp_path / "x")
    tracks.load(con, fixtures_dir / "featurelab_tracks.csv")
    db.build_marts(con)
    return con


def test_allowlist_sources_are_public_in_a_fresh_db(con):
    ex.check_allowlist(con, ex.DATASETS)  # does not raise
    vis = db.table_visibility(con)
    assert all(vis[s] == "public" for d in ex.DATASETS for s in d.sources)


def test_export_writes_parquet_and_manifest(loaded, tmp_path):
    out = tmp_path / "site" / "data"
    when = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    manifest = ex.export_site(loaded, out, generated_at=when)

    on_disk = json.loads((out / "manifest.json").read_text())
    assert on_disk["generated_at"] == "2026-01-02T03:04:05+00:00"
    assert {a["author"] for a in on_disk["attributions"]} == {"dhruvildave", "maharshipandya"}
    assert [d["name"] for d in on_disk["datasets"]] == [d.name for d in ex.DATASETS]
    assert on_disk["total_bytes"] == sum(d["bytes"] for d in manifest["datasets"]) > 0

    for d in on_disk["datasets"]:
        path = out / d["file"]
        assert path.exists() and path.stat().st_size == d["bytes"]
        n = duckdb.execute(f"SELECT count(*) FROM '{path.as_posix()}'").fetchone()[0]
        assert n == d["rows"]
        cols = duckdb.sql(f"SELECT * FROM '{path.as_posix()}'").columns
        assert cols == [c["name"] for c in d["columns"]]
        assert d["description"]

    by = {d["name"]: d for d in on_disk["datasets"]}
    assert by["worldmap_weekly"]["rows"] > 0
    assert by["chart_daily_top10"]["rows"] > 0
    assert by["genre_fingerprint"]["rows"] > 0
    assert by["feature_tracks"]["rows"] > 0
    # every track in the exported chart tables has a name in chart_tracks
    missing = duckdb.execute(
        f"""SELECT count(*) FROM '{(out / "chart_daily_top10.parquet").as_posix()}'
            WHERE track_id NOT IN (SELECT track_id FROM '{(out / "chart_tracks.parquet").as_posix()}')"""
    ).fetchone()[0]
    assert missing == 0


def test_private_source_is_refused_and_nothing_written(loaded, tmp_path):
    bad = ex.Dataset(name="leak", sql="SELECT * FROM plays", max_rows=10, sources=("plays",))
    out = tmp_path / "out"
    with pytest.raises(ex.ExportError, match="private"):
        ex.export_site(loaded, out, datasets=(*ex.DATASETS, bad))
    assert not out.exists()
    assert not any(p.name.startswith(".site-export-") for p in tmp_path.iterdir())


def test_unregistered_source_is_refused(loaded, tmp_path):
    loaded.execute("CREATE TABLE scratch AS SELECT 1 AS x")
    bad = ex.Dataset(name="scratch", sql="SELECT * FROM scratch", max_rows=10, sources=("scratch",))
    with pytest.raises(ex.ExportError, match="not in table_registry"):
        ex.export_site(loaded, tmp_path / "out", datasets=[bad])
    assert not (tmp_path / "out").exists()


def test_undeclared_source_in_sql_is_refused(con):
    # Declares only a public table but sneaks a JOIN against a private one.
    bad = ex.Dataset(
        name="sneaky",
        sql="SELECT c.* FROM countries c JOIN api_top_items a ON a.name = c.name",
        max_rows=10,
        sources=("countries",),
    )
    with pytest.raises(ex.ExportError, match="undeclared"):
        ex.check_allowlist(con, [bad])


def test_referenced_objects_parser():
    sql = 'WITH x AS (SELECT * FROM "Foo") SELECT * FROM x JOIN main.bar b ON 1=1 LEFT JOIN (SELECT 1) q'
    assert ex.referenced_objects(sql) == {"foo", "x", "bar"}


def test_budget_exceeded_writes_nothing(loaded, tmp_path):
    out = tmp_path / "out"
    with pytest.raises(ex.ExportError, match="budget"):
        ex.export_site(loaded, out, budget_bytes=100)
    assert not out.exists()


def test_row_cap_truncates_and_is_reported(loaded, tmp_path):
    ds = ex.Dataset(
        name="few_countries",
        sql="SELECT iso2 FROM countries ORDER BY iso2",
        max_rows=3,
        sources=("countries",),
    )
    m = ex.export_site(loaded, tmp_path / "out", datasets=[ds])
    entry = m["datasets"][0]
    assert entry["rows"] == 3 and entry["capped"] and entry["source_rows"] > 3


def test_stale_files_from_previous_manifest_are_removed(loaded, tmp_path):
    out = tmp_path / "out"
    a = ex.Dataset(name="a", sql="SELECT 1 AS x FROM countries LIMIT 1", max_rows=5, sources=("countries",))
    b = ex.Dataset(name="b", sql="SELECT 2 AS x FROM countries LIMIT 1", max_rows=5, sources=("countries",))
    ex.export_site(loaded, out, datasets=[a, b])
    (out / "keep_me.txt").write_text("unrelated")
    ex.export_site(loaded, out, datasets=[a])
    assert (out / "a.parquet").exists()
    assert not (out / "b.parquet").exists()
    assert (out / "keep_me.txt").exists()


def test_cli_export_site(db_file, tmp_path):
    out = tmp_path / "site_data"
    result = CliRunner().invoke(app, ["export", "site", "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert (out / "manifest.json").exists()
    result = CliRunner().invoke(app, ["export", "site", "--out", str(out), "--budget-mb", "0.00001"])
    assert result.exit_code == 1
    assert "budget" in result.output


def test_verify_site_flags_private_sources_and_stray_files(con, tmp_path):
    import json

    from explore_spotify.export import MANIFEST, verify_site

    out = tmp_path / "data"
    out.mkdir()
    (out / MANIFEST).write_text(
        json.dumps(
            {
                "datasets": [
                    {"name": "ok", "file": "ok.parquet", "sources": ["countries"]},
                    {"name": "bad", "file": "bad.parquet", "sources": ["plays"]},
                ]
            }
        )
    )
    (out / "ok.parquet").write_bytes(b"")
    (out / "bad.parquet").write_bytes(b"")
    (out / "stray.parquet").write_bytes(b"")
    problems = verify_site(con, out)
    assert any("'plays' is private" in p for p in problems)
    assert any("stray.parquet" in p for p in problems)
    (out / "stray.parquet").unlink()
    (out / MANIFEST).write_text(
        json.dumps({"datasets": [{"name": "ok", "file": "ok.parquet", "sources": ["countries"]}]})
    )
    (out / "bad.parquet").unlink()
    assert verify_site(con, out) == []
