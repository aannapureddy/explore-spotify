import shutil

import duckdb
import pytest
from typer.testing import CliRunner

from explore_spotify import db
from explore_spotify.cli import app
from explore_spotify.ingest import tracks

runner = CliRunner()
T1, T2, T3, T4, T5 = (f"AAAAAAAAAAAAAAAAAAAAA{i}" for i in range(1, 6))


@pytest.fixture
def sample(fixtures_dir):
    return fixtures_dir / "tracks_features_sample.csv"


def _one(con, sql, params=None):
    return con.execute(sql, params).fetchone()


def test_track_features_is_public(con):
    assert db.table_visibility(con)["track_features"] == "public"


def test_load_counts(con, sample):
    stats = tracks.load(con, sample)
    assert stats == {
        "rows_read": 7,
        "tracks": 5,
        "artists": 4,
        "track_artists": 7,
        "track_genres": 6,
        "genres": 6,
    }
    for table, n in [
        ("track_features", 5),
        ("tracks", 5),
        ("artists", 4),
        ("track_artists", 7),
        ("track_genres", 6),
    ]:
        assert db.row_count(con, table) == n, table


def test_multi_genre_track_is_deduped(con, sample):
    tracks.load(con, sample)
    assert _one(con, "SELECT count(*), max(popularity) FROM track_features WHERE track_id = ?", [T1]) == (
        1,
        72,
    )
    genres = con.execute("SELECT genre FROM track_genres WHERE track_id = ? ORDER BY genre", [T1]).fetchall()
    assert genres == [("acoustic",), ("pop",)]
    assert _one(con, "SELECT DISTINCT source FROM track_genres") == ("tracks",)


def test_features_are_typed(con, sample):
    tracks.load(con, sample)
    row = _one(
        con,
        """SELECT explicit, "key", "mode", instrumentalness, tempo, time_signature, duration_ms, source
           FROM track_features WHERE track_id = ?""",
        [T2],
    )
    assert row == (True, 7, 0, 0.0, 98.5, 4, 180500, "tracks")
    assert _one(con, 'SELECT "key", tempo FROM track_features WHERE track_id = ?', [T3]) == (-1, 70.25)
    assert _one(con, "SELECT instrumentalness FROM track_features WHERE track_id = ?", [T1])[0] == 1.01e-06


def test_artists_split_and_keyed(con, sample):
    tracks.load(con, sample)
    credits = con.execute(
        "SELECT artist_id, position FROM track_artists WHERE track_id = ? ORDER BY position", [T2]
    ).fetchall()
    assert credits == [("name:zoe placeholder", 0), ("name:ana example", 1), ("name:third act", 2)]
    # "Zoë" and "Zoe" share one artist row.
    assert _one(con, "SELECT count(*) FROM artists WHERE artist_id = 'name:zoe placeholder'") == (1,)
    # Non-Latin names get a real key rather than collapsing to 'name:'.
    assert _one(con, "SELECT name FROM artists WHERE artist_id = 'name:テスト歌手'") == ("テスト歌手",)
    assert _one(con, "SELECT count(*) FROM artists WHERE artist_id = 'name:'") == (0,)
    assert _one(con, "SELECT primary_artist_name, name FROM tracks WHERE track_id = ?", [T4]) == (
        "テスト歌手",
        "夜",
    )
    assert _one(con, "SELECT name, album_name FROM tracks WHERE track_id = ?", [T2]) == (
        "Together, Again",
        "Duets",
    )


def test_track_without_artists(con, sample):
    tracks.load(con, sample)
    assert _one(con, "SELECT count(*) FROM track_artists WHERE track_id = ?", [T5]) == (0,)
    assert _one(con, "SELECT count(*) FROM track_features WHERE track_id = ?", [T5]) == (1,)


def test_load_is_idempotent(con, sample):
    first = tracks.load(con, sample)
    counts = {t: db.row_count(con, t) for t in ("track_features", "tracks", "artists", "track_artists")}
    assert tracks.load(con, sample) == first
    assert {t: db.row_count(con, t) for t in counts} == counts


def test_upserts_existing_tracks_without_blanking(con, sample):
    con.execute(
        "INSERT INTO tracks (track_id, name, popularity, source) VALUES (?, 'Old', 1, 'charts')", [T1]
    )
    con.execute("INSERT INTO tracks (track_id, name, source) VALUES (?, 'Kept', 'charts')", [T5])
    con.execute(
        "INSERT INTO artists (artist_id, name, followers, source) VALUES ('name:ana example', 'x', 9, 'c')"
    )
    tracks.load(con, sample)
    assert _one(con, "SELECT name, popularity, source FROM tracks WHERE track_id = ?", [T1]) == (
        "Morning Song",
        72,
        "tracks",
    )
    assert _one(con, "SELECT name FROM tracks WHERE track_id = ?", [T5]) == ("Kept",)
    assert _one(con, "SELECT name, followers, source FROM artists WHERE artist_id = 'name:ana example'") == (
        "Ana Example",
        9,
        "c",
    )


def test_load_parquet(con, sample, tmp_path):
    pq = tmp_path / "sample.parquet"
    duckdb.execute(f"COPY (SELECT * FROM read_csv('{sample}')) TO '{pq}' (FORMAT parquet)")
    assert tracks.load(con, pq)["tracks"] == 5
    assert _one(con, "SELECT explicit FROM track_features WHERE track_id = ?", [T2]) == (True,)


def test_hf_url_translation():
    assert tracks._https_url("hf://datasets/owner/name/dir/data.csv") == (
        "https://huggingface.co/datasets/owner/name/resolve/main/dir/data.csv"
    )
    assert tracks._https_url("hf://datasets/owner/name@v1/data.csv").endswith("/name/resolve/v1/data.csv")
    assert tracks._https_url("https://x/y.csv") == "https://x/y.csv"


def test_cli_path(db_file, sample):
    result = runner.invoke(app, ["ingest", "tracks", "--path", str(sample)])
    assert result.exit_code == 0, result.output
    con = db.connect(db_file, read_only=True)
    assert db.row_count(con, "track_features") == 5
    con.close()


def test_cli_uses_cached_download_offline(db_file, sample, tmp_path, monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("network used")

    monkeypatch.setattr(tracks.requests, "get", no_network)
    cached = tracks.cache_path(tracks.DEFAULT_URL, tmp_path / "raw")
    cached.parent.mkdir(parents=True)
    shutil.copy(sample, cached)
    result = runner.invoke(app, ["ingest", "tracks"])
    assert result.exit_code == 0, result.output
    assert "5 tracks" in result.output


def test_cli_rejects_url_and_path(db_file, sample):
    result = runner.invoke(app, ["ingest", "tracks", "--path", str(sample), "--url", "https://x/y.csv"])
    assert result.exit_code != 0
