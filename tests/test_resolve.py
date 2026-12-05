"""Cross-source track resolution (issue #10): normalisation, track_xref, enriched marts, coverage."""

from datetime import UTC, datetime

import pytest
from typer.testing import CliRunner

from explore_spotify import db, resolve
from explore_spotify.cli import app
from explore_spotify.ingest import charts, tracks

F1, F2, F3, F4, F5, F6, F7 = ("F" * 20 + f"{i:02d}" for i in range(1, 8))
C1, C2, C3, C5, C6, C7, C8 = ("C" * 20 + f"{i:02d}" for i in (1, 2, 3, 5, 6, 7, 8))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # featured-artist credits, every spelling
        ("Halo Song (feat. Someone)", "halo song"),
        ("Halo Song (Feat. Someone & Other)", "halo song"),
        ("Halo Song (ft. Someone)", "halo song"),
        ("Halo Song [ft Someone]", "halo song"),
        ("Halo Song (featuring Someone)", "halo song"),
        ("Halo Song (with Someone)", "halo song"),
        ("Halo Song - feat. Someone", "halo song"),
        ("Halo Song (feat.Someone)", "halo song"),
        # remaster / edit / version suffixes
        ("Yesterday - Remastered 2009", "yesterday"),
        ("Yesterday - Remastered", "yesterday"),
        ("Yesterday - 2009 Remaster", "yesterday"),
        ("Yesterday - 2015 Digital Remaster", "yesterday"),
        ("Yesterday (Remastered 2009)", "yesterday"),
        ("Yesterday (2009 Remaster)", "yesterday"),
        ("Yesterday – 2019 Remaster", "yesterday"),  # en dash
        ("Mas Que Nada - Radio Edit", "mas que nada"),
        ("Mas Que Nada (Radio Edit)", "mas que nada"),
        ("Hey Jude - Single Version", "hey jude"),
        ("Hey Jude - Mono", "hey jude"),
        ("Song (2011 Remaster) - Radio Edit", "song"),
        ('Endless Love - From "The Endless Love" Soundtrack', "endless love"),
        ('Kabhii Tumhhe (From "Shershaah")', "kabhii tumhhe"),
        # different recordings are kept apart
        ("Despacito - Remix", "despacito remix"),
        ("Halo Song - Live", "halo song live"),
        ("Halo Song (Acoustic)", "halo song acoustic"),
        # words that merely start like a keyword are not stripped
        ("Without Me", "without me"),
        ("Song (Withdrawal)", "song withdrawal"),
        ("Fifth Avenue - Freestyle", "fifth avenue freestyle"),
        # unicode folding and punctuation
        ("Café del Mar", "cafe del mar"),
        ("Pokémon Thème", "pokemon theme"),
        ("HALO SONG!!!", "halo song"),
        ("Don't Stop   Me-Now", "don t stop me now"),
        ("夜に駆ける", "夜に駆ける"),
        ("Король и Шут (feat. Гость)", "король и шут"),
        # never collapse to empty
        ("(With You)", "with you"),
        ("", ""),
        (None, ""),
    ],
)
def test_norm_title(con, raw, expected):
    assert resolve.norm_title(con, raw) == expected


def test_name_key(con):
    assert resolve.name_key(con, "Halo Song!", "Beyoncé") == "name:beyonce|halo song"


@pytest.fixture
def loaded(con, fixtures_dir, tmp_path):
    tracks.load(con, fixtures_dir / "xref_features.csv")
    charts.load(con, fixtures_dir / "xref_charts.csv", extract_dir=tmp_path)
    db.build_marts(con)
    return con


def _xref(con, table="track_xref_public"):
    return {
        r[0]: r[1:]
        for r in con.execute(f"SELECT source_key, track_id, method, confidence FROM {table}").fetchall()
    }


def test_chart_resolution(loaded):
    x = _xref(loaded)
    assert x[F5] == (F5, "exact", 1.0)
    assert x[C2] == (F1, "name", 0.9)  # same norm_text; F1 beats the less popular F2
    assert x[C1] == (F1, "name", 0.75)  # equal only after dropping the feat. credit
    assert x[C3] == (F3, "name", 0.75)  # remaster suffix + accent-folded artist
    assert x[C7] == (F4, "name", 0.75)  # radio edit, accent fold, first credited artist
    assert x[C8] == (F7, "name", 0.75)  # viral50 too: (with X) vs [ft. X]
    assert C5 not in x  # no candidate
    assert C6 not in x  # only a remix exists - a different recording
    assert set(loaded.execute("SELECT DISTINCT source FROM track_xref_public").fetchall()) == {("charts",)}


def test_resolution_is_deterministic(loaded):
    first = sorted(loaded.execute("SELECT * FROM track_xref_public").fetchall())
    db.build_marts(loaded)
    assert sorted(loaded.execute("SELECT * FROM track_xref_public").fetchall()) == first


def test_track_features_resolved(loaded):
    rows = loaded.execute(
        "SELECT track_id, features_track_id, match_method, valence, genres FROM track_features_resolved"
    ).fetchall()
    by_id = {r[0]: r[1:] for r in rows}
    assert len(by_id) == len(rows)  # one row per track_id
    assert by_id[F1][:2] == (F1, "exact") and by_id[F1][3] == ["dance", "pop"]
    assert by_id[C1][:2] == (F1, "name")
    assert by_id[C1][2] == by_id[F1][2]
    assert C5 not in by_id


def test_chart_entries_enriched(loaded):
    n_entries = db.row_count(loaded, "chart_entries")
    assert db.row_count(loaded, "chart_entries_enriched") == n_entries  # no fan-out from genres
    row = loaded.execute(
        "SELECT track_name, artist_name, features_track_id, match_confidence, genres "
        "FROM chart_entries_enriched WHERE track_id = ?",
        [C1],
    ).fetchone()
    assert row == ("Halo Song (feat. Someone)", "Ana Example", F1, 0.75, ["dance", "pop"])
    assert loaded.execute(
        "SELECT features_track_id FROM chart_entries_enriched WHERE track_id = ?", [C5]
    ).fetchone() == (None,)


def test_resolve_track_helper(loaded):
    assert resolve.resolve_track(loaded, track_id=F3) == resolve.Match(F3, "exact", 1.0)
    assert resolve.resolve_track(loaded, track_id=C2) == resolve.Match(F1, "name", 0.9)
    assert resolve.resolve_track(loaded, "halo song", "ANA EXAMPLE") == resolve.Match(F1, "name", 0.9)
    assert resolve.resolve_track(loaded, "Night Drive (Remastered)", "Zoë Placeholder") == resolve.Match(
        F3, "name", 0.75
    )
    assert resolve.resolve_track(loaded, "Nobody Has This", "Ana Example") is None
    assert resolve.resolve_track(loaded, track_id="unknown") is None


def _add_personal(con):
    ts = datetime(2024, 1, 1, tzinfo=UTC)
    plays = [
        # key, track_id, name, artist, ms, content_type
        ("p1", F1, "Halo Song", "Ana Example", 1000, "track"),  # exact
        ("p2", C2, "HALO SONG!", "Ana Example", 3000, "track"),  # a chart id -> its chart resolution
        ("p3", None, "Night Drive (Remastered)", "Zoë Placeholder", 2000, "track"),  # account-data format
        ("p4", "X" * 22, "Unknown Thing", "Nobody", 4000, "track"),  # unresolved
        ("p5", None, None, None, 5000, "episode"),
    ]
    con.executemany(
        "INSERT INTO plays (play_key, ts, ms_played, content_type, track_id, track_name, artist_name) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(k, ts, ms, ct, tid, n, a) for k, tid, n, a, ms, ct in plays],
    )
    con.execute(
        "INSERT INTO api_tracks (track_id, name, artist_names) VALUES (?, 'Lost', ['Ana Example']), "
        "(?, 'Summer', ['DJ Fixture'])",
        [C8, "Y" * 22],
    )
    con.execute(
        "INSERT INTO playlist_tracks (playlist_id, position, track_id, track_name, artist_names, is_local) "
        "VALUES ('pl', 0, NULL, 'Cafe Del Mar (Radio Edit)', ['Beyonce Test'], true), "
        "('pl', 1, ?, 'Summer (feat. Guest Star)', ['DJ Fixture'], false)",
        [F5],
    )
    con.execute(
        "INSERT INTO recent_plays (played_at, track_id, track_name, artist_names) "
        "VALUES (?, ?, 'Halo Song', ['Ana Example'])",
        [ts, F2],
    )


def test_private_resolution(loaded):
    _add_personal(loaded)
    rows = loaded.execute(
        "SELECT source, source_key, track_id, method, confidence FROM track_xref_private"
    ).fetchall()
    x = {(r[0], r[1]): r[2:] for r in rows}
    assert x[("plays", F1)] == (F1, "exact", 1.0)
    assert x[("plays", C2)] == (F1, "name", 0.9)
    assert x[("plays", "name:zoe placeholder|night drive remastered")] == (F3, "name", 0.75)
    assert ("plays", "X" * 22) not in x
    assert x[("api_tracks", C8)] == (F7, "name", 0.75)  # inherited from the chart resolution
    assert x[("api_tracks", "Y" * 22)] == (F5, "name", 0.75)  # "Summer" vs "Summer (feat. Guest Star)"
    assert x[("playlist_tracks", "name:beyonce test|cafe del mar radio edit")] == (F4, "name", 0.75)
    assert x[("playlist_tracks", F5)] == (F5, "exact", 1.0)
    assert x[("recent_plays", F2)] == (F2, "exact", 1.0)  # an exact id always wins over popularity
    # the combined view = public + private
    assert db.row_count(loaded, "track_xref") == db.row_count(loaded, "track_xref_public") + len(rows)


def test_plays_enriched(loaded):
    _add_personal(loaded)
    rows = loaded.execute(
        "SELECT play_key, features_track_id, match_method, genres FROM plays_enriched ORDER BY play_key"
    ).fetchall()
    assert len(rows) == db.row_count(loaded, "plays")
    assert rows == [
        ("p1", F1, "exact", ["dance", "pop"]),
        ("p2", F1, "name", ["dance", "pop"]),
        ("p3", F3, "name", ["rock"]),
        ("p4", None, None, None),
        ("p5", None, None, None),
    ]


def test_coverage(loaded):
    _add_personal(loaded)
    df = resolve.coverage(loaded).set_index("source")
    top = df.loc["charts top200"]
    assert (top.tracks, top.exact_tracks, top.resolved_tracks) == (7, 1, 5)
    assert top.weighted_exact_pct == pytest.approx(100 * 400 / 3000)
    assert top.weighted_resolved_pct == pytest.approx(100 * 2800 / 3000)
    assert df.loc["charts viral50"].resolved_pct == 100.0
    plays = df.loc["plays"]
    assert (plays.tracks, plays.exact_tracks, plays.resolved_tracks) == (4, 1, 3)
    assert plays.weighted_resolved_pct == pytest.approx(100 * 6000 / 10000)
    assert set(df.index) == {
        "charts top200",
        "charts viral50",
        "plays",
        "api_tracks",
        "playlist_tracks",
        "recent_plays",
    }


def test_coverage_empty(con):
    assert resolve.coverage(con).empty


def test_xref_privacy(con):
    vis = db.table_visibility(con)
    for name in (
        "track_name_index",
        "track_xref_public",
        "track_features_resolved",
        "chart_entries_enriched",
    ):
        assert vis[name] == "public", name
    for name in ("track_xref_private", "track_xref", "plays_enriched"):
        assert vis[name] == "private", name


def test_doctor_prints_coverage(db_file, fixtures_dir, tmp_path):
    con = db.connect(db_file)
    tracks.load(con, fixtures_dir / "xref_features.csv")
    charts.load(con, fixtures_dir / "xref_charts.csv", extract_dir=tmp_path)
    db.build_marts(con)
    con.close()
    result = CliRunner().invoke(app, ["doctor"])
    assert result.exit_code == 0, result.output
    assert "charts top200" in result.output.replace("\n", " ") or "top200" in result.output
    assert "93.3%" in result.output


def test_doctor_on_empty_db(db_file):
    result = CliRunner().invoke(app, ["doctor"])
    assert result.exit_code == 0, result.output
    assert "no chart, history or API tracks" in result.output
