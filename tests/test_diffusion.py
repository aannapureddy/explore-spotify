"""Hit Diffusion (page 13): marts, censoring, leaders, traveling hits, figures and the page on a fixture.

Fixture (tests/fixtures/diffusion_charts.csv), chart days every 7 days W0..W6 = 2020-01-06 .. 2020-02-17:
* global / us / gb chart every day W0..W6; br has a 20-day hole (W1 -> W4); lu only starts at W3.
* Old Song is charting everywhere on W0 -> censored at the data start, track not eligible.
* Traveler: gb W2 (origin) -> us + global W3 -> br W4 (right after br's gap: censored) -> lu W5 (lu's
  data started after the track appeared: censored). Top 10: gb W2, us W4.
* Slow Spread: us W2 (origin) -> gb + global (#1) W3 -> br W6 (after br's window: counted).
* Lux Local: only lu, inside lu's first 14 days -> origin censored, not eligible.
* Same Day: us + gb both on W4, gb has more streams -> origin gb, 2 origin-day ties, never on Global.
"""

from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from explore_spotify import db
from explore_spotify.analytics import diffusion as dif
from explore_spotify.ingest import charts

T = "0cccccccccccccccccccc"
OLD, HIT, SPREAD, LUX, TIE = (T + str(i) for i in range(1, 6))
W = [date(2020, 1, 6 + 7 * i) if i < 4 else date(2020, 2, 3 + 7 * (i - 4)) for i in range(7)]
PAGE = Path(__file__).parents[1] / "src" / "explore_spotify" / "app" / "pages" / "13_Hit_Diffusion.py"


@pytest.fixture
def dcon(con, fixtures_dir, tmp_path):
    charts.load(con, fixtures_dir / "diffusion_charts.csv", extract_dir=tmp_path)
    db.build_marts(con)
    return con


def _fs(con, track, country):
    df = con.execute(
        "SELECT * FROM diffusion_first_seen WHERE track_id = ? AND country = ?", [track, country]
    ).df()
    assert len(df) == 1
    return df.iloc[0]


def _track(con, track):
    df = con.execute("SELECT * FROM diffusion_tracks WHERE track_id = ?", [track]).df()
    assert len(df) == 1
    return df.iloc[0]


def test_marts_registered_public_and_build_empty(con):
    vis = db.table_visibility(con)
    for t in ("diffusion_coverage", "diffusion_censor_windows", "diffusion_first_seen", "diffusion_tracks"):
        assert vis[t] == "public"
        assert db.row_count(con, t) == 0
    # analytics queries run on an empty database too
    assert dif.leaders(con, dif.HitFilter()).empty
    assert dif.search_tracks(con, "").empty
    assert dif.traveling(con).empty


def test_coverage_and_windows(dcon):
    cov = dcon.execute("SELECT * FROM diffusion_coverage").df().set_index("country")
    assert pd.Timestamp(cov.loc["lu", "data_start"]).date() == W[3]
    assert pd.Timestamp(cov.loc["lu", "observed_from"]).date() == date(2020, 2, 10)
    assert cov.loc["br", "n_gaps"] == 1 and cov.loc["br", "missing_days"] == 6 + 20 + 6 + 6
    assert cov.loc["us", "n_gaps"] == 0 and cov.loc["us", "missing_days"] == 6 * 6  # weekly chart days
    w = dcon.execute(
        "SELECT country, window_start, window_end, reason, gap_days FROM diffusion_censor_windows "
        "WHERE country = 'br' ORDER BY window_start"
    ).fetchall()
    assert w == [
        ("br", W[0], date(2020, 1, 19), "data_start", 0),
        ("br", W[4], date(2020, 2, 16), "after_gap", 20),
    ]


def test_first_seen_censoring(dcon):
    old = _fs(dcon, OLD, "us")
    assert old.censored and old.censor_reason == "data_start" and not old.track_eligible
    assert pd.isna(old.days_after_origin)

    gb = _fs(dcon, HIT, "gb")
    assert not gb.censored and gb.track_eligible
    assert pd.Timestamp(gb.first_date).date() == W[2] and pd.Timestamp(gb.origin_date).date() == W[2]
    assert (gb.days_after_origin, gb.top10_days_after_origin, gb.lead_vs_global_days) == (0, 0, 7)
    us = _fs(dcon, HIT, "us")
    assert (us.days_after_origin, us.top10_days_after_origin, us.lead_vs_global_days) == (7, 14, 0)
    assert pd.Timestamp(us.first_top10_date).date() == W[4] and not us.top10_censored
    assert (us.peak_position, us.days_on_chart, us.streams) == (3, 2, 1100)
    br = _fs(dcon, HIT, "br")
    assert br.censored and br.censor_reason == "after_gap" and pd.isna(br.days_after_origin)
    lu = _fs(dcon, HIT, "lu")
    assert lu.censored and lu.censor_reason == "late_country" and lu.top10_censored
    g = _fs(dcon, HIT, "global")
    assert not g.censored and pd.isna(g.days_after_origin)  # global is not a country

    # a first appearance right after the gap window closes counts again
    assert _fs(dcon, SPREAD, "br").days_after_origin == 28
    assert _fs(dcon, SPREAD, "br").lead_vs_global_days == -21
    # the only appearance is censored -> the track's origin is unknown
    assert not _fs(dcon, LUX, "lu").track_eligible
    # viral50 is ignored
    n_viral = dcon.execute(
        "SELECT count(*) FROM diffusion_first_seen WHERE country = 'br' AND track_id = ?", [TIE]
    ).fetchone()[0]
    assert n_viral == 0


def test_tracks_mart(dcon):
    ids = set(dcon.execute("SELECT track_id FROM diffusion_tracks").df()["track_id"])
    assert ids == {HIT, SPREAD, TIE}

    h = _track(dcon, HIT)
    assert (h["name"], h.artists, h.origin_country, h.origin_country_name) == (
        "Traveler", "Wanderer", "gb", "United Kingdom"
    )  # fmt: skip
    assert (h.countries_reached, h.countries_charted, h.n_origin_ties) == (2, 4, 1)
    assert (h.days_to_half, h.days_to_all, h.global_peak, h.origin_lead_days) == (0, 7, 20, 7)
    assert h.days_observed == (W[6] - W[2]).days

    s = _track(dcon, SPREAD)
    assert (s.origin_country, s.countries_reached, s.days_to_half, s.days_to_all) == ("us", 3, 7, 28)
    assert (s.global_peak, s.origin_lead_days) == (1, 7)

    t = _track(dcon, TIE)
    assert t.artists == "Twins, Guest"
    assert (t.origin_country, t.n_origin_ties, t.countries_reached, t.days_to_half) == ("gb", 2, 2, 0)
    assert pd.isna(t.global_first_date) and pd.isna(t.global_peak)


def test_leaders(dcon):
    df = dif.leaders(dcon, dif.HitFilter(global_top=50, min_countries=99)).set_index("country")
    assert list(df.index) == ["gb", "us", "br", "lu"]  # score ties -> sole firsts -> iso2; NULL last
    us = df.loc["us"]
    assert (us.hits_observable, us.hits_charted, us.n_first, us.n_sole_first) == (2, 2, 1, 1)
    assert us.leader_score == pytest.approx(0.5)
    assert us.median_lead_days == pytest.approx(3.5) and us.pct_before_global == pytest.approx(0.5)
    br = df.loc["br"]
    assert (br.hits_observable, br.hits_charted, br.n_first, br.median_lead_days) == (2, 1, 0, -21)
    lu = df.loc["lu"]
    assert lu.hits_observable == 0 and pd.isna(lu.leader_score)

    # countries-reached rule pulls in Same Day; gradual-only keeps just Slow Spread
    both = dif.HitFilter(global_top=0, min_countries=2)
    assert dcon.execute(*dif.hits_count_sql(both)).fetchone()[0] == 3
    gradual = dif.HitFilter(global_top=50, min_countries=99, min_days_to_half=7, max_days_to_half=365)
    assert dcon.execute(*dif.hits_count_sql(gradual)).fetchone()[0] == 1
    g = dif.leaders(dcon, gradual).set_index("country")
    assert g.loc["us", "n_first"] == 1 and g.loc["gb", "n_first"] == 0

    dist = dcon.execute(*dif.lead_distribution_sql(gradual, ["us", "br"])).df()
    assert sorted(dist["lead_vs_global_days"]) == [-21, 7]


def test_traveling(dcon):
    assert dif.traveling(dcon, min_countries=2)["track_id"].tolist() == [SPREAD]
    all_ = dif.traveling(dcon, min_countries=2, exclude_simultaneous=False)
    assert all_["track_id"].tolist() == [SPREAD, HIT, TIE]
    fastest = dif.traveling(dcon, sort="fastest", min_countries=2, exclude_simultaneous=False)
    assert fastest["track_id"].tolist() == [HIT, TIE, SPREAD]
    assert dif.traveling(dcon, min_countries=2, exclude_simultaneous=False, origin="gb")[
        "track_id"
    ].tolist() == [
        HIT,
        TIE,
    ]


def test_search_and_label(dcon):
    res = dif.search_tracks(dcon, "slow sprad")  # typo -> Jaro-Winkler tier
    assert res["track_id"].iloc[0] == SPREAD
    assert dif.search_tracks(dcon, "wanderer")["track_id"].tolist() == [HIT]
    assert dif.search_tracks(dcon, "")["track_id"].tolist()[0] == SPREAD  # most countries first
    assert dif.search_tracks(dcon, "old song").empty  # censored tracks are not searchable
    label = dif.track_label(res.iloc[0])
    assert label == "Slow Spread — Drifter · from United States 2020-01 · 3 countries"


def test_spread_curve_and_figures(dcon):
    countries = dif.track_countries(dcon, HIT)
    assert countries["country"].iloc[0] == "global"
    daily = dif.track_daily(dcon, HIT)
    curve = dif.spread_curve(countries, daily).set_index("date")
    assert curve.loc[pd.Timestamp(W[2]), "reached"] == 1
    assert curve.loc[pd.Timestamp(W[5]), "reached"] == 2  # censored br / lu never add to the cumulative
    assert curve.loc[pd.Timestamp(W[4]), "reached_top10"] == 2
    assert curve.loc[pd.Timestamp(W[4]), "charting"] == 2  # us + br (censored ones still chart)

    fig = dif.lag_map_figure(countries, title="t")
    names = [tr.name for tr in fig.data]
    assert "Censored / not counted" in names and "Days after origin" in names
    assert any(tr.name == "Small countries" for tr in fig.data) is False  # lu is censored here
    assert fig.layout.coloraxis.colorscale[0][1].lower() == "#cce3fd"  # sequential
    top10 = dif.lag_map_figure(countries, "top10_days_after_origin")
    assert len(top10.data) >= 2
    spread = dif.spread_figure(curve.reset_index(), W[2], title="s")
    assert len(spread.data) == 3

    lead = dif.leaders(dcon, dif.HitFilter(global_top=50, min_countries=99))
    assert len(dif.leader_bar_figure(lead, 3).data[0].y) == 3
    m = dif.leader_map_figure(lead, "median_lead_days")
    assert m.layout.coloraxis.cmin == -m.layout.coloraxis.cmax  # diverging, centred on 0
    dist = dcon.execute(*dif.lead_distribution_sql(dif.HitFilter(), ["us", "gb"])).df()
    assert len(dif.lead_box_figure(dist, ["United States", "United Kingdom"]).data) == 2


def test_page_renders_with_fixture(dcon, db_file, fixtures_dir, tmp_path):
    con = db.connect(db_file)
    charts.load(con, fixtures_dir / "diffusion_charts.csv", extract_dir=tmp_path)
    db.build_marts(con)
    con.close()

    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert [m.label for m in at.metric][:2] == ["Origin", "Countries reached"]
    assert at.metric[0].value == "United States"
    assert len(at.tabs) == 3

    at.text_input(key="hd_query").set_value("traveler").run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.metric[0].value == "United Kingdom"
    at.radio(key="hd_arrival").set_value("Top 10").run()
    at.checkbox(key="hd_gradual").uncheck().run()
    at.selectbox(key="hd_sort").set_value("slowest").run()
    at.checkbox(key="hd_nosim").uncheck().run()
    assert not at.exception, [e.value for e in at.exception]

    at.text_input(key="hd_query").set_value("zzzz qqqq").run()
    assert not at.exception
    assert any("No observable track" in i.value for i in at.info)
