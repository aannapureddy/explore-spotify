"""My Listening (page 30): mart, analytics and page, on tiny hand-written plays (no real data)."""

from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from explore_spotify import db
from explore_spotify.analytics import mylistening as ml
from explore_spotify.ingest import history

PAGE = Path(__file__).parents[1] / "src" / "explore_spotify" / "app" / "pages" / "30_My_Listening.py"
NY, TOKYO = "America/New_York", "Asia/Tokyo"


def _insert(con, rows):
    """rows: (ts_end_utc, ms_played, content_type, creator, title[, country]). Rebuilds the marts."""
    for i, r in enumerate(rows):
        ts, ms, ctype, creator, title, *rest = r
        country = rest[0] if rest else "US"
        music = ctype == "track"
        con.execute(
            """
            INSERT INTO plays (play_key, ts, ms_played, content_type, track_uri, track_id, track_name,
                               artist_name, episode_name, show_name, conn_country)
            VALUES (?, ?::TIMESTAMPTZ, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                f"k{i}",
                ts,
                ms,
                ctype,
                f"spotify:track:T{i}" if music else None,
                f"T{i}" if music else None,
                title if music else None,
                creator if music else None,
                None if music else title,
                None if music else creator,
                country,
            ],
        )
    db.build_marts(con)


@pytest.fixture
def plays(con):
    # Two-play burst in the evening of 2023-12-31 New York time (= 2024-01-01 UTC), a skip, a podcast
    # and a 2024 afternoon session. ts is the END of each play.
    _insert(
        con,
        [
            ("2024-01-01 03:03:00+00", 180_000, "track", "Alpha", "One"),  # NY Sun 2023-12-31 22:00
            ("2024-01-01 03:06:00+00", 180_000, "track", "Alpha", "One"),  # same track, back to back
            ("2024-01-01 03:06:20+00", 20_000, "track", "Beta", "Skip Me"),  # < 30 s: not a stream
            ("2024-01-01 04:00:00+00", 1_800_000, "episode", "Show", "Ep 1"),  # podcast 03:30-04:00
            ("2024-03-05 18:04:00+00", 240_000, "track", "Beta", "Two", "GB"),  # NY Tue 13:00
            ("2024-03-05 18:08:00+00", 240_000, "track", "alpha", "ONE"),  # same artist/track, other case
        ],
    )
    return con


def test_mart_registered_private(con):
    assert db.table_visibility(con)["mylistening_plays"] == "private"
    assert db.row_count(con, "mylistening_plays") == 0  # builds on an empty database


def test_mart_columns(plays):
    row = plays.execute(
        """
        SELECT epoch_ms(ended_at) - epoch_ms(started_at), is_stream, is_podcast, creator_key, item_key
        FROM mylistening_plays WHERE play_key = 'k0'
        """
    ).fetchone()
    assert row == (180_000, True, False, "name:alpha", "name:alpha/one")
    assert plays.execute("SELECT is_podcast FROM mylistening_plays WHERE play_key = 'k3'").fetchone() == (
        True,
    )


def test_guess_timezone(plays):
    assert ml.guess_timezone("us") == "America/New_York"
    assert ml.guess_timezone("GB") == "Europe/London"
    assert ml.guess_timezone("ZZ") == ml.guess_timezone(None) == "UTC"
    assert ml.default_timezone(plays) == NY  # 5 US plays vs 1 GB


def test_kpis_music_only(plays):
    k = ml.kpis(plays, NY).iloc[0]
    assert k["plays"] == 5
    assert k["streams"] == 4  # the 20 s skip is not a stream
    assert k["minutes"] == pytest.approx((180 * 2 + 20 + 240 * 2) / 60)  # minutes count every play
    assert k["unique_tracks"] == 2  # "One" by Alpha/alpha counts once; the skipped track isn't streamed
    assert k["unique_artists"] == 2
    assert k["active_days"] == 2


def test_kpis_include_podcasts(plays):
    k = ml.kpis(plays, NY, include_podcasts=True).iloc[0]
    assert k["plays"] == 6 and k["streams"] == 5
    assert k["unique_artists"] == 3  # the show counts as a creator


def test_timezone_moves_plays_between_years(plays):
    assert ml.years(plays, NY) == [2023, 2024]
    assert ml.years(plays, TOKYO) == [2024]
    assert ml.kpis(plays, NY, year=2023).iloc[0]["streams"] == 2
    assert ml.kpis(plays, NY, year=2024).iloc[0]["streams"] == 2
    assert ml.kpis(plays, TOKYO, year=2023).iloc[0]["plays"] == 0
    by_year = ml.kpis_by_year(plays, NY)
    assert by_year["year"].tolist() == [2023, 2024]
    assert by_year["streams"].tolist() == [2, 2]


def test_daily_and_calendar_grid(plays):
    d = ml.daily(plays, NY)
    assert [pd.Timestamp(x).date() for x in d["day"]] == [date(2023, 12, 31), date(2024, 3, 5)]
    grid = ml.calendar_grid(d[pd.to_datetime(d["day"]).dt.year == 2024], 2024)
    assert len(grid) == 366
    assert grid.iloc[0][["week", "weekday"]].tolist() == [0, 0]  # 2024-01-01 was a Monday
    mar5 = grid[grid["day"] == date(2024, 3, 5)].iloc[0]
    assert (mar5["week"], mar5["weekday"], mar5["streams"]) == (9, 1, 2)
    assert mar5["minutes"] == pytest.approx(8.0)
    assert grid["minutes"].sum() == pytest.approx(8.0)
    g23 = ml.calendar_grid(d.iloc[0:0], 2023)  # empty year -> all zeros
    assert len(g23) == 365 and g23["minutes"].sum() == 0 and g23.iloc[0]["weekday"] == 6  # Sunday


def test_hour_weekday(plays):
    hw = ml.hour_weekday(plays, NY)
    assert len(hw) == 7 * 24
    hot = hw[hw["minutes"] > 0].set_index(["weekday", "hour"])["streams"].to_dict()
    assert hot == {(6, 22): 2, (1, 13): 2}  # Sun 22:0x (2 streams + the skip), Tue 13:0x
    hw_tokyo = ml.hour_weekday(plays, TOKYO)
    assert hw_tokyo.set_index(["weekday", "hour"]).loc[(0, 12), "streams"] == 2  # Mon 12:00 JST


def test_sessions(plays):
    s = ml.sessions(plays, NY, include_podcasts=True)
    # Burst 03:00-03:06:20, podcast starts 03:30 (gap 23m40s) -> same session; March is a new one.
    assert len(s) == 2
    first = s.iloc[0]
    assert first["plays"] == 4 and first["streams"] == 3
    assert first["length_min"] == pytest.approx(60.0)  # 03:00 -> 04:00 wall clock
    assert first["listened_min"] == pytest.approx((180 * 2 + 20 + 1800) / 60)
    assert pd.Timestamp(first["session_start"]) == pd.Timestamp("2023-12-31 22:00:00")
    assert ml.sessions(plays, NY, year=2024)["plays"].tolist() == [2]
    summary = ml.session_summary(s)
    assert summary["count"] == 2 and summary["longest_min"] == pytest.approx(60.0)
    assert summary["avg_min"] == pytest.approx((60 + 8) / 2)
    b = ml.session_length_buckets(s)
    assert b["bucket"].tolist() == [label for label, _ in ml.SESSION_BUCKETS]
    assert b.set_index("bucket")["sessions"].to_dict()["< 15 min"] == 1
    assert b.set_index("bucket")["sessions"].to_dict()["1–2 h"] == 1  # exactly 60 min -> next bucket
    assert b["share"].sum() == pytest.approx(1.0)


def test_session_gap_boundary(con):
    _insert(
        con,
        [
            ("2024-05-01 10:01:00+00", 60_000, "track", "A", "x"),
            ("2024-05-01 10:32:00+00", 60_000, "track", "A", "y"),  # starts exactly 30 min later: same
            ("2024-05-01 11:03:01+00", 60_000, "track", "A", "z"),  # starts 30m01s later: new session
            ("2024-05-01 11:15:00+00", 600_000, "track", "B", "long"),  # 11:05-11:15
            ("2024-05-01 11:09:00+00", 60_000, "track", "C", "short"),  # 11:08-11:09, inside "long"
            # Starts 30 min after the latest end so far (11:15), 36 min after the previous play's end:
            # the gap is measured from the running max end, so this stays in the session.
            ("2024-05-01 11:46:00+00", 60_000, "track", "D", "late"),
        ],
    )
    s = ml.sessions(con, "UTC")
    assert s["plays"].tolist() == [2, 4]
    assert s["session_id"].tolist() == [1, 2]
    assert ml.session_summary(s.iloc[0:0])["count"] == 0
    assert ml.session_length_buckets(s.iloc[0:0])["sessions"].sum() == 0


def test_monthly_artist_ranks(plays):
    r = ml.monthly_artist_ranks(plays, NY, top_n=1)
    assert set(r["artist"]) == {"Alpha"}  # most minutes overall (and the display name it's played under most)
    assert r["month"].map(lambda m: pd.Timestamp(m).strftime("%Y-%m")).tolist() == ["2023-12", "2024-03"]
    assert r["rank"].tolist() == [1, 1]
    r_all = ml.monthly_artist_ranks(plays, NY, include_podcasts=True)
    assert r_all.drop_duplicates("artist").sort_values("overall_rank")["artist"].tolist() == [
        "Show",
        "Alpha",
        "Beta",
    ]
    r_2024 = ml.monthly_artist_ranks(plays, NY, include_podcasts=True, year=2024)
    # year filters months only; the overall ranks (and therefore colours) don't change
    assert dict(zip(r_2024["artist"], r_2024["overall_rank"], strict=True)) == {"Alpha": 2, "Beta": 3}
    assert r_2024.set_index("artist")["rank"].to_dict() == {"Alpha": 1, "Beta": 2}  # tie -> by key


def test_top_tables(plays):
    a = ml.top_artists(plays, NY)
    assert a["artist"].tolist() == ["Alpha", "Beta"]
    assert a.iloc[0][["streams", "tracks"]].tolist() == [3, 1]
    t = ml.top_tracks(plays, NY, include_podcasts=True, limit=2)
    assert t["track"].tolist() == ["Ep 1", "One"]
    assert t.iloc[1][["streams", "plays"]].tolist() == [3, 3]
    assert len(ml.top_tracks(plays, NY, year=2023)) == 2  # "One" and the skip


def test_fixture_export(con, fixtures_dir):
    history.load(con, fixtures_dir / "history" / "extended")
    history.load(con, fixtures_dir / "history" / "account")
    db.build_marts(con)
    k = ml.kpis(con, "UTC").iloc[0]
    # Account rows (no URIs) and extended rows of the same song collapse into one track.
    assert (k["plays"], k["streams"], k["unique_tracks"], k["unique_artists"]) == (10, 8, 5, 3)
    assert ml.years(con, "UTC") == [2019, 2021, 2022, 2023, 2024]


def _page_db(db_file, fixtures_dir):
    con = db.connect(db_file)
    history.load(con, fixtures_dir / "history" / "extended")
    history.load(con, fixtures_dir / "history" / "account")
    db.build_marts(con)
    con.close()


def test_page_renders_with_history(db_file, fixtures_dir):
    _page_db(db_file, fixtures_dir)
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    labels = [m.label for m in at.metric]
    for label in ("Hours listened", "Streams", "Unique tracks", "Unique artists", "Active days", "Sessions"):
        assert label in labels
    assert len(at.get("plotly_chart")) == 4  # calendar, clock, sessions, bump chart
    assert [s.label for s in at.selectbox] == ["Time zone", "Year"]
    assert at.selectbox[0].value == "America/New_York"  # most plays came from the US
    assert {"Data", "By year"} <= {e.label for e in at.expander}

    at.toggle[0].set_value(True).run()
    assert not at.exception, [e.value for e in at.exception]
    at.selectbox[1].select(2023).run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.metric[1].value == "3"  # 2023 streams incl. podcasts (NY time)
    at.selectbox[0].select("Asia/Tokyo").run()
    assert not at.exception, [e.value for e in at.exception]


def test_page_only_podcasts(db_file):
    con = db.connect(db_file)
    _insert(con, [("2024-01-01 04:00:00+00", 1_800_000, "episode", "Show", "Ep 1")])
    con.close()
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("No plays match" in i.value for i in at.info)
    at.toggle[0].set_value(True).run()
    assert not at.exception, [e.value for e in at.exception]
    assert len(at.get("plotly_chart")) == 4
