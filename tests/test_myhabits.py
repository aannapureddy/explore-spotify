"""My Habits (page 31): mart, analytics and page, on tiny hand-written plays (no real data)."""

import math
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from explore_spotify import db
from explore_spotify.analytics import myhabits as mh
from explore_spotify.ingest import history

PAGE = Path(__file__).parents[1] / "src" / "explore_spotify" / "app" / "pages" / "31_My_Habits.py"
NY = "America/New_York"

# (ts_end_utc, ms_played, artist, track, platform, reason_start, reason_end, shuffle, skipped)
TD, T, F = "trackdone", True, False
# fmt: off
ROWS = [
    ("2022-01-01 12:03", 180_000, "A", "a1", "iOS 14.4 (iPhone12,1)", "clickrow", TD, F, F),
    ("2022-01-02 12:03", 180_000, "A", "a1", "Android OS 9 API 28 (x)", TD, TD, T, F),
    ("2022-01-03 12:03", 180_000, "B", "b1", "Windows 10 (10.0; x64)", TD, "fwdbtn", T, None),
    ("2022-01-05 12:03", 180_000, "A", "a2", "web_player windows 10;chrome", TD, TD, F, F),
    ("2022-01-05 12:10", 10_000, "B", "b1", "Partner sonos_ws Sonos;Play:1", "fwdbtn", TD, T, F),
    ("2023-03-10 12:03", 180_000, "A", "a1", "Partner android_tv Sony;TV", "clickrow", "endplay", F, T),
    ("2023-03-11 12:03", 180_000, "A", "a1", None, None, None, None, None),
    ("2023-03-11 13:03", 180_000, "C", "c1", "osx", "playbtn", TD, F, F),
]
# fmt: on


def _insert(con, rows=ROWS):
    for i, (ts, ms, artist, track, platform, rs, re, shuffle, skipped) in enumerate(rows):
        con.execute(
            """
            INSERT INTO plays (play_key, ts, ms_played, content_type, track_uri, track_id,
                               track_name, artist_name, platform, conn_country, reason_start,
                               reason_end, shuffle, skipped)
            VALUES (?, (? || ':00+00')::TIMESTAMPTZ, ?, 'track', ?, ?, ?, ?, ?, 'US', ?, ?, ?, ?)
            """,
            [
                f"k{i}",
                ts,
                ms,
                f"spotify:track:T{i}",
                f"T{i}",
                track,
                artist,
                platform,
                rs,
                re,
                shuffle,
                skipped,
            ],
        )
    db.build_marts(con)


@pytest.fixture
def plays(con):
    _insert(con)
    return con


def test_mart_registered_private_and_builds_empty(con):
    assert db.table_visibility(con)["myhabits_plays"] == "private"
    assert db.row_count(con, "myhabits_plays") == 0


def test_mart_flags(plays):
    df = plays.execute(
        "SELECT play_key, platform_family, is_skip, reason_start FROM myhabits_plays ORDER BY play_key"
    ).df()
    assert df["platform_family"].tolist() == [
        "ios",
        "android",
        "desktop",
        "web",  # web player strings mention the host OS - web wins
        "cast & speakers",
        "other",  # Android TV is a partner device, not a phone
        "unknown",
        "desktop",
    ]
    assert df["is_skip"].tolist() == [False, False, True, False, True, True, False, False]
    assert df.loc[6, "reason_start"] == "unknown"


@pytest.mark.parametrize(
    ("raw", "family"),
    [
        ("ios", "ios"),
        ("iOS 9.3.5 (iPad4,1)", "ios"),
        ("android", "android"),
        ("Android OS 6.0.1 API 23 (LGE, LG-H850)", "android"),
        ("windows", "desktop"),
        ("OS X 10.13.6 [x86 8]", "desktop"),
        ("linux", "desktop"),
        ("WebPlayer (websocket RFC6455)", "web"),
        ("web_player osx 10.14.5;chrome 75;desktop", "web"),
        ("Partner google cast_tv;Chromecast", "cast & speakers"),
        ("Partner amazon_salmon Amazon;Echo Dot", "cast & speakers"),
        ("Partner tizen_tv Samsung;UE55", "other"),
        ("Partner ps4 Sony;PS4", "other"),
        ("", "unknown"),
    ],
)
def test_platform_family(con, raw, family):
    _insert(con, [("2022-01-01 12:00", 60_000, "A", "a", raw, None, None, None, None)])
    assert con.execute("SELECT platform_family FROM myhabits_plays").fetchone()[0] == family


def test_skip_summary(plays):
    s = mh.skip_summary(plays, "UTC").iloc[0]
    assert (s["plays"], s["skips"]) == (8, 3)
    assert s["skip_rate"] == pytest.approx(3 / 8)
    assert (s["flagged_skipped"], s["forward_button"], s["under_30s"]) == (1, 1, 1)
    s23 = mh.skip_summary(plays, "UTC", year=2023).iloc[0]
    assert (s23["plays"], s23["skips"]) == (3, 1)


def test_skips_by_artist(plays):
    a = mh.skips_by_artist(plays, "UTC", min_plays=2)
    assert a["artist"].tolist() == ["B", "A"]  # C has only one play
    assert a["skip_rate"].tolist() == pytest.approx([1.0, 0.2])


def test_skips_by_hour_uses_timezone(plays):
    h = mh.skips_by_hour(plays, "UTC")
    assert len(h) == 24
    assert h.set_index("hour").loc[12, ["plays", "skips"]].tolist() == [7, 3]
    assert pd.isna(h.set_index("hour").loc[0, "skip_rate"])
    ny = mh.skips_by_hour(plays, NY).set_index("hour")
    assert ny.loc[7, "plays"] == 7 and ny.loc[8, "plays"] == 1  # EST (UTC-5) in Jan and early March


def test_skips_by_platform_and_shuffle(plays):
    p = mh.skips_by_platform(plays, "UTC")
    assert p["platform_family"].tolist() == [f for f in mh.PLATFORM_FAMILIES]  # all present, fixed order
    assert p.set_index("platform_family").loc["desktop", ["plays", "skips"]].tolist() == [2, 1]
    s = mh.skips_by_shuffle(plays, "UTC").set_index("mode")
    assert s.index.tolist() == mh.SHUFFLE_MODES
    assert s.loc["Shuffle on", ["plays", "skips"]].tolist() == [3, 2]
    assert s.loc["Shuffle off", ["plays", "skips"]].tolist() == [4, 1]
    assert s.loc["Shuffle off", "picked_share"] == pytest.approx(3 / 4)
    assert s["share_of_plays"].sum() == pytest.approx(1.0)


def test_shuffle_monthly(plays):
    m = mh.shuffle_monthly(plays, "UTC")
    jan = m.iloc[0]
    assert pd.Timestamp(jan["month"]) == pd.Timestamp("2022-01-01")
    assert jan["shuffle_share"] == pytest.approx(3 / 5)
    assert jan["picked_share"] == pytest.approx(1 / 5)
    mar = m.iloc[1]
    assert mar["plays_with_flag"] == 2 and mar["shuffle_share"] == pytest.approx(0.0)


def test_reason_flows_and_sankey(plays):
    f = mh.reason_flows(plays, "UTC")
    assert f["plays"].sum() == 8
    assert f.iloc[0][["reason_start", "reason_end", "plays"]].tolist() == ["trackdone", "trackdone", 2]
    links = mh.sankey_links(f, max_nodes=2)
    assert links["plays"].sum() == 8
    assert set(links["source"]) == {"trackdone", "clickrow", "other"}
    pairs = links.set_index(["source", "target"])["plays"].to_dict()
    assert pairs[("other", "trackdone")] == 2  # fwdbtn -> trackdone, playbtn -> trackdone
    assert pairs[("other", "other")] == 1  # unknown -> unknown
    assert links["share"].sum() == pytest.approx(1.0)
    assert len(mh.sankey_links(f, max_links=3)) == 3
    assert mh.sankey_links(f.iloc[0:0]).empty


def test_streaks(plays):
    st = mh.streaks(plays, "UTC")
    assert st["days"].tolist() == [3, 2, 1]
    summary = mh.streak_summary(st)
    assert summary["longest"] == 3 and summary["longest_start"] == date(2022, 1, 1)
    assert summary["latest"] == 2 and summary["latest_end"] == date(2023, 3, 11)
    assert summary["listening_days"] == 6
    assert mh.streaks(plays, "UTC", year=2023)["days"].tolist() == [2]
    assert mh.streak_summary(st.iloc[0:0])["longest"] == 0
    # In Tokyo (UTC+9) the two plays on 2023-03-11 12:03 and 13:03 UTC fall on 03-11 21:00 / 22:00: same.
    assert mh.streaks(plays, "Asia/Tokyo")["days"].tolist() == [3, 2, 1]


def test_artist_streaks(plays):
    a = mh.artist_streaks(plays, "UTC")
    assert a["artist"].tolist() == ["A", "C", "B"]
    assert a["days"].tolist() == [2, 1, 1]
    assert pd.Timestamp(a.iloc[0]["start_day"]).date() == date(2023, 3, 10)  # ties: the most recent run
    assert mh.artist_streaks(plays, "UTC", limit=1)["artist"].tolist() == ["A"]


def test_discovery(plays):
    d = mh.discovery_monthly(plays, "UTC")
    assert len(d) == 15  # 2022-01 .. 2023-03, every month present
    first = d.iloc[0]
    assert (first["new_artists"], first["new_tracks"], bool(first["is_first_month"])) == (2, 3, True)
    last = d.iloc[-1]
    assert (last["new_artists"], last["new_tracks"], bool(last["is_first_month"])) == (1, 1, False)
    assert d["new_artists"].sum() == 3
    assert len(mh.discovery_monthly(plays, "UTC", year=2023)) == 3
    fl = mh.first_listens(plays, "UTC")
    assert fl["artist"].tolist() == ["C", "B", "A"]  # newest first
    assert fl.set_index("artist").loc["B", "streams"] == 1  # the 10 s play isn't a stream


def test_rediscovered(plays):
    r = mh.rediscovered(plays, "UTC")
    assert len(r) == 1
    row = r.iloc[0]
    assert (row["track"], row["artist"]) == ("a1", "A")
    assert pd.Timestamp(row["last_before"]).date() == date(2022, 1, 2)
    assert pd.Timestamp(row["rediscovered_on"]).date() == date(2023, 3, 10)
    assert row["gap_days"] == pytest.approx(432.0)
    assert row["streams_next_days"] == 2
    assert mh.rediscovered(plays, "UTC", year=2022).empty
    assert len(mh.rediscovered(plays, "UTC", gap_days=500)) == 0


def test_cohort_retention(plays):
    c = mh.cohort_retention(plays, "UTC")
    assert len(c) == 16  # 2022-01 observed for months 0..14, 2023-03 only for month 0
    jan = c[pd.to_datetime(c["cohort"]) == pd.Timestamp("2022-01-01")].set_index("months_since")
    assert jan["cohort_size"].iloc[0] == 2
    assert jan.loc[0, "retention"] == 1.0
    assert jan.loc[14, "retention"] == 0.5  # A came back, B didn't
    assert jan.loc[1:13, "active"].sum() == 0
    assert len(mh.cohort_retention(plays, "UTC", max_months=3)) == 5
    assert len(mh.cohort_retention(plays, "UTC", year=2023)) == 1
    curve = mh.retention_curve(c).set_index("months_since")
    assert curve.loc[0, ["cohorts", "artists"]].tolist() == [2, 3]
    assert curve.loc[14, "retention"] == 0.5
    assert mh.retention_curve(c.iloc[0:0]).empty


def test_diversity(plays):
    d = mh.diversity_monthly(plays, "UTC")
    assert len(d) == 2
    assert d["entropy"].tolist() == pytest.approx([mh.shannon_entropy([3, 1]), mh.shannon_entropy([2, 1])])
    assert d["effective_artists"].tolist() == pytest.approx([math.exp(h) for h in d["entropy"]])
    assert d["artists"].tolist() == [2, 2]
    assert d["evenness"].iloc[0] == pytest.approx(mh.shannon_entropy([3, 1]) / math.log(2))
    assert mh.shannon_entropy([1, 1, 1, 1]) == pytest.approx(math.log(4))
    assert mh.diversity_monthly(plays, "UTC", year=2023)["streams"].tolist() == [3]
    assert mh.shannon_entropy([]) == 0.0


def test_fixture_export(con, fixtures_dir):
    history.load(con, fixtures_dir / "history" / "extended")
    history.load(con, fixtures_dir / "history" / "account")
    db.build_marts(con)
    s = mh.skip_summary(con, "UTC").iloc[0]
    assert s["plays"] == 10 and 0 < s["skips"] < s["plays"]
    families = set(mh.skips_by_platform(con, "UTC")["platform_family"])
    assert {"ios", "android", "unknown"} <= families  # account-data rows have no platform


def _page_db(db_file):
    con = db.connect(db_file)
    _insert(con)
    con.close()


def test_page_renders_with_history(db_file):
    _page_db(db_file)
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    labels = [m.label for m in at.metric]
    for label in ("Skip rate", "Longest streak", "Current streak", "Rediscoveries"):
        assert label in labels
    # hour, platform, shuffle, sankey, shuffle trend, artist streaks, discovery, rediscovery, cohort
    # heatmap, diversity; no artist has the default 20 plays -> a friendly message instead of that chart
    assert len(at.get("plotly_chart")) == 10
    assert any("No artists with at least 20 plays" in i.value for i in at.info)
    assert [s.label for s in at.selectbox] == ["Time zone", "Year"]
    assert at.selectbox[0].value == NY
    assert "Data" in {e.label for e in at.expander}

    at.slider[0].set_value(5).run()  # artist A has 5 plays
    assert not at.exception, [e.value for e in at.exception]
    assert len(at.get("plotly_chart")) == 11
    at.radio[0].set_value("Least skipped").run()
    at.radio[1].set_value("Shannon entropy").run()
    assert not at.exception, [e.value for e in at.exception]
    at.selectbox[1].select(2022).run()
    assert not at.exception, [e.value for e in at.exception]
    assert any(m.label == "Last streak touching 2022" for m in at.metric)
    at.toggle[0].set_value(True).run()
    at.selectbox[0].select("Asia/Tokyo").run()
    assert not at.exception, [e.value for e in at.exception]


def test_page_renders_with_fixture_export(db_file, fixtures_dir):
    con = db.connect(db_file)
    history.load(con, fixtures_dir / "history" / "extended")
    history.load(con, fixtures_dir / "history" / "account")
    db.build_marts(con)
    con.close()
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
