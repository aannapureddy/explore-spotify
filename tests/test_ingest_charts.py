import gzip
import shutil
import zipfile
from datetime import date

import pytest
from typer.testing import CliRunner

from explore_spotify import db
from explore_spotify.cli import app
from explore_spotify.ingest import charts

runner = CliRunner()
T = "0aaaaaaaaaaaaaaaaaaaa"  # fixture track ids are T + digit


@pytest.fixture
def sample_csv(fixtures_dir):
    return fixtures_dir / "charts_sample.csv"


def _counts(con):
    return {t: db.row_count(con, t) for t in ("chart_entries", "tracks", "artists", "track_artists")}


def test_tables_are_registered_public(con):
    vis = db.table_visibility(con)
    assert vis["chart_entries"] == "public"
    assert vis["charts_load_log"] == "public"


def test_load_counts_and_report(con, sample_csv, tmp_path):
    r = charts.load(con, sample_csv, extract_dir=tmp_path)
    assert r.rows_read == 14
    assert r.unmatched_regions == {"Atlantis": 2}
    assert r.missing_track_id == 1
    assert r.duplicate_keys == 1
    assert r.rows_loaded == 10
    assert r.rows_skipped == 4
    assert (r.min_date, r.max_date) == (date(2020, 1, 1), date(2020, 1, 2))
    assert _counts(con) == {"chart_entries": 10, "tracks": 5, "artists": 6, "track_artists": 7}
    log = con.execute(
        "SELECT source_file, rows_read, rows_loaded, unmatched_regions FROM charts_load_log"
    ).fetchall()
    assert log == [("charts_sample.csv", 14, 10, ["Atlantis"])]


def test_chart_entries_normalised(con, sample_csv, tmp_path):
    charts.load(con, sample_csv, extract_dir=tmp_path)
    by_country = dict(con.execute("SELECT country, count(*) FROM chart_entries GROUP BY 1").fetchall())
    # 'Czechia' is an alias, 'united kingdom' matches case-insensitively, 'Atlantis' is dropped.
    assert by_country == {"global": 5, "us": 2, "cz": 2, "gb": 1}
    # Track id = last path segment, query string stripped; duplicate key keeps the busier row.
    assert con.execute(
        "SELECT track_id, streams, trend FROM chart_entries WHERE country = 'us' AND position = 2"
    ).fetchone() == (T + "4", 350000, "MOVE_DOWN")
    # Viral 50 has no streams.
    assert con.execute(
        "SELECT count(*), count(streams) FROM chart_entries WHERE chart = 'viral50'"
    ).fetchone() == (3, 0)
    types = dict(con.execute("SELECT column_name, column_type FROM (DESCRIBE chart_entries)").fetchall())
    assert types["chart_date"] == "DATE"
    assert types["streams"] == "BIGINT"


def test_tracks_and_credits(con, sample_csv, tmp_path):
    charts.load(con, sample_csv, extract_dir=tmp_path)
    tracks = {
        r[0]: r[1:]
        for r in con.execute("SELECT track_id, name, primary_artist_name, source FROM tracks").fetchall()
    }
    assert tracks[T + "1"] == ("Song Alpha (Remastered)", "Artist One", "charts")  # latest title wins
    assert tracks[T + "3"] == ("Song Gamma", "Tyler, The Creator", "charts")
    credits = con.execute(
        "SELECT artist_id, position FROM track_artists WHERE track_id = ? ORDER BY position", [T + "3"]
    ).fetchall()
    assert credits == [("name:tyler the creator", 0), ("name:artist one", 1)]
    assert con.execute(
        "SELECT list(artist_id ORDER BY position) FROM track_artists WHERE track_id = ?", [T + "2"]
    ).fetchone()[0] == ["name:artist two", "name:artist three"]
    names = dict(con.execute("SELECT artist_id, name FROM artists").fetchall())
    # Non-Latin names get their own keys (they used to collapse to 'name:').
    assert names["name:아이유"] == "아이유"
    assert names["name:король и шут"] == "Король и Шут"
    assert "name:" not in names


def test_reload_is_idempotent(con, sample_csv, tmp_path):
    charts.load(con, sample_csv, extract_dir=tmp_path)
    first = _counts(con)
    snapshot = con.execute("SELECT * FROM chart_entries ORDER BY ALL").fetchall()
    charts.load(con, sample_csv, extract_dir=tmp_path)
    assert _counts(con) == first
    assert con.execute("SELECT * FROM chart_entries ORDER BY ALL").fetchall() == snapshot
    assert db.row_count(con, "charts_load_log") == 2


def test_does_not_clobber_richer_sources(con, sample_csv, tmp_path):
    con.execute(
        "INSERT INTO tracks (track_id, name, primary_artist_name, album_name, source) "
        "VALUES (?, 'Alpha (API)', 'Artist One', 'Album', 'api')",
        [T + "1"],
    )
    con.execute(
        "INSERT INTO tracks (track_id, name, source) VALUES (?, 'Beta (features)', 'tracks')", [T + "2"]
    )
    con.execute("INSERT INTO track_artists VALUES (?, '1spotifyArtistId000000', 0)", [T + "1"])
    con.execute("INSERT INTO artists (artist_id, name, source) VALUES ('name:artist two', 'Artist Two', 'x')")
    charts.load(con, sample_csv, extract_dir=tmp_path)
    assert con.execute(
        "SELECT name, primary_artist_name, album_name, source FROM tracks WHERE track_id = ?", [T + "1"]
    ).fetchone() == ("Alpha (API)", "Artist One", "Album", "api")
    # Missing values are filled in, existing ones kept.
    assert con.execute(
        "SELECT name, primary_artist_name, source FROM tracks WHERE track_id = ?", [T + "2"]
    ).fetchone() == ("Beta (features)", "Artist Two", "tracks")
    # Tracks that already have credits are not given extra name-key credits.
    assert con.execute("SELECT list(artist_id) FROM track_artists WHERE track_id = ?", [T + "1"]).fetchone()[
        0
    ] == ["1spotifyArtistId000000"]
    assert con.execute("SELECT source FROM artists WHERE artist_id = 'name:artist two'").fetchone() == ("x",)


def test_sample_and_date_filters(con, sample_csv, tmp_path):
    r = charts.load(con, sample_csv, sample=3, extract_dir=tmp_path)
    assert r.rows_read == 3 and db.row_count(con, "chart_entries") == 3
    r = charts.load(con, sample_csv, since=date(2020, 1, 2), until=date(2020, 1, 2), extract_dir=tmp_path)
    assert r.rows_read == 4
    assert r.unmatched_regions == {"Atlantis": 1}
    assert con.execute(
        "SELECT count(*) FROM chart_entries WHERE chart_date = DATE '2020-01-02'"
    ).fetchone() == (2,)


def test_zip_and_gzip_inputs(con, sample_csv, tmp_path):
    archive = tmp_path / "archive.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(sample_csv, "charts.csv")
    extract = tmp_path / "extracted"
    r = charts.load(con, archive, extract_dir=extract)
    assert r.rows_loaded == 10 and r.source_file == "archive.zip"
    assert (extract / "charts.csv").exists()
    # Second load reuses the extracted file.
    mtime = (extract / "charts.csv").stat().st_mtime_ns
    charts.load(con, archive, extract_dir=extract)
    assert (extract / "charts.csv").stat().st_mtime_ns == mtime

    gz = tmp_path / "charts.csv.gz"
    with open(sample_csv, "rb") as src, gzip.open(gz, "wb") as dst:
        shutil.copyfileobj(src, dst)
    assert charts.load(con, gz, extract_dir=tmp_path).rows_loaded == 10
    assert db.row_count(con, "chart_entries") == 10


def test_rejects_wrong_file(con, tmp_path):
    bad = tmp_path / "bad.csv"
    bad.write_text("a,b\n1,2\n")
    with pytest.raises(ValueError, match="missing column"):
        charts.load(con, bad)
    with pytest.raises(FileNotFoundError):
        charts.load(con, tmp_path / "nope.csv")


def test_artist_split_protects_comma_names(con):
    sql = charts._split_artists_sql("?")
    parts = con.execute(f"SELECT {sql}", ["Earth, Wind & Fire, Tyler, The Creator, A"]).fetchone()[0]
    assert [p.replace(charts._SEP, ", ") for p in parts] == ["Earth, Wind & Fire", "Tyler, The Creator", "A"]


def test_cli_path(db_file, sample_csv):
    result = runner.invoke(app, ["ingest", "charts", str(sample_csv), "--sample", "100"])
    assert result.exit_code == 0, result.output
    assert "Atlantis" in result.output
    con = db.connect(db_file, read_only=True)
    assert db.row_count(con, "chart_entries") == 10
    con.close()


def test_cli_url_download_is_cached_and_default_needs_credentials(db_file, sample_csv, tmp_path, monkeypatch):
    """Kaggle closed anonymous downloads: no PATH/--url means the Kaggle API (or help + exit 1)."""
    for var in ("KAGGLE_USERNAME", "KAGGLE_KEY", "KAGGLE_API_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("KAGGLE_CONFIG_DIR", str(tmp_path / "no-kaggle"))
    calls = []

    def fake_download(url, dest):
        calls.append((url, dest.name))
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(sample_csv, "rb") as src, gzip.open(dest, "wb") as dst:
            shutil.copyfileobj(src, dst)
        return dest

    monkeypatch.setattr(charts, "download", fake_download)
    result = runner.invoke(app, ["ingest", "charts"])
    assert result.exit_code == 1
    assert "kaggle.com/datasets" in result.output
    assert calls == []  # no doomed anonymous request

    mirror = "https://example.org/mirror/charts.csv.gz"
    result = runner.invoke(app, ["ingest", "charts", "--url", mirror])
    assert result.exit_code == 0, result.output
    assert calls == [(mirror, "charts.csv.gz")]
    assert runner.invoke(app, ["ingest", "charts", "--url", mirror]).exit_code == 0
    assert len(calls) == 1  # cached

    # A zip already in data/raw/charts (e.g. from an earlier --kaggle run) is reused without credentials.
    raw = tmp_path / "raw" / "charts"
    raw.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(raw / "spotify-charts.zip", "w") as zf:
        zf.write(sample_csv, "charts.csv")
    result = runner.invoke(app, ["ingest", "charts"])
    assert result.exit_code == 0, result.output
    assert len(calls) == 1


def test_cli_kaggle_without_credentials(db_file, tmp_path, monkeypatch):
    for var in ("KAGGLE_USERNAME", "KAGGLE_KEY", "KAGGLE_API_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("KAGGLE_CONFIG_DIR", str(tmp_path / "no-kaggle"))
    assert not charts.kaggle_credentials_present()
    result = runner.invoke(app, ["ingest", "charts", "--kaggle"])
    assert result.exit_code == 1
    assert "kaggle.json" in result.output


def test_cli_rejects_path_and_url(db_file, sample_csv):
    result = runner.invoke(app, ["ingest", "charts", str(sample_csv), "--url", "https://example.org/x.zip"])
    assert result.exit_code != 0
