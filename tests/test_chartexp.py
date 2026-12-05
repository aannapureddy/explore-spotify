"""Chart Explorer (issue #11): marts, search, KPIs, trajectories, weekly bump chart and the page."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from explore_spotify import db
from explore_spotify.analytics import chartexp as ce
from explore_spotify.ingest import charts
from explore_spotify.viz import theme

PAGE = Path(__file__).parents[1] / "src" / "explore_spotify" / "app" / "pages" / "10_Chart_Explorer.py"
A, B, C, D = (f"0ceTrack{x}0000000000000" for x in "ABCD")
MARTS = ("chartexp_track_summary", "chartexp_artist_summary", "chartexp_weekly_top")


@pytest.fixture
def loaded(con, fixtures_dir):
    charts.load(con, fixtures_dir / "chartexp_charts.csv")
    db.build_marts(con)
    return con


def test_marts_build_on_empty_db_and_are_public(con):
    vis = db.table_visibility(con)
    for t in MARTS:
        assert db.table_exists(con, t)
        assert db.row_count(con, t) == 0
        assert vis[t] == "public"


def test_track_summary(loaded):
    row = loaded.execute(
        "SELECT * FROM chartexp_track_summary WHERE chart = 'top200' AND track_id = ?", [A]
    ).df()
    r = row.iloc[0]
    assert r["name"] == "Blinding Lights" and r["artists"] == "The Weeknd"
    assert (r["peak_position"], r["global_peak"], r["days_on_chart"], r["countries"]) == (1, 1, 4, 1)
    assert (r["streams_global"], r["streams_countries"]) == (7_500_000, 900_000)
    assert r["first_date"] == pd.Timestamp("2020-01-06") and r["last_date"] == pd.Timestamp("2020-01-27")
    b = loaded.execute(
        "SELECT artists, countries, streams_countries FROM chartexp_track_summary "
        "WHERE chart = 'top200' AND track_id = ?",
        [B],
    ).fetchone()
    assert b[0] == "Dua Lipa, DaBaby" and b[1] == 0 and b[2] is None
    viral = loaded.execute(
        "SELECT track_id, streams_global FROM chartexp_track_summary WHERE chart = 'viral50' ORDER BY 1"
    ).fetchall()
    assert viral == [(A, None), (D, None)]


def test_weekly_top_ranks_by_mean_position_with_off_chart_penalty(loaded):
    df = loaded.execute(
        "SELECT week, weekly_rank, track_id, avg_position, days_on, week_days FROM chartexp_weekly_top "
        "WHERE chart = 'top200' AND country = 'global' ORDER BY week, weekly_rank"
    ).df()
    by_week = {str(w.date()): g["track_id"].tolist() for w, g in df.groupby("week")}
    assert by_week == {"2020-01-06": [A, B, C], "2020-01-13": [B, D, A], "2020-01-27": [A, B]}
    a13 = df[(df["week"] == pd.Timestamp("2020-01-13")) & (df["track_id"] == A)].iloc[0]
    assert a13["avg_position"] == pytest.approx((2 + 201) / 2)
    assert (a13["days_on"], a13["week_days"]) == (1, 2)


@pytest.mark.parametrize(
    ("query", "first"),
    [
        ("Blinding Lights", A),
        ("blindng lights", A),  # typo -> Jaro-Winkler
        ("weeknd", A),  # artist word
        ("dababy levitating", B),  # all words, any order, featured artist
        ("DESPACITO", C),
        ("", B),  # empty query: most streamed first
    ],
)
def test_search_tracks(loaded, query, first):
    df = ce.search_tracks(loaded, query, "top200")
    assert df.iloc[0]["track_id"] == first


def test_search_tracks_empty_lists_by_streams_and_nonsense_finds_nothing(loaded):
    assert ce.search_tracks(loaded, "", "top200")["track_id"].tolist() == [B, A, C, D]
    assert ce.search_tracks(loaded, "zzzz qqqq", "top200").empty
    assert ce.search_tracks(loaded, "", "viral50")["track_id"].tolist() == [A, D]


def test_search_artists_and_artist_tracks(loaded):
    df = ce.search_artists(loaded, "fonsi", "top200")
    assert df.iloc[0]["name"] == "Luis Fonsi"
    assert df.iloc[0]["tracks"] == 1 and df.iloc[0]["countries"] == 2
    assert ce.search_artists(loaded, "daddy yanke", "top200").iloc[0]["name"] == "Daddy Yankee"
    tracks = ce.artist_tracks(loaded, df.iloc[0]["artist_id"], "top200")
    assert tracks["track_id"].tolist() == [C]
    label = ce.track_label(ce.search_tracks(loaded, "levitating", "top200").iloc[0])
    assert label == "Levitating (feat. DaBaby) — Dua Lipa, DaBaby · peak #1 · 5 days from 2020-01"
    assert ce.track_label({"name": "X", "artists": None}) == "X — ?"


def test_kpis(loaded):
    k = ce.kpis(loaded, [A], "top200")
    assert k["peak_position"] == 1 and k["global_peak"] == 1
    assert (k["days_on_chart"], k["weeks_on_chart"], k["countries"]) == (4, 3, 1)
    assert k["total_streams"] == 7_500_000  # Global only: country charts are already inside it
    both = ce.kpis(loaded, [A, C], "top200")
    assert (both["countries"], both["total_streams"], both["days_on_chart"]) == (2, 10_900_000, 4)
    viral = ce.kpis(loaded, [A], "viral50")
    assert viral["peak_position"] == 2 and viral["total_streams"] is None
    assert ce.kpis(loaded, ["nope"], "top200")["peak_position"] is None


def test_track_countries_and_defaults(loaded):
    pc = ce.track_countries(loaded, [C], "top200")
    assert pc["country"].tolist() == ["global", "us", "br"]
    assert pc.iloc[1]["country_name"] == "United States"
    assert ce.default_countries(pc, n_top=1) == ["global", "us"]
    assert ce.default_countries(pc.iloc[0:0]) == []


def test_trajectory_daily_and_weekly(loaded):
    daily = ce.trajectory(loaded, [A], ["global", "us"], "top200", "D")
    g = daily[daily["country"] == "global"]
    assert g["position"].tolist() == [1, 1, 2, 1]
    weekly = ce.trajectory(loaded, [A], ["global"], "top200", "W")
    assert weekly["date"].dt.strftime("%Y-%m-%d").tolist() == ["2020-01-06", "2020-01-13", "2020-01-27"]
    assert weekly["position"].tolist() == [1.0, 2.0, 1.0]
    assert weekly["days_on"].tolist() == [2, 1, 1]
    with pytest.raises(ValueError):
        ce.trajectory_sql([A], ["global"], "top200", "M")


def test_add_gaps_breaks_lines_when_off_chart(loaded):
    daily = ce.trajectory(loaded, [A], ["global"], "top200", "D")
    gapped = ce.add_gaps(daily, "D", by=["track_id", "country"])
    nan_dates = gapped.loc[gapped["position"].isna(), "date"].dt.strftime("%Y-%m-%d").tolist()
    assert nan_dates == ["2020-01-08", "2020-01-14"]
    weekly = ce.trajectory(loaded, [A], ["global"], "top200", "W")
    wg = ce.add_gaps(weekly, "W", by=["track_id", "country"])
    assert wg["position"].isna().sum() == 1


@pytest.mark.parametrize("freq", ["D", "W"])
def test_trajectory_figure_viral50_with_gaps(loaded, freq):
    df = ce.trajectory(loaded, [A], ["global"], "viral50", freq)
    assert df["streams"].isna().all() and len(df) == 2
    fig = ce.trajectory_figure(df, [A], ["global"], "viral50", freq)
    assert len(fig.data) == 1 and pd.isna(fig.data[0].y).sum() == 1
    assert "Streams" not in fig.data[0].hovertemplate


def test_trajectory_figure(loaded):
    df = ce.trajectory(loaded, [A, C], ["global", "us"], "top200", "D")
    fig = ce.trajectory_figure(df, [A, C], ["global", "us"], "top200", "D")
    names = [t.name for t in fig.data]
    assert names == [
        "Blinding Lights · Global",
        "Blinding Lights · United States",
        "Despacito · Global",
        "Despacito · United States",
    ]
    assert [t.line.color for t in fig.data] == theme.CATEGORICAL[:4]
    assert fig.layout.yaxis.range[0] > fig.layout.yaxis.range[1]  # #1 on top
    # One track -> series are named by country.
    one = ce.trajectory_figure(df[df["track_id"] == A], [A], ["global", "us"], "top200", "W")
    assert [t.name for t in one.data] == ["Global", "United States"]
    assert ce.trajectory_figure(df.iloc[0:0], [A], ["global"], "top200").data == ()


def test_series_keys_cap_and_unique_names():
    keys, dropped = ce.series_keys(list("abc"), list("wxy"))
    assert len(keys) == 8 and dropped == 1 and keys[0] == ("a", "w")
    assert ce.unique_names({"id1xxx": "Song", "id2yyy": "Song", "id3": "Other"}) == {
        "id1xxx": "Song (id1xx)",
        "id2yyy": "Song (id2yy)",
        "id3": "Other",
    }


def test_bump_figure_and_window(loaded):
    df = ce.weekly_top(loaded, "global", "top200", date(2020, 1, 8), date(2020, 1, 31), top_n=10)
    # The start date is snapped to its ISO week, so the week of Jan 6 is included.
    assert sorted(df["week"].dt.strftime("%Y-%m-%d").unique()) == ["2020-01-06", "2020-01-13", "2020-01-27"]
    assert ce.bump_order(df) == [A, B, D, C]
    assert ce.bump_order(df, highlight=[C, "absent"]) == [C, A, B, D]
    fig = ce.bump_figure(df, "top200", "Global", top_n=10, highlight=[D])
    colored = {t.name: t.line.color for t in fig.data if t.name != "Other tracks"}
    assert colored["Dance Monkey"] == theme.CATEGORICAL[0]  # highlighted track takes the first colour
    assert len(fig.layout.annotations) == 4
    assert fig.layout.yaxis.range[0] > fig.layout.yaxis.range[1]
    top2 = ce.weekly_top(loaded, "global", "top200", date(2020, 1, 1), date(2020, 1, 31), top_n=2)
    assert top2.groupby("week")["weekly_rank"].max().max() == 2
    assert ce.bump_figure(top2.iloc[0:0], "top200", "Global").data == ()

    first, last = date(2018, 1, 1), date(2020, 12, 28)
    assert ce.default_window(first, last) == (date(2020, 7, 6), last)  # 26 weekly points
    start, end = ce.default_window(first, last, peak_week=date(2018, 1, 8))
    assert start == first and (end - start).days == 25 * 7
    start, end = ce.default_window(first, last, peak_week=date(2019, 6, 3))
    assert start < date(2019, 6, 3) < end


def test_week_range_and_peak_week(loaded):
    ranges = loaded.execute(*ce.week_range_sql("top200")).df()
    assert ranges.iloc[0]["country"] == "global"
    pk = loaded.execute(*ce.peak_week_sql([D], "global", "top200")).df()
    assert pk.iloc[0]["weekly_rank"] == 2 and str(pk.iloc[0]["week"].date()) == "2020-01-13"


# ------------------------------------------------------------------------------------------- page


@pytest.fixture
def page_db(db_file, fixtures_dir):
    con = db.connect(db_file)
    charts.load(con, fixtures_dir / "chartexp_charts.csv")
    db.build_marts(con)
    con.close()
    return db_file


def _app() -> AppTest:
    return AppTest.from_file(str(PAGE), default_timeout=60)


def test_page_renders_with_fixture_data(page_db):
    at = _app().run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.multiselect(key="ce_tracks").value == [B]  # most-streamed track selected by default
    assert [m.label for m in at.metric] == [
        "Peak position",
        "Days on chart",
        "Weeks on chart",
        "Countries",
        "Total streams",
    ]
    assert at.metric[0].value == "#1"
    assert len(at.get("plotly_chart")) == 2  # trajectory + bump chart
    assert any("Weekly rank" in c.value for c in at.caption)


def test_page_search_select_and_chart_toggle(page_db):
    at = _app().run()
    at.text_input(key="ce_query").input("blindng lights").run()
    assert not at.exception, [e.value for e in at.exception]
    at.multiselect(key="ce_tracks").set_value([B, A]).run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.multiselect(key="ce_tracks").value == [B, A]
    at.radio(key="ce_freq").set_value("W").run()
    assert not at.exception, [e.value for e in at.exception]
    at.radio(key="ce_chart").set_value("viral50").run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.metric[-1].value == "n/a"


def test_page_artist_mode(page_db):
    at = _app().run()
    at.radio(key="ce_mode").set_value("Artists").run()
    at.text_input(key="ce_query").input("fonsi").run()
    assert not at.exception, [e.value for e in at.exception]
    at.multiselect(key="ce_tracks").set_value([C]).run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.metric[3].value == "2"  # Despacito charted in 2 countries
