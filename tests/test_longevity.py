"""Longevity & Dominance (page 14): runs mart, Kaplan-Meier, one-hit wonders, concentration, page.

Fixture (tests/fixtures/longevity_charts.csv), January 2020:
* United States has charts on days 1, 2, 3, 5, 6 | 10, 11, 12. Day 4 is missing (1 day -> bridged);
  days 7-9 are missing (3 days -> a new data segment). So segment 0 = days 1-6, segment 1 = days 10-12.
  - Alpha  (Star One):        days 1,2,3,5,6 -> one run 1..6 (left+right censored); days 10,11 -> run 2
                              (left censored: starts a segment; ends before day 12 -> an event).
  - Beta   (Star One, Guest): days 2-3 (event, absent on day 5), day 6 (right censored: segment end).
  - Gamma  (One Hit):         days 3, 5 -> one run spanning the missing day 4 (span 3, 2 chart days).
  - Delta  (Star Two):        days 11-12 -> right censored (data end).
* Global, days 1-3: Alpha 1-3 (both censored), "Delta - Radio Edit" (Star Two, another track id, same
  normalised title) 1-2, Zeta (Guest) 2-3.
"""

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from explore_spotify import db
from explore_spotify.analytics import longevity as lg
from explore_spotify.ingest import charts
from explore_spotify.viz import theme

T = "0cccccccccccccccccccc"
A, B, C, D, E, F = (T + x for x in "ABCDEF")
PAGE = Path(__file__).parents[1] / "src" / "explore_spotify" / "app" / "pages" / "14_Longevity.py"
MARTS = [
    "longevity_chart_days",
    "longevity_runs",
    "longevity_track_country",
    "longevity_artists",
    "longevity_artist_month",
    "longevity_concentration",
]


def d(day: int) -> date:
    return date(2020, 1, day)


@pytest.fixture
def lcon(con, fixtures_dir, tmp_path):
    charts.load(con, fixtures_dir / "longevity_charts.csv", extract_dir=tmp_path)
    db.build_marts(con)
    return con


def test_marts_registered_public_and_build_empty(con):
    vis = db.table_visibility(con)
    for t in MARTS:
        assert vis[t] == "public", t
        assert db.row_count(con, t) == 0


def test_chart_days_segments(lcon):
    rows = lcon.execute(
        "SELECT chart_date, di, seg FROM longevity_chart_days WHERE country = 'us' ORDER BY chart_date"
    ).fetchall()
    assert [(r[0].day, r[1], r[2]) for r in rows] == [
        (1, 1, 0), (2, 2, 0), (3, 3, 0), (5, 4, 0), (6, 5, 0), (10, 6, 1), (11, 7, 1), (12, 8, 1),
    ]  # fmt: skip


def test_runs_mart(lcon):
    runs = lcon.execute(
        """SELECT country, track_id, run_no, start_date, end_date, chart_days, span_days, debut_position,
                  peak_position, final_position, streams, censored_left, censored_right
           FROM longevity_runs ORDER BY country, track_id, run_no"""
    ).fetchall()
    assert runs == [
        ("global", A, 1, d(1), d(3), 3, 3, 1, 1, 1, 2900, True, True),
        ("global", E, 1, d(1), d(2), 2, 2, 2, 2, 2, 900, True, False),
        ("global", F, 1, d(2), d(3), 2, 2, 3, 2, 2, 650, False, True),
        ("us", A, 1, d(1), d(6), 5, 6, 1, 1, 2, 420, True, True),
        ("us", A, 2, d(10), d(11), 2, 2, 1, 1, 2, 40, True, False),
        ("us", B, 1, d(2), d(3), 2, 2, 2, 1, 1, 110, False, False),
        ("us", B, 2, d(6), d(6), 1, 1, 1, 1, 1, 50, False, True),
        ("us", C, 1, d(3), d(5), 2, 3, 3, 2, 2, 90, False, False),
        ("us", D, 1, d(11), d(12), 2, 2, 1, 1, 1, 170, False, True),
    ]  # viral50 is ignored


def test_track_country(lcon):
    tc = lcon.execute("SELECT * FROM longevity_track_country WHERE country = 'us' ORDER BY track_id").df()
    a = tc.set_index("track_id").loc[A]
    assert (a.runs, a.chart_days, a.longest_run_days, a.peak_position, a.streams) == (2, 7, 6, 1, 460)
    assert a.first_date == pd.Timestamp(d(1)) and a.last_date == pd.Timestamp(d(11))
    keys = dict(lcon.execute("SELECT track_id, title_key FROM longevity_track_country").fetchall())
    assert keys[E] == keys[D] == "delta"  # " - Radio Edit" is stripped


def test_one_hit_wonders(lcon):
    def ohw(scope, **kw):
        return lg.one_hit_wonders(lcon, scope, **kw).set_index("artist_name")

    every = ohw(lg.ALL)
    # Star Two charted two track ids with the same title -> still one hit; Star One / Guest have two.
    assert sorted(every.index) == ["One Hit", "Star Two"]
    st2 = every.loc["Star Two"]
    assert (st2.hit, st2.countries, st2.longest_run_days, st2.peak_position) == (
        "Delta - Radio Edit",
        2,
        2,
        1,
    )  # biggest id of the title
    assert st2.streams == 170 + 900 and bool(st2.is_lead)

    us = ohw("us")
    assert sorted(us.index) == ["One Hit", "Star Two"]
    assert us.loc["One Hit"].longest_run_days == 3
    us_feat = ohw("us", include_featured=True)
    assert sorted(us_feat.index) == ["Guest", "One Hit", "Star Two"]  # Guest only features on Beta
    assert not us_feat.loc["Guest", "is_lead"] and us_feat.loc["Guest", "hit"] == "Beta"
    assert sorted(ohw("global").index) == ["Guest", "Star One", "Star Two"]

    counts = lg.one_hit_counts(lcon).set_index("country")
    assert counts.loc["us", "one_hit_wonders"] == 2 and counts.loc["us", "artists"] == 3
    assert counts.loc["us", "share"] == pytest.approx(2 / 3)
    assert counts.loc["global", "one_hit_wonders"] == 3
    feat = lg.one_hit_counts(lcon, include_featured=True).set_index("country")
    assert (feat.loc["us", "one_hit_wonders"], feat.loc["us", "artists"]) == (3, 4)
    assert lg.ALL not in counts.index


def test_concentration_mart(lcon):
    us = lcon.execute("SELECT * FROM longevity_concentration WHERE country = 'us'").df().iloc[0]
    # lead-artist streams: Star One 620 (Alpha 460 + Beta 160), Star Two 170, One Hit 90
    assert (us.days, us.total_streams, us.artists) == (8, 880, 3)
    assert us.top10_share == pytest.approx(1.0)
    assert us.gini == pytest.approx(lg.gini([620, 170, 90])) == pytest.approx(0.4015151515)
    assert us.hhi == pytest.approx((620**2 + 170**2 + 90**2) / 880**2)
    month = lcon.execute("SELECT * FROM longevity_artist_month WHERE country = 'us' ORDER BY streams").df()
    assert list(month["streams"]) == [90, 170, 620]


def test_gini_and_lorenz():
    assert lg.gini([5, 5, 5, 5]) == pytest.approx(0)
    assert lg.gini([0, 0, 0, 10]) == pytest.approx(0)  # zeros are not charting artists
    assert lg.gini([1, 1, 1, 97]) == pytest.approx(2 * (1 + 2 + 3 + 4 * 97) / (4 * 100) - 5 / 4)
    assert np.isnan(lg.gini([]))
    lc = lg.lorenz_curve([30, 10, 60])
    assert list(lc["artist_share"]) == pytest.approx([0, 1 / 3, 2 / 3, 1])
    assert list(lc["stream_share"]) == pytest.approx([0, 0.1, 0.4, 1.0])
    # Gini = 1 - 2 * area under the Lorenz curve, up to the discrete (n+1)/n correction
    area = np.trapezoid(lc["stream_share"], lc["artist_share"])
    assert lg.gini([30, 10, 60]) == pytest.approx(1 - 2 * area)
    assert len(lg.lorenz_curve([])) == 1


def test_kaplan_meier_textbook():
    # durations 1,2,2+,3,4+,5 (+ = censored)
    counts = lg.counts_from_samples([1, 2, 2, 3, 4, 5], [1, 1, 0, 1, 0, 1])
    km = lg.kaplan_meier(counts)
    assert list(km["t"]) == [1, 2, 3, 4, 5]
    assert list(km["at_risk"]) == [6, 5, 3, 2, 1]
    assert list(km["survival"]) == pytest.approx([5 / 6, 2 / 3, 4 / 9, 4 / 9, 0])
    assert lg.median_survival(km) == 3
    assert lg.survival_at(km, 0) == 1.0 and lg.survival_at(km, 3.5) == pytest.approx(4 / 9)
    assert (km["ci_low"] <= km["survival"] + 1e-12).all() and (km["ci_high"] >= km["survival"] - 1e-12).all()
    assert km["ci_low"].between(0, 1).all() and km["ci_high"].between(0, 1).all()
    # Greenwood / log-log at t=1: var term d/(n(n-d)) = 1/30
    s = 5 / 6
    se = np.sqrt(1 / 30) / abs(np.log(s))
    assert km["ci_low"].iloc[0] == pytest.approx(s ** np.exp(1.96 * se))
    # all censored -> flat at 1, median not reached; empty input
    flat = lg.kaplan_meier(lg.counts_from_samples([3, 4], [0, 0]))
    assert list(flat["survival"]) == [1.0, 1.0] and lg.median_survival(flat) is None
    assert lg.kaplan_meier(pd.DataFrame(columns=["t", "events", "censored"])).empty


def test_survival_counts_on_fixture(lcon):
    us = lg.survival_counts(lcon, "tier", country="us")
    # left-censored Alpha runs are dropped: Beta 2 (event), Beta 1 (censored), Gamma 3, Delta 2 (censored)
    assert us.to_dict("list") == {
        "group": ["Top 10"] * 3, "t": [1, 2, 3], "events": [0, 1, 1], "censored": [1, 1, 0],
    }  # fmt: skip
    km = lg.kaplan_meier(us)
    assert list(km["survival"]) == pytest.approx([1, 2 / 3, 0])
    assert lg.median_survival(km) == 3

    with_left = lg.survival_counts(lcon, "none", country="us", include_left_censored=True)
    assert with_left["events"].sum() + with_left["censored"].sum() == 6
    first = lg.survival_counts(lcon, "none", country="us", first_run_only=True)
    assert first["events"].sum() + first["censored"].sum() == 3  # Beta re-entry dropped
    weeks = lg.survival_counts(lcon, "tier", unit="week")
    assert set(weeks["t"]) == {1}
    years = lg.survival_counts(lcon, "year", groups=["2020"])
    assert set(years["group"]) == {"2020"}
    assert lg.survival_counts(lcon, "year", groups=["2017"]).empty
    regions = lg.survival_counts(lcon, "region")
    assert set(regions["group"]) == {"North America", "Global"}
    buckets = lg.survival_counts(lcon, "bucket")
    assert set(buckets["group"]) == {"1"}
    with pytest.raises(ValueError):
        lg.survival_counts_query("genre")
    with pytest.raises(ValueError):
        lg.survival_counts_query("tier", unit="month")


def test_summaries_and_figures(lcon):
    counts = lg.survival_counts(lcon, "tier", include_left_censored=True)
    curves = lg.kaplan_meier_by_group(counts)
    summary = lg.survival_summary(curves, at=(1, 2))
    assert list(summary.columns) == ["group", "runs", "censored", "median", "S(1)", "S(2)"]
    assert summary["runs"].iloc[0] == 9  # every fixture run debuted in the Top 10
    fig = lg.survival_figure(curves, lg.group_colors(lg.DEBUT_TIERS), log_x=True, title="t")
    line = next(t for t in fig.data if t.mode == "lines" and t.showlegend is not False)
    assert line.name.startswith("Top 10 · median") and line.line.color == theme.CATEGORICAL[0]
    assert line.x[0] == 1 and line.y[0] == 1.0
    assert fig.layout.xaxis.type == "log"
    assert any(t.fill == "toself" for t in fig.data)
    xs, ys = lg.step_xy([0, 1, 3], [1, 0.8, 0.5])
    assert list(xs) == [0, 1, 1, 3, 3] and list(ys) == [1, 1, 0.8, 0.8, 0.5]

    pts = lcon.execute(*lg.scatter_points_query(None, include_left_censored=True)).df()
    assert len(pts) == 9 and set(pts["track_name"]) >= {"Alpha", "Gamma"}
    med = lg.median_by_debut(lg.survival_counts(lcon, "bucket", include_left_censored=True))
    assert list(med["bucket"]) == [1] and med["debut_mid"].iloc[0] == 5.5
    sfig = lg.scatter_figure(pts, med, title="s")
    assert [t.name for t in sfig.data][-1].startswith("Median run length")
    assert sfig.layout.yaxis.type == "log"

    stats = lcon.execute(*lg.run_stats_query("us")).df().iloc[0]
    assert (stats.runs, stats.censored, stats.tracks) == (4, 2, 3)

    bar = lg.one_hit_bar_figure(lg.one_hit_counts(lcon), title="b")
    assert list(bar.data[0].y) == ["United States", "Global"]  # largest at the top

    picked = ["global", "us"]
    names = {"global": "Global", "us": "United States"}
    colors = theme.color_map(picked)
    conc = lg.concentration(lcon, picked)
    cfig = lg.concentration_figure(conc, "gini", picked, names, colors)
    assert [t.name for t in cfig.data] == ["Global", "United States"]
    with pytest.raises(ValueError):
        lg.concentration_figure(conc, "entropy", picked, names, colors)
    lor = lg.lorenz_input(lcon, picked, "2020-01-01")
    lfig = lg.lorenz_figure(lor, picked, names, colors)
    assert [t.name for t in lfig.data] == [
        "Perfect equality",
        "Global · Gini 0.34",
        "United States · Gini 0.40",
    ]


@pytest.fixture
def page_db(db_file, fixtures_dir, tmp_path):
    con = db.connect(db_file)
    charts.load(con, fixtures_dir / "longevity_charts.csv", extract_dir=tmp_path)
    db.build_marts(con)
    con.close()
    return db_file


def test_page_renders_with_data(page_db):
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    metrics = {m.label: m.value for m in at.metric}
    assert metrics["Runs analysed"] == "1"  # global, left-censored runs excluded: only Zeta
    assert metrics["One-hit wonders"] == "3"  # Global: Star One, Star Two, Guest (lead on Zeta)
    assert at.selectbox(key="lg_country").value == "global"
    assert len(at.dataframe) >= 5
    assert not at.info

    for key, value in [
        ("lg_group", "region"),
        ("lg_group", "year"),
        ("lg_unit", "week"),
        ("lg_metric", "hhi"),
    ]:
        at.radio(key=key).set_value(value).run()
        assert not at.exception, (key, value, [e.value for e in at.exception])
    at.checkbox(key="lg_left").check().run()
    at.checkbox(key="lg_first").check().run()
    at.checkbox(key="lg_featured").check().run()
    at.selectbox(key="lg_country").select_index(0).run()  # "All countries"
    assert not at.exception, [e.value for e in at.exception]
    assert {m.label: m.value for m in at.metric}["Runs analysed"] == "7"  # first runs only, all countries
    at.selectbox(key="lg_ohw_scope").set_value("us").run()
    at.multiselect(key="lg_conc_countries").set_value(["us"]).run()
    assert not at.exception, [e.value for e in at.exception]
    at.multiselect(key="lg_conc_countries").set_value([]).run()
    assert not at.exception and at.info
