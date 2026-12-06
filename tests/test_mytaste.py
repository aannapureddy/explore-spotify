"""My Taste × Features (page 32): marts, analytics and page on tiny hand-written fixtures (no real data).

Fixtures: 4 feature tracks (T1 has two genres), a few Top 200 rows (US + Global, 2017-01-01 .. 2021-12-31)
and hand-made plays covering every way a play can (not) be "charting".
"""

from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from explore_spotify import db
from explore_spotify.analytics import mytaste as mt
from explore_spotify.ingest import charts, tracks

PAGE = Path(__file__).parents[1] / "src" / "explore_spotify" / "app" / "pages" / "32_My_Taste.py"
T1, T2, T3, T4 = (f"TASTE{i:016d}" for i in range(1, 5))
NY = "America/New_York"

# key, ts (end, UTC), ms_played, content_type, track_id, track_name, artist_name, conn_country
PLAYS = [
    ("p1", "2020-01-05 12:00:00+00", 180_000, "track", T1, "Sunny Hit", "Pop Star", "US"),  # US chart -4 d
    ("p2", "2020-01-20 12:00:00+00", 180_000, "track", T1, "Sunny Hit", "Pop Star", "US"),  # 18 d later: no
    ("p3", "2020-06-10 12:00:00+00", 200_000, "track", T4, "Global Smash", "World Act", "GB"),  # global +5 d
    ("p4", "2020-03-12 12:00:00+00", 200_000, "track", "P" * 22, "Charts Only", "Pop Star", "US"),  # by name
    ("p5", "2020-01-05 12:30:00+00", 240_000, "track", T3, "Deep Cut", "Indie Band", "US"),  # viral50 only
    ("p6", "2020-01-06 12:00:00+00", 10_000, "track", T1, "Sunny Hit", "Pop Star", "US"),  # skip: no stream
    (
        "p7",
        "2023-07-01 12:00:00+00",
        200_000,
        "track",
        T2,
        "Rainy Ballad",
        "Sad Singer",
        "US",
    ),  # after charts
    ("p8", "2016-12-20 12:00:00+00", 180_000, "track", T1, "Sunny Hit", "Pop Star", "US"),  # before charts
    ("p9", "2020-01-07 12:00:00+00", 1_800_000, "episode", None, None, None, "US"),  # podcast: ignored
    ("p10", "2020-01-05 13:00:00+00", 120_000, "track", "X" * 22, "Unknown", "Nobody", "US"),  # unresolved
]


def _load(con, fixtures_dir, tmp_path, plays=PLAYS):
    tracks.load(con, fixtures_dir / "mytaste_features.csv")
    charts.load(con, fixtures_dir / "mytaste_charts.csv", extract_dir=tmp_path)
    _insert_plays(con, plays)


def _insert_plays(con, plays):
    con.executemany(
        """
        INSERT INTO plays (play_key, ts, ms_played, content_type, track_id, track_name, artist_name,
                           episode_name, show_name, conn_country)
        VALUES (?, ?::TIMESTAMPTZ, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                k,
                ts,
                ms,
                ct,
                tid,
                n,
                a,
                "Ep" if ct == "episode" else None,
                "Show" if ct == "episode" else None,
                c,
            )
            for k, ts, ms, ct, tid, n, a, c in plays
        ],
    )
    db.build_marts(con)


@pytest.fixture(scope="module")
def loaded(tmp_path_factory):
    """Built once per module (schema + loads + marts take seconds); tests only read from it."""
    con = db.connect(":memory:")
    db.apply_schema(con)
    _load(con, Path(__file__).parent / "fixtures", tmp_path_factory.mktemp("charts"))
    yield con
    con.close()


def _flags(con):
    return {
        r[0]: r[1:]
        for r in con.execute(
            "SELECT play_key, has_features, chart_eligible, on_local_chart, on_global_chart, on_chart "
            "FROM mytaste_plays"
        ).fetchall()
    }


# --- marts --------------------------------------------------------------------------------------------


def test_marts_registered_and_build_empty(con):
    vis = db.table_visibility(con)
    assert vis["mytaste_plays"] == "private"
    assert vis["mytaste_chart_profile"] == "public"
    assert db.row_count(con, "mytaste_plays") == 0
    assert db.row_count(con, "mytaste_chart_profile") == 0


def test_plays_mart_flags(loaded):
    f = _flags(loaded)
    assert "p9" not in f  # podcasts are not music
    assert len(f) == 9
    # has_features, chart_eligible, local, global, either
    assert f["p1"] == (True, True, True, False, True)  # chart id C1 resolves by name to T1
    assert f["p2"] == (True, True, False, False, False)  # outside the +-7 day window
    assert f["p3"] == (True, True, False, True, True)  # GB has no chart, but Global does
    assert f["p4"] == (False, True, True, False, True)  # matched by artist + title, no features
    assert f["p5"] == (True, True, False, False, False)  # viral50 does not count
    assert f["p7"][:2] == (True, False)  # 2023: outside the chart data
    assert f["p8"][:2] == (True, False)  # 2016: before the chart data
    assert f["p10"] == (False, True, False, False, False)
    genres = dict(loaded.execute("SELECT play_key, genres FROM mytaste_plays").fetchall())
    assert genres["p1"] == ["dance", "pop"] and genres["p10"] is None


def test_window_boundary(con, fixtures_dir, tmp_path):
    # US chart days 2020-01-01/02: a play starting 2020-01-09 (+7 d) counts, 2020-01-10 (+8 d) doesn't.
    plays = [
        ("a", "2020-01-09 12:03:00+00", 180_000, "track", T1, "Sunny Hit", "Pop Star", "US"),
        ("b", "2020-01-10 12:03:00+00", 180_000, "track", T1, "Sunny Hit", "Pop Star", "US"),
        ("c", "2019-12-25 12:03:00+00", 180_000, "track", T1, "Sunny Hit", "Pop Star", "US"),  # -7 d
    ]
    _load(con, fixtures_dir, tmp_path, plays)
    f = _flags(con)
    assert f["a"][4] and f["c"][4] and not f["b"][4]


def test_chart_profile_mart(loaded):
    rows = loaded.execute(
        "SELECT month, country, streams, covered_streams, valence FROM mytaste_chart_profile ORDER BY ALL"
    ).df()
    us_jan = rows[(rows["country"] == "us") & (pd.to_datetime(rows["month"]) == "2020-01-01")].iloc[0]
    assert us_jan["streams"] == 2000 and us_jan["covered_streams"] == 2000
    assert us_jan["valence"] == pytest.approx(0.9)
    us_mar = rows[(rows["country"] == "us") & (pd.to_datetime(rows["month"]) == "2020-03-01")].iloc[0]
    assert us_mar["covered_streams"] == 0 and pd.isna(us_mar["valence"])
    assert set(rows["country"]) == {"us", "global"}  # viral50 excluded


# --- analytics ----------------------------------------------------------------------------------------


def test_coverage(loaded):
    c = mt.coverage(loaded, NY).iloc[0]
    total = 180 + 180 + 200 + 200 + 240 + 10 + 200 + 180 + 120  # thousand ms, music only
    assert c["minutes"] == pytest.approx(total / 60)
    assert c["feature_share"] == pytest.approx((total - 200 - 120) / total)
    assert c["eligible_streams"] == 6  # p1-p5, p10 (p6 is a skip, p7/p8 outside 2017-2021)
    assert c["mainstream"] == pytest.approx(3 / 6)
    assert c["eligible_share"] == pytest.approx(6 / 8)
    one_year = mt.coverage(loaded, NY, (2023, 2023)).iloc[0]
    assert one_year["streams"] == 1 and pd.isna(one_year["mainstream"])


def test_monthly_mood(loaded):
    m = mt.monthly_mood(loaded, NY, (2020, 2020)).set_index("month")
    jan = m.loc[pd.Timestamp("2020-01-01")]
    t1 = 3 + 3 + 10 / 60  # minutes of T1 in Jan (p1, p2, p6)
    assert jan["valence"] == pytest.approx((0.9 * t1 + 0.5 * 4) / (t1 + 4))
    assert jan["energy"] == pytest.approx((0.8 * t1 + 0.6 * 4) / (t1 + 4))
    assert jan["coverage"] == pytest.approx((t1 + 4) / (t1 + 4 + 2))
    assert pd.Timestamp("2020-03-01") not in m.index  # only an unresolved play that month


def test_seasonal_mood(loaded):
    north = mt.seasonal_mood(loaded, NY)
    keyed = {(r.season_year, r.season): r for r in north.itertuples()}
    assert (2016, "Winter") in keyed  # Dec 2016
    assert (2019, "Winter") in keyed  # Jan 2020 belongs to winter 2019/20
    assert (2020, "Summer") in keyed and (2023, "Summer") in keyed
    south = mt.seasonal_mood(loaded, NY, southern=True)
    assert {(r.season_year, r.season) for r in south.itertuples()} >= {(2016, "Summer"), (2020, "Winter")}
    assert mt.is_southern("au") and not mt.is_southern("US") and not mt.is_southern(None)


def test_genre_monthly(loaded):
    g = mt.genre_monthly(loaded, NY, top_n=2)
    # T1 (dance + pop) is split evenly; ties broken by name, so dance=1, pop=2, the rest is Other.
    assert g[g["genre"] != mt.OTHER].drop_duplicates("genre")[["genre", "genre_rank"]].values.tolist() == [
        ["dance", 1],
        ["pop", 2],
    ]
    jan = g[pd.to_datetime(g["month"]) == "2020-01-01"].set_index("genre")
    assert jan["share"].sum() == pytest.approx(1.0)
    t1 = 3 + 3 + 10 / 60
    assert jan.loc["dance", "minutes"] == pytest.approx(t1 / 2)
    assert jan.loc[mt.OTHER, "minutes"] == pytest.approx(4)  # Deep Cut (indie)
    # top genres ignore the year filter, so colours are stable
    assert set(mt.genre_monthly(loaded, NY, (2023, 2023), top_n=2)["genre"]) == {mt.OTHER}
    grid = mt.complete_genre_grid(g)
    assert len(grid) == grid["month"].nunique() * grid["genre"].nunique()


def test_mainstream_monthly_and_artists(loaded):
    m = mt.mainstream_monthly(loaded, NY).set_index("month")
    jan = m.loc[pd.Timestamp("2020-01-01")]
    assert jan["streams"] == 4  # p1, p2, p5, p10
    assert jan["mainstream"] == pytest.approx(0.25) and jan["local_share"] == pytest.approx(0.25)
    assert m.loc[pd.Timestamp("2020-06-01"), "global_share"] == 1.0
    assert pd.Timestamp("2023-07-01") not in m.index

    a = mt.artist_mainstream(loaded, NY, min_streams=1).set_index("artist")
    assert a.loc["Pop Star", "streams"] == 3 and a.loc["Pop Star", "mainstream"] == pytest.approx(2 / 3)
    assert a.loc["Pop Star", "charting_songs"] == 2  # Sunny Hit + Charts Only
    main, niche = mt.most_mainstream_and_niche(a.reset_index(), 2)
    assert main["artist"].tolist() == ["World Act", "Pop Star"]
    assert niche["artist"].tolist() == ["Indie Band", "Nobody"]
    assert mt.artist_mainstream(loaded, NY, min_streams=3)["artist"].tolist() == ["Pop Star"]


def test_profiles(loaded):
    mine = mt.profile(loaded, NY, (2020, 2020))
    t1, t3, t4 = 3 + 3 + 10 / 60, 4, 200 / 60
    assert mine["valence"].iloc[0] == pytest.approx((0.9 * t1 + 0.5 * t3 + 0.6 * t4) / (t1 + t3 + t4))
    # Global chart over the months you listened with features: only June 2020 has a covered Global row.
    g = mt.chart_profile(loaded, NY, (2020, 2020)).iloc[0]
    assert g["months"] == 1 and g["valence"] == pytest.approx(0.6)
    us = mt.chart_profile(loaded, NY, (2020, 2020), "us").iloc[0]
    assert us["months"] == 1 and us["valence"] == pytest.approx(0.9)  # Jan 2020 (March is uncovered)
    none = mt.chart_profile(loaded, NY, (2023, 2023)).iloc[0]
    assert none["months"] == 0 and pd.isna(none["valence"])

    long = mt.profile_long(mine, pd.DataFrame([g]), "Global Top 200")
    assert long["feature"].tolist() == list(mt.PROFILE_FEATURES)
    assert long.set_index("feature").loc["valence", "Global Top 200"] == pytest.approx(0.6)


def test_closest_genres(loaded):
    t1 = {  # exactly T1's features: its two genres (dance, pop) are at distance 0
        "danceability": 0.7,
        "energy": 0.8,
        "valence": 0.9,
        "acousticness": 0.1,
        "instrumentalness": 0.0,
        "speechiness": 0.05,
        "liveness": 0.1,
    }
    happy = pd.DataFrame([t1])
    close = mt.closest_genres(loaded, happy, 3)
    assert close["genre"].tolist()[:2] == ["dance", "pop"]
    assert close["distance"].iloc[0] == pytest.approx(0.0, abs=1e-9)
    assert close["distance"].iloc[2] > 0
    assert mt.closest_genres(loaded, happy.assign(valence=None), 2).empty
    with pytest.raises(ValueError):
        mt.genre_fingerprint_query(["valence; DROP TABLE plays"])


def test_quadrants():
    assert mt.mood_quadrant(0.8, 0.8) == "Happy / energetic"
    assert mt.mood_quadrant(0.2, 0.8) == "Tense / angry"
    assert mt.mood_quadrant(0.2, 0.2) == "Sad / low"
    assert mt.mood_quadrant(0.8, 0.2) == "Calm / content"


# --- page ---------------------------------------------------------------------------------------------


def test_page_renders_with_data(db_file, fixtures_dir, tmp_path):
    con = db.connect(db_file)
    _load(con, fixtures_dir, tmp_path)
    con.close()
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    labels = [m.label for m in at.metric]
    assert labels == ["Feature coverage", "Songs with features", "Mainstream score", "Streams in chart era"]
    assert at.metric[2].value == "50%"
    assert len(at.tabs) == 4
    assert len(at.get("plotly_chart")) == 6  # mood x3, genres, mainstream, radar
    assert any("2017" in i.value and "2021" in i.value for i in at.info)  # chart-era note
    assert any("lower the minimum" in i.value for i in at.info)  # no artist has 20 streams

    at.slider[0].set_value(1).run()  # artists with >= 1 stream: + most mainstream / most niche bars
    assert not at.exception, [e.value for e in at.exception]
    assert len(at.get("plotly_chart")) == 8

    # a period without chart data still renders (radar falls back to the whole chart period)
    at.sidebar.select_slider[0].set_value((2023, 2023)).run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("No streams in 2023" in i.value for i in at.info)


def test_page_without_features_or_charts(db_file):
    con = db.connect(db_file)
    _insert_plays(con, [p for p in PLAYS if p[0] in {"p1", "p10"}])
    con.close()
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.metric[0].value == "0%"
    assert at.warning  # explicit low-coverage warning
