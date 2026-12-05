"""World Map (page 11): marts, analytics helpers, figures and the page itself on a tiny fixture.

Fixture (tests/fixtures/worldmap_charts.csv), ISO weeks 2020-W02 (Jan 6-7), W03 (Jan 13), W04 (Jan 20):
* US W02: Alpha 200, Gamma 210, Beta 100 -> #1 Gamma (though Alpha was daily #1 on Jan 6), top artist
  Star One (Alpha + Beta = 300); Gamma is not on the Global chart -> local share 210/510.
* GB has no W03 chart, Luxembourg has Alpha at #1 for 3 consecutive weeks, Brazil only W02.
"""

from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from explore_spotify import db
from explore_spotify.analytics import worldmap as wm
from explore_spotify.ingest import charts
from explore_spotify.viz import theme

T = "0bbbbbbbbbbbbbbbbbbbb"
ALPHA, BETA, GAMMA, DELTA = (T + str(i) for i in (1, 2, 3, 4))
W2, W3, W4 = date(2020, 1, 6), date(2020, 1, 13), date(2020, 1, 20)
PAGE = Path(__file__).parents[1] / "src" / "explore_spotify" / "app" / "pages" / "11_World_Map.py"


@pytest.fixture
def wcon(con, fixtures_dir, tmp_path):
    charts.load(con, fixtures_dir / "worldmap_charts.csv", extract_dir=tmp_path)
    db.build_marts(con)
    return con


def _row(con, country, week):
    df = con.execute("SELECT * FROM worldmap_weekly WHERE country = ? AND week = ?", [country, week]).df()
    assert len(df) == 1
    return df.iloc[0]


def test_marts_registered_public_and_build_empty(con):
    vis = db.table_visibility(con)
    assert vis["worldmap_weekly"] == "public"
    assert vis["worldmap_no1_runs"] == "public"
    assert db.row_count(con, "worldmap_weekly") == 0
    assert db.row_count(con, "worldmap_no1_runs") == 0


def test_weekly_mart_values(wcon):
    us = _row(wcon, "us", W2)
    assert us.iso_week == "2020-W02"
    assert (us.iso3, us.country_name, us.region) == ("USA", "United States", "North America")
    assert us.days == 2
    assert us.total_streams == 510
    assert us.streams_per_day == 255
    assert (us.top_track_id, us.top_track_name, us.top_track_artist) == (GAMMA, "Gamma", "Local Hero")
    assert us.top_track_streams == 210
    assert us.top_track_share == pytest.approx(210 / 510)
    assert us.top_track_days_at_1 == 1
    assert (us.top_artist_id, us.top_artist_name, us.top_artist_streams) == ("name:star one", "Star One", 300)
    assert us.top_artist_share == pytest.approx(300 / 510)
    assert us.local_share == pytest.approx(210 / 510)
    # viral50 rows are ignored; global keeps no iso3 and no local share
    g = _row(wcon, "global", W4)
    assert g.top_track_id == DELTA and pd.isna(g.iso3) and pd.isna(g.local_share)
    assert _row(wcon, "gb", W2).local_share == 0
    counts = dict(wcon.execute("SELECT week, count(*) FROM worldmap_weekly GROUP BY 1").fetchall())
    assert counts == {W2: 5, W3: 3, W4: 4}


def test_runs_mart(wcon):
    runs = wcon.execute(
        "SELECT country, track_id, start_week, end_week, weeks FROM worldmap_no1_runs ORDER BY ALL"
    ).fetchall()
    assert runs == [
        ("br", GAMMA, W2, W2, 1),
        ("gb", ALPHA, W2, W2, 1),
        ("gb", DELTA, W4, W4, 1),  # the missing W03 chart does not merge or extend runs
        ("global", ALPHA, W2, W3, 2),
        ("global", DELTA, W4, W4, 1),
        ("lu", ALPHA, W2, W4, 3),
        ("us", ALPHA, W3, W4, 2),
        ("us", GAMMA, W2, W2, 1),
    ]


def test_weeks_and_defaults(wcon):
    weeks = wm.available_weeks(wcon)
    assert list(weeks["iso_week"]) == ["2020-W02", "2020-W03", "2020-W04"]
    assert list(weeks["countries"]) == [4, 2, 3]
    assert wm.default_week(weeks) == W4
    assert wm.default_week(weeks.iloc[0:0]) is None
    assert wm.week_start("2020-01-09") == W2
    assert wm.subsample_weeks([1, 2, 3, 4, 5, 6], 4) == [1, 5, 6]
    assert wm.subsample_weeks([1, 2, 3, 4, 5], 4) == [1, 5]
    assert wm.subsample_weeks([1, 2, 3], 1) == [1, 2, 3]


def test_week_map_and_categories(wcon):
    df = wm.week_map(wcon, "2020-01-08")  # any day of the week works
    assert sorted(df["country"]) == ["br", "gb", "lu", "us"]  # 'global' is not mappable
    cats = wm.rank_categories(df, "track")
    # Gamma and Alpha are #1 in two countries each; Gamma wins on streams (280 vs 105).
    assert list(cats["key"]) == [GAMMA, ALPHA]
    assert list(cats["countries"]) == [2, 2]
    assert list(cats["name"]) == ["Gamma – Local Hero", "Alpha – Star One"]
    artists = wm.rank_categories(df, "artist")
    assert list(artists["name"]) == ["Star One", "Local Hero"]
    assert list(artists["countries"]) == [3, 1]

    one = wm.rank_categories(df, "track", n=1)
    tagged = wm.assign_categories(df, "track", one).set_index("country")
    assert tagged.loc["us", "category"] == "Gamma – Local Hero"
    assert tagged.loc["gb", "category"] == wm.OTHER
    assert tagged.loc["us", "category_code"] == 0 and tagged.loc["gb", "category_code"] == 1
    colors = wm.category_colors(one)
    assert colors == {"Gamma – Local Hero": theme.CATEGORICAL[0], wm.OTHER: theme.OTHER_COLOR}
    with pytest.raises(ValueError):
        wm.rank_categories(df, "local_share")


def test_map_figures(wcon):
    df = wm.week_map(wcon, W2)
    fig = wm.map_figure(df, "track", title="t")
    choro, dots, *legend = fig.data
    assert choro.type == "choropleth" and set(choro.locations) == {"USA", "GBR", "LUX", "BRA"}
    assert "Gamma" in choro.text[list(choro.locations).index("USA")]
    # Luxembourg is drawn as a centroid marker too, in its category colour (Alpha = 2nd colour).
    assert dots.type == "scattergeo" and list(dots.text) and len(dots.lat) == 1
    assert list(dots.marker.color) == [theme.CATEGORICAL[1]]
    assert [t.name for t in legend] == ["Gamma – Local Hero", "Alpha – Star One", wm.OTHER]

    seq = wm.map_figure(df, "top_track_share", small_markers=False)
    assert len(seq.data) == 2 and len(seq.data[1].lat) == 0
    assert seq.data[0].colorbar.tickformat == ".0%"
    assert not seq.layout.showlegend

    anim = wm.animated_map_figure(wm.range_map(wcon, W2, W4), "artist")
    assert [f.name for f in anim.frames] == ["2020-W02", "2020-W03", "2020-W04"]
    assert anim.layout.sliders and anim.layout.updatemenus
    # Legend is fixed over the whole window: Star One is #1 artist in the most country-weeks.
    assert anim.data[2].name == "Star One"
    seq_anim = wm.animated_map_figure(wm.range_map(wcon, W2, W4), "streams_per_day")
    zmax = {f.data[0].zmax for f in seq_anim.frames}
    assert len(zmax) == 1  # one colour range for every frame


def test_runs_queries_and_timeline(wcon):
    longest = wm.longest_runs(wcon)
    assert (longest.iloc[0]["country"], longest.iloc[0]["weeks"]) == ("lu", 3)
    assert len(longest) == 5  # one per country
    assert len(wm.longest_runs(wcon, per_country=3)) == 8

    runs = wm.no1_runs(wcon, W3, W4)
    assert set(runs["country"]) == {"gb", "global", "lu", "us"}  # Brazil's only run is in W02
    fig = wm.timeline_figure(runs, ["Global", "United States"], n_named=1, start=W3, end=W4)
    names = {t.name for t in fig.data}
    assert wm.OTHER in names and len(names) == 2
    lu = wm.no1_runs(wcon, W2, W4)
    clipped = wm.timeline_figure(lu[lu["country"] == "lu"], ["Luxembourg"], start=W3, end=W4)
    assert list(clipped.data[0].customdata[:, 0]) == [2]  # 3-week run clipped to 2 shown weeks

    top = wm.country_week_top(wcon, "us", W2, n=2)
    assert list(top["track_name"]) == ["Gamma", "Alpha"]
    assert list(top["streams"]) == [210, 200]


@pytest.fixture
def page_db(db_file, fixtures_dir, tmp_path):
    con = db.connect(db_file)
    charts.load(con, fixtures_dir / "worldmap_charts.csv", extract_dir=tmp_path)
    db.build_marts(con)
    con.close()
    return db_file


def test_page_renders_with_data(page_db):
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    labels = {m.label: m.value for m in at.metric}
    assert labels["Countries charted"] == "3"  # default week = W04 (us, gb, lu)
    assert labels["Global #1"] == "Delta – Star Two"
    assert at.selectbox(key="wm_country").value == "us"
    assert len(at.dataframe) >= 4
    assert not at.info

    for metric in ("artist", "local_share", "streams_per_day"):
        at.radio(key="wm_metric").set_value(metric).run()
        assert not at.exception, (metric, [e.value for e in at.exception])

    at.radio(key="wm_metric").set_value("track").run()
    assert at.slider(key="wm_named").value == wm.DEFAULT_NAMED == 3
    hint = "secondary encoding"
    assert not any(hint in c.value for c in at.sidebar.caption)
    at.slider(key="wm_named").set_value(5).run()
    assert not at.exception, [e.value for e in at.exception]
    assert any(hint in c.value for c in at.sidebar.caption)

    at.radio(key="wm_mode").set_value("Animated").run()
    assert not at.exception, [e.value for e in at.exception]
    at.radio(key="wm_step").set_value(1).run()
    assert not at.exception, [e.value for e in at.exception]

    at.selectbox(key="wm_country").set_value("lu").run()
    assert not at.exception, [e.value for e in at.exception]
