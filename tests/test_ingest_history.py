import json
import shutil
import zipfile
from datetime import UTC, datetime

import pytest
from typer.testing import CliRunner

from explore_spotify import db
from explore_spotify.cli import app
from explore_spotify.ingest import history

runner = CliRunner()


@pytest.fixture
def extended(fixtures_dir):
    return fixtures_dir / "history" / "extended"


@pytest.fixture
def account(fixtures_dir):
    return fixtures_dir / "history" / "account"


def _by_type(con):
    return dict(con.execute("SELECT content_type, count(*) FROM plays GROUP BY ALL").fetchall())


def test_tables_registered_private(con):
    vis = db.table_visibility(con)
    assert vis["plays"] == "private"
    assert vis["history_imports"] == "private"
    sources = dict(con.execute("SELECT table_name, source FROM table_registry").fetchall())
    assert sources["plays"] == sources["history_imports"] == "history"


def test_classify():
    assert history.classify("Streaming_History_Audio_2023-2024_0.json") == "extended"
    assert (
        history.classify("Spotify Extended Streaming History/Streaming_History_Video_2023.json") == "extended"
    )
    assert history.classify("endsong_3.json") == "extended"
    assert history.classify("StreamingHistory_music_0.json") == "account"
    assert history.classify("StreamingHistory_podcast_1.json") == "account"
    assert history.classify("StreamingHistory0.json") == "account"
    assert history.classify("__MACOSX/._Streaming_History_Audio_2023_0.json") is None
    assert history.classify("Userdata.json") is None
    assert history.classify("ReadMeFirst_ExtendedStreamingHistory.pdf") is None


def test_load_extended_folder(con, extended):
    result = history.load(con, extended)
    assert len(result.files) == 4  # 3 audio (one older variant) + 1 video; the .txt is ignored
    assert result.rows_read == 12
    assert result.rows_inserted == 11  # one row duplicated across two files
    assert result.total_plays == db.row_count(con, "plays") == 11
    assert result.first_ts == datetime(2019, 11, 20, 22, 15, 2, tzinfo=UTC)
    assert result.last_ts == datetime(2024, 3, 10, 12, 4, tzinfo=UTC)
    assert _by_type(con) == {"track": 7, "episode": 1, "audiobook": 1, "video": 1, "unknown": 1}


def test_field_mapping(con, extended):
    history.load(con, extended)
    con.execute("SET TimeZone = 'UTC'")
    row = con.execute(
        """
        SELECT strftime(ts, '%Y-%m-%dT%H:%M:%S'), ms_played, track_uri, track_id, track_name, artist_name,
               album_name, platform, conn_country, reason_start, reason_end, shuffle, skipped, offline,
               incognito, source_file
        FROM plays WHERE ts = '2023-06-01 08:03:30+00'
        """
    ).fetchone()
    assert row == (
        "2023-06-01T08:03:30",
        12000,
        "spotify:track:0FixtureTrackBbbbbbbbb",
        "0FixtureTrackBbbbbbbbb",
        "Glass Harbour",
        "Mira Testwell",
        "Coastlines",
        "ios",
        "US",
        "clickrow",
        "fwdbtn",
        True,
        True,
        False,
        False,
        "Streaming_History_Audio_2023-2024_0.json",
    )
    ep = con.execute(
        "SELECT episode_name, show_name, episode_uri, track_uri, track_id FROM plays "
        "WHERE content_type = 'episode'"
    ).fetchone()
    assert ep == (
        "Episode 42: Mock Objects",
        "The Imaginary Podcast",
        "spotify:episode:0FixtureEpisode1111111",
        None,
        None,
    )
    book = con.execute(
        "SELECT audiobook_title, audiobook_uri, audiobook_chapter_title FROM plays "
        "WHERE content_type = 'audiobook'"
    ).fetchone()
    assert book == ("A Made-Up Novel", "spotify:show:0FixtureAudiobook11111", "Chapter 1")
    assert con.execute("SELECT count(*) FROM plays WHERE incognito").fetchone()[0] == 1
    unknown = con.execute(
        "SELECT track_name, track_uri, ms_played, shuffle FROM plays WHERE content_type = 'unknown'"
    ).fetchone()
    assert unknown == (None, None, 0, None)


def test_older_variant_missing_keys(con, extended):
    history.load(con, extended)
    rows = con.execute(
        """
        SELECT track_name, platform, skipped, audiobook_title, audiobook_uri FROM plays
        WHERE source_file = 'Streaming_History_Audio_2019-2021_2.json' ORDER BY ts
        """
    ).fetchall()
    assert rows == [
        ("Old Favourite", "iOS 14.4 (iPhone12,1)", None, None, None),
        ("Dusty Tape", "iOS 14.4 (iPhone12,1)", None, None, None),
    ]


def test_no_identifying_columns(con, extended):
    history.load(con, extended)
    cols = {r[0] for r in con.execute("DESCRIBE plays").fetchall()}
    assert not {c for c in cols if "ip" in c.split("_") or "user" in c or "agent" in c}
    dump = json.dumps(con.execute("SELECT * FROM plays").fetchall(), default=str)
    for secret in ("192.0.2.", "198.51.100.", "fixture_user"):
        assert secret not in dump


def test_reimport_is_incremental(con, extended, tmp_path):
    history.load(con, extended)
    again = history.load(con, extended)
    assert again.rows_read == 12
    assert again.rows_inserted == 0
    assert db.row_count(con, "plays") == 11

    # A later export overlapping the previous one: only the genuinely new row is added.
    newer = tmp_path / "newer"
    newer.mkdir()
    rows = json.loads((extended / "Streaming_History_Audio_2024_1.json").read_text())
    rows.append({**rows[-1], "ts": "2024-04-01T10:00:00Z", "ms_played": 1000})
    (newer / "Streaming_History_Audio_2024_1.json").write_text(json.dumps(rows))
    third = history.load(con, newer)
    assert (third.rows_read, third.rows_inserted) == (4, 1)
    assert db.row_count(con, "plays") == 12

    log = con.execute(
        "SELECT import_id, files, rows_read, rows_inserted FROM history_imports ORDER BY 1"
    ).fetchall()
    assert log == [(1, 4, 12, 11), (2, 4, 12, 0), (3, 1, 4, 1)]


def test_play_key_is_deterministic(extended):
    keys = []
    for _ in range(2):
        c = db.connect(":memory:")
        db.apply_schema(c)
        history.load(c, extended)
        keys.append([r[0] for r in c.execute("SELECT play_key FROM plays ORDER BY play_key").fetchall()])
        c.close()
    assert keys[0] == keys[1]
    assert len(set(keys[0])) == 11


def test_load_zip(con, extended, tmp_path):
    archive = tmp_path / "my_spotify_data.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for p in sorted(extended.iterdir()):
            zf.write(p, f"Spotify Extended Streaming History/{p.name}")
        zf.write(
            extended / "Streaming_History_Audio_2024_1.json", "__MACOSX/._Streaming_History_Audio_2024_1.json"
        )
    result = history.load(con, archive)
    assert (len(result.files), result.rows_read, result.rows_inserted) == (4, 12, 11)
    assert con.execute("SELECT count(DISTINCT source_file) FROM plays").fetchone()[0] == 4
    assert (
        con.execute("SELECT count(*) FROM plays WHERE source_file LIKE '%/%' OR source_file LIKE '%Spotify%'")
    ).fetchone()[0] == 0
    # Same data via the folder afterwards adds nothing.
    assert history.load(con, extended).rows_inserted == 0


def test_load_single_file(con, extended):
    result = history.load(con, extended / "Streaming_History_Video_2023-2024.json")
    assert (result.rows_read, result.rows_inserted) == (1, 1)
    assert _by_type(con) == {"video": 1}


def test_account_data_fallback(con, account):
    result = history.load(con, account)
    assert result.files == ["StreamingHistory_music_0.json", "StreamingHistory_podcast_0.json"]
    assert (result.rows_read, result.rows_inserted) == (4, 4)
    assert _by_type(con) == {"track": 3, "episode": 1}
    assert con.execute("SELECT count(*) FROM plays WHERE track_uri IS NOT NULL").fetchone()[0] == 0
    con.execute("SET TimeZone = 'UTC'")
    track = con.execute(
        "SELECT strftime(ts, '%Y-%m-%d %H:%M'), artist_name, track_name, ms_played FROM plays "
        "WHERE track_name = 'Paper Lanterns'"
    ).fetchone()
    assert track == ("2022-12-30 23:58", "The Fictional Owls", "Paper Lanterns", 214000)
    ep = con.execute("SELECT show_name, episode_name FROM plays WHERE content_type = 'episode'").fetchone()
    assert ep == ("The Imaginary Podcast", "Episode 41: Fakes and Stubs")
    assert history.load(con, account).rows_inserted == 0


def test_does_not_touch_shared_tables(con, extended, account):
    history.load(con, extended)
    history.load(con, account)
    for table in ("tracks", "artists", "track_artists", "track_genres"):
        assert db.row_count(con, table) == 0, table


def test_no_history_files(con, tmp_path):
    (tmp_path / "Userdata.json").write_text("{}")
    with pytest.raises(FileNotFoundError):
        history.load(con, tmp_path)
    assert db.row_count(con, "history_imports") == 0


def test_cli(db_file, extended, tmp_path):
    folder = tmp_path / "export"
    shutil.copytree(extended, folder)
    result = runner.invoke(app, ["ingest", "history", str(folder)])
    assert result.exit_code == 0, result.output
    assert "files:     4" in result.output
    assert "rows read: 12" in result.output
    assert "new rows:  11" in result.output
    assert "2019-11-20 -> 2024-03-10" in result.output

    result = runner.invoke(app, ["ingest", "history", str(folder)])
    assert result.exit_code == 0, result.output
    assert "new rows:  0" in result.output

    con = db.connect(db_file, read_only=True)
    assert db.row_count(con, "plays") == 11
    con.close()


def test_cli_no_files(db_file, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    result = runner.invoke(app, ["ingest", "history", str(empty)])
    assert result.exit_code == 1
    assert "No streaming history files" in result.output
