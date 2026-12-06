"""Seasonality (page 15): marts, detection, helpers, figures and the page itself on a tiny fixture.

tests/fixtures/seasonality_patterns.csv describes daily Top 200 rows as date ranges (2018-2019):
* XMAS   "Jingle Test": every December in us + gb (1000/day), a small 2019 January tail in us.
* HIT    "Evergreen":   year-round in us (500; 2018-03-15 missing entirely), gb (1500), global
                        (500, Fridays 700 -> the day-of-week effect).
* SUMMER "Sunny Days":  every July in us (800/day).
* AUTUMN "Falling Leaves": Oct-Dec 2018 (600/day) then a January 2019 tail (300/day) - its January
                        "peak" is not a re-entry, so it must not count as seasonal.
"""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from explore_spotify import db
from explore_spotify.analytics import seasonality as sz

T = "0cccccccccccccccccccc"
XMAS, HIT, SUMMER, AUTUMN = (T + str(i) for i in (1, 2, 3, 4))
LOW = sz.Thresholds(min_peak=1000)  # fixture streams are tiny
PAGE = Path(__file__).parents[1] / "src" / "explore_spotify" / "app" / "pages" / "15_Seasonality.py"


def load_patterns(con, path: Path) -> None:
    spec = pd.read_csv(path, dtype={"track_id": str})
    rows = []
    for r in spec.itertuples():
        for d in pd.date_range(r.start, r.end, freq="D"):
            friday = d.weekday() == 4 and not pd.isna(r.friday_streams)
            streams = int(r.friday_streams) if friday else int(r.streams)
            rows.append((d.date(), r.country, "top200", r.position, r.track_id, streams, "SAME_POSITION"))
    df = pd.DataFrame(  # noqa: F841 (read by DuckDB replacement scan)
        rows, columns=["chart_date", "country", "chart", "position", "track_id", "streams", "trend"]
    )
    con.execute("INSERT INTO chart_entries SELECT * FROM df")
    track_df = spec.drop_duplicates("track_id")[["track_id", "name", "artist"]]  # noqa: F841
    con.execute(
        "INSERT OR REPLACE INTO tracks (track_id, name, primary_artist_name, source) "
        "SELECT track_id, name, artist, 'test' FROM track_df"
    )


@pytest.fixture
def scon(con, fixtures_dir):
    load_patterns(con, fixtures_dir / "seasonality_patterns.csv")
    db.build_marts(con)
    return con


def test_marts_registered_public_and_build_empty(con):
    vis = db.table_visibility(con)
    for t in ("seasonality_daily", "seasonality_track_year", "seasonality_december_tracks"):
        assert vis[t] == "public"
        assert db.row_count(con, t) == 0
    assert sz.seasonal_tracks(con).empty
    assert sz.christmas_index(con).empty
    assert sz.dow_effect(con).empty


def test_daily_mart(scon):
    us = sz.daily(scon, "us")
    us["chart_date"] = pd.to_datetime(us["chart_date"])
    assert len(us) == 730 - 1  # 2018-03-15 missing
    assert pd.Timestamp("2018-03-15") not in set(us["chart_date"])
    row = us[us["chart_date"] == "2018-12-24"].iloc[0]
    assert row.total_streams == 1000 + 500 + 600 and row.n_tracks == 3
    assert (row.year, row.month, row.iso_dow) == (2018, 12, 1)  # Monday
    names = scon.execute("SELECT DISTINCT country_name FROM seasonality_daily ORDER BY 1").fetchall()
    assert [n for (n,) in names] == ["Global", "United Kingdom", "United States"]


def test_track_year_mart(scon):
    ty = scon.execute("SELECT * FROM seasonality_track_year ORDER BY track_id, year").df()
    x19 = ty[(ty.track_id == XMAS) & (ty.year == 2019)].iloc[0]
    assert x19.peak_month == 12
    assert x19.peak_streams == 2 * 31 * 1000  # us + gb, global excluded
    assert x19.year_streams == 62000 + 500  # + January tail
    assert x19.median_other == 0
    assert x19.peak_share == pytest.approx(62000 / 62500)
    assert x19.pre_peak_streams == 0
    assert x19.peak_countries == 2
    hit = ty[(ty.track_id == HIT) & (ty.year == 2018)].iloc[0]
    assert hit.peak_month == 1  # 31-day months tie -> earliest
    assert hit.peak_share < 0.1
    a18 = ty[(ty.track_id == AUTUMN) & (ty.year == 2018)].iloc[0]
    assert a18.peak_month == 10 and a18.peak_streams == 31 * 600
    a19 = ty[(ty.track_id == AUTUMN) & (ty.year == 2019)].iloc[0]
    assert a19.peak_month == 1 and a19.peak_share == 1
    assert a19.pre_peak_streams == 30 * 600  # November 2018: the January peak is a tail, not a re-entry


def test_seasonal_detection(scon):
    st_ = sz.seasonal_tracks(scon, LOW)
    assert set(st_.track_id) == {XMAS, SUMMER}
    x = st_.set_index("track_id").loc[XMAS]
    assert bool(x.is_holiday) and x.peak_month == 12 and x.years == 2
    assert list(x.year_list) == [2018, 2019]
    assert x.track_name == "Jingle Test" and x.artist_name == "Santa Band"
    s = st_.set_index("track_id").loc[SUMMER]
    assert not s.is_holiday and s.peak_month == 7
    # one year is enough -> AUTUMN still excluded (its January 2019 peak follows a November run)
    one = sz.seasonal_tracks(scon, sz.Thresholds(min_peak=1000, min_years=1))
    assert AUTUMN not in set(one.track_id) and HIT not in set(one.track_id)
    # defaults (1M streams) filter the tiny fixture out; 3 years required -> nothing
    assert sz.seasonal_tracks(scon).empty
    assert sz.seasonal_tracks(scon, sz.Thresholds(min_peak=1000, min_years=3)).empty


def test_christmas_index(scon):
    ci = sz.christmas_index(scon, LOW).set_index(["country", "year"])
    assert ci.loc[("us", 2018), "christmas_index"] == pytest.approx(1000 / 2100)
    assert ci.loc[("us", 2019), "christmas_index"] == pytest.approx(1000 / 1500)
    assert ci.loc[("gb", 2018), "christmas_index"] == pytest.approx(1000 / 2500)
    assert ci.loc[("global", 2019), "christmas_index"] == 0
    assert ci.loc[("us", 2018), "dec_days"] == 31
    assert ci.loc[("us", 2018), "top_holiday_track"] == "Jingle Test"
    assert ci.loc[("gb", 2019), "iso3"] == "GBR"
    hd = scon.execute(*sz.holiday_december_sql("us", 5, LOW)).df()
    assert list(hd.year) == [2018, 2019]
    assert (hd.streams_per_day == 1000).all()


def test_dow_effect(scon):
    dow = sz.dow_effect(scon, 2018, 2019)
    g = dow[dow.country == "global"].set_index("iso_dow")
    week_mean = (6 * 500 + 700) / 7
    assert g.loc[5, "rel_to_week"] == pytest.approx(700 / week_mean - 1)
    assert g.loc[1, "rel_to_week"] == pytest.approx(500 / week_mean - 1)
    # only complete ISO weeks: 2018-01-01 is a Monday, the week of 2019-12-30 is cut off
    assert g.loc[1, "weeks"] == 104
    us = dow[dow.country == "us"].set_index("iso_dow")
    assert us.loc[4, "weeks"] < g.loc[4, "weeks"]  # the week with the missing day is dropped
    m = sz.dow_matrix(dow)
    assert list(m.columns) == sz.WEEKDAYS
    assert m.loc["Global", "Fri"] == pytest.approx(700 / week_mean - 1)
    fig = sz.dow_figure(m, title="dow")
    assert fig.data[0].zmid == 0 and fig.data[0].colorscale[0][1] == sz.theme.DIVERGING[0]


def test_calendar_grid_and_figure(scon):
    us = sz.daily(scon, "us")
    g = sz.calendar_grid(us, 2018)
    assert g["z"].shape == (7, 53)
    assert g["z"][0, 0] == 500  # Mon 1 Jan 2018
    # Thu 15 Mar 2018 (day 74) is missing: inside the year but no value
    assert np.isnan(g["z"][3, 10]) and g["in_year"][3, 10] == 1
    assert "no chart data" in g["text"][3, 10]
    fig = sz.calendar_figure(us, title="cal")
    assert len(fig.data) == 4  # grey background + values per year
    assert fig.data[0].colorscale[0][1] == sz.MISSING_COLOR
    assert fig.layout.coloraxis.colorscale[0][1] == sz.theme.SEQUENTIAL[0]
    assert sz.month_ticks(2018)[0][:2] == [0, 4]


def test_align_and_curves(scon):
    df = pd.DataFrame({"chart_date": pd.to_datetime(["2019-12-24", "2020-01-03", "2019-07-01"])})
    a = sz.align_to_season(df, 12)
    assert list(a.season) == [2019, 2019, 2019]
    assert list(a.ref_date) == [
        pd.Timestamp("2000-12-24"),
        pd.Timestamp("2001-01-03"),
        pd.Timestamp("2000-07-01"),
    ]
    b = sz.align_to_season(pd.DataFrame({"chart_date": pd.to_datetime(["2019-12-30", "2020-02-29"])}), 1)
    assert list(b.season) == [2020, 2020]
    assert list(b.ref_date) == [pd.Timestamp("1999-12-30"), pd.Timestamp("2000-02-29")]

    td = sz.track_daily(scon, XMAS, "us")
    curves = sz.season_curves(td, 12, "position")
    assert set(curves.season) == {2018, 2019}
    assert curves["position"].isna().any()  # off-chart days are NaN so lines break
    fig = sz.season_curves_figure(curves, 12, "position", title="x")
    assert len(fig.data) == 2 and fig.layout.yaxis.range == (200.5, 0.5)
    assert [t.name for t in fig.data] == ["2018", "2019"]


def test_yoy_and_profile(scon):
    gb = sz.daily(scon, "gb")
    frame = sz.yoy_frame(gb, [2019])
    assert set(frame.year) == {2019} and len(frame) == 365
    assert frame["ref_date"].min() == pd.Timestamp("2000-01-01")
    assert frame.loc[frame.chart_date == "2019-06-15", "rolling"].iloc[0] == 1500
    fig = sz.yoy_figure(sz.yoy_frame(gb, [2018, 2019]))
    assert [t.name for t in fig.data] == ["2018", "2019"]
    assert fig.data[0].line.color == sz.theme.CATEGORICAL[0]
    prof = sz.monthly_profile(sz.daily(scon, "global"), trend_days=28)
    assert list(prof.month) == list(range(1, 13))
    assert prof.seasonal.abs().max() < 0.05
    assert sz.monthly_profile(gb.iloc[0:0]).empty


def test_other_figures(scon):
    ci = sz.christmas_index(scon, LOW)
    fig = sz.christmas_map_figure(ci[ci.year == 2018], title="map")
    assert set(fig.data[0].locations) == {"USA", "GBR"}  # global has no iso3
    hd = scon.execute(*sz.holiday_december_sql("us", 5, LOW)).df()
    assert sz.holiday_heatmap_figure(hd).data[0].y == ("Jingle Test – Santa Band",)
    pm = sz.peak_month_figure(sz.seasonal_tracks(scon, LOW))
    assert list(pm.data[0].y) == [0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
    assert sz.year_colors([2019, 2018]) == {2018: sz.theme.CATEGORICAL[0], 2019: sz.theme.CATEGORICAL[1]}
    assert sz.track_label({"track_name": "A", "artist_name": None}) == "A"


def test_page_renders_with_fixture(db_file, fixtures_dir):
    con = db.connect(db_file)
    load_patterns(con, fixtures_dir / "seasonality_patterns.csv")
    db.build_marts(con)
    con.close()

    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.sidebar.selectbox(key="sz_country").value == "global"
    assert [m.label for m in at.metric][:2] == ["Chart days", "Missing days in span"]
    assert len(at.get("plotly_chart")) >= 5
    # defaults find no holiday tracks in the tiny fixture -> friendly message
    assert any("No holiday tracks" in i.value for i in at.info)

    at.sidebar.select_slider(key="sz_min_peak").set_value(10_000).run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.selectbox(key="sz_hol_track").value == XMAS
    assert at.selectbox(key="sz_other_track").value == SUMMER

    at.sidebar.selectbox(key="sz_country").set_value("us").run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.metric[1].value == "1"  # 2018-03-15
    at.radio(key="sz_hol_metric").set_value("position").run()
    assert not at.exception, [e.value for e in at.exception]
    at.multiselect(key="sz_yoy_years").set_value([2019]).run()
    assert not at.exception, [e.value for e in at.exception]
