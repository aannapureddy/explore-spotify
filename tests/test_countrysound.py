"""Sound of a Country (page 21): marts, analytics helpers, figures and the page on a tiny fixture.

Fixture (tests/fixtures/countrysound_{charts,features}.csv); tracks:
* HAPPY  valence 0.9, tempo 120, C major, loudness -5
* SAD    valence 0.1, tempo  80, A minor, loudness -12
* NOISE  valence 0.5, tempo   0 (bad row -> excluded from tempo only), G major, loudness -20
* MYSTERY has no audio features (lowers coverage).
Charts: Global Jan 2020 (2 days, HAPPY 300 + SAD 100 a day) and Jan 2021 (SAD 300, HAPPY 100);
US Jan 2020 (MYSTERY 200, HAPPY 100, NOISE 100 -> coverage 50%) and Jan 2021 (MYSTERY 300, SAD 100 -> 25%);
Brazil Jan 2020 (coverage 5%); UK Feb 2020 (HAPPY 200, SAD 200); one viral50 row (ignored).
"""

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from explore_spotify import db
from explore_spotify.analytics import countrysound as cs
from explore_spotify.ingest import charts, tracks

PAGE = Path(__file__).parents[1] / "src" / "explore_spotify" / "app" / "pages" / "21_Sound_Of_A_Country.py"
JAN20, JAN21 = date(2020, 1, 1), date(2021, 1, 1)


def _load(con, fixtures_dir, tmp_path):
    tracks.load(con, fixtures_dir / "countrysound_features.csv")
    charts.load(con, fixtures_dir / "countrysound_charts.csv", extract_dir=tmp_path)
    db.build_marts(con)


@pytest.fixture
def ccon(con, fixtures_dir, tmp_path):
    _load(con, fixtures_dir, tmp_path)
    return con


def _month(con, country, month):
    df = con.execute(
        "SELECT * FROM countrysound_monthly WHERE country = ? AND month = ?", [country, month]
    ).df()
    assert len(df) == 1
    return df.iloc[0]


def test_marts_registered_public_and_build_empty(con):
    vis = db.table_visibility(con)
    assert vis["countrysound_monthly"] == "public"
    assert vis["countrysound_keymode"] == "public"
    assert db.row_count(con, "countrysound_monthly") == 0
    assert db.row_count(con, "countrysound_keymode") == 0
    # analytics degrade gracefully on an empty database
    assert cs.years(con) == []
    assert cs.period_profiles(con).empty
    assert cs.region_monthly(con).empty
    assert cs.keymode_shares(con, "us")["share"].sum() == 0


def test_monthly_mart_weighted_means(ccon):
    g = _month(ccon, "global", JAN20)
    assert (g.days, g.total_streams, g.feat_streams, g.coverage) == (2, 800, 800, 1.0)
    assert g.valence == pytest.approx(0.7)  # (0.9*600 + 0.1*200) / 800
    assert g.tempo == pytest.approx(110)  # (120*600 + 80*200) / 800
    assert g.major_share == pytest.approx(0.75)
    assert g.loudness == pytest.approx((-5 * 600 - 12 * 200) / 800)
    assert pd.isna(g.iso3) and g.region == "Global"
    assert _month(ccon, "global", JAN21).valence == pytest.approx(0.3)

    us = _month(ccon, "us", JAN20)
    assert (us.total_streams, us.feat_streams, us.coverage) == (400, 200, 0.5)
    assert us.valence == pytest.approx(0.7)  # NOISE counts for valence ...
    assert us.tempo == pytest.approx(120)  # ... but not for tempo (tempo = 0)
    assert us.tempo_streams == 100
    assert us.major_share == pytest.approx(1.0)
    assert (us.iso3, us.country_name, us.region) == ("USA", "United States", "North America")
    assert _month(ccon, "us", JAN21).coverage == pytest.approx(0.25)
    assert _month(ccon, "br", JAN20).coverage == pytest.approx(0.05)
    # viral50 is ignored; 6 country-months in total
    assert db.row_count(ccon, "countrysound_monthly") == 6


def test_keymode_mart(ccon):
    rows = ccon.execute(
        "SELECT country, year, key, mode, streams FROM countrysound_keymode ORDER BY ALL"
    ).fetchall()
    us = [r for r in rows if r[0] == "us"]
    assert us == [("us", 2020, 0, 1, 100), ("us", 2020, 7, 1, 100), ("us", 2021, 9, 0, 100)]


def test_period_profiles_reweight_months(ccon):
    assert cs.years(ccon) == [2020, 2021]
    allp = cs.period_profiles(ccon).set_index("country")
    us = allp.loc["us"]
    assert (us.total_streams, us.feat_streams, us.months) == (800, 300, 2)
    assert us.coverage == pytest.approx(300 / 800)
    assert us.valence == pytest.approx((0.9 * 100 + 0.5 * 100 + 0.1 * 100) / 300)
    assert us.tempo == pytest.approx((120 * 100 + 80 * 100) / 200)  # NOISE excluded
    assert not us.low_coverage
    assert allp.loc["br", "low_coverage"]

    p20 = cs.period_profiles(ccon, 2020).set_index("country")
    assert set(p20.index) == {"global", "us", "br", "gb"}
    assert p20.loc["us", "coverage"] == pytest.approx(0.5)
    p21 = cs.period_profiles(ccon, 2021).set_index("country")
    assert p21.loc["us", "low_coverage"]  # 25% < 30%

    vs = cs.add_vs_global(cs.period_profiles(ccon, 2020)).set_index("country")
    assert vs.loc["gb", "valence_vs_global"] == pytest.approx(0.5 - 0.7)
    assert vs.loc["global", "valence_vs_global"] == pytest.approx(0)


def test_regions_and_rolling(ccon):
    reg = cs.region_monthly(ccon)
    assert set(reg["region"]) == {"North America", "Europe", "Latin America", cs.GLOBAL_LABEL}
    assert reg["region"].nunique() <= 8
    na = reg.loc[(reg["region"] == "North America")].set_index("month")
    assert na.loc[pd.Timestamp(JAN20), "valence"] == pytest.approx(0.7)

    gm = cs.country_monthly(ccon, "global")
    roll = cs.rolling(gm, ["valence"], window=3)
    assert roll["valence_roll"].notna().all()
    # low-coverage months are masked before rolling
    um = cs.rolling(cs.country_monthly(ccon, "us"), ["valence"], window=1)
    assert np.isnan(um.loc[um["month"] == pd.Timestamp(JAN21), "valence_roll"].iloc[0])

    s = cs.trend_summary(gm).set_index("feature")
    assert (s.loc["valence", "first_year"], s.loc["valence", "last_year"]) == (2020, 2021)
    assert s.loc["valence", "change"] == pytest.approx(0.3 - 0.7)
    assert s.loc["tempo", "change"] == pytest.approx(90 - 110)


def test_keymode_table_circle_of_fifths(ccon):
    k = cs.keymode_shares(ccon, "us", cs.ALL_YEARS, "United States")
    assert len(k) == 48 and list(dict.fromkeys(k["side"])) == ["United States", cs.GLOBAL_LABEL]
    assert k.groupby("side")["share"].sum().to_dict() == pytest.approx(
        {"United States": 1, cs.GLOBAL_LABEL: 1}
    )
    us = k.loc[k["side"] == "United States"].set_index("key_name")
    assert us.loc["C", "share"] == pytest.approx(1 / 3)
    assert us.loc["Am", "share"] == pytest.approx(1 / 3)
    assert us.loc["C", "theta"] == us.loc["Am", "theta"] == "C / Am"  # relative minor shares the spoke
    assert us.loc["G", "fifths_pos"] == 1
    # selecting the Global chart itself gives one side, no duplicates
    g = cs.keymode_shares(ccon, "global", 2020)
    assert len(g) == 24 and g["share"].sum() == pytest.approx(1)


def test_radar_and_ranking(ccon):
    p = cs.period_profiles(ccon, 2020)
    radar = cs.radar_frame(p, "gb", list(cs.FEATURES))
    assert list(dict.fromkeys(radar["side"])) == ["United Kingdom", cs.GLOBAL_LABEL]
    assert radar["scaled"].between(0, 1).all()
    rank = cs.ranking_table(p)
    assert "Brazil" not in set(rank["country_name"])  # low coverage hidden by default
    assert "Brazil" in set(cs.ranking_table(p, include_low=True)["country_name"])
    r = rank.set_index("country_name")
    assert r.loc["United States", "valence_rank"] == 1 and r.loc["United Kingdom", "valence_rank"] == 2


def test_figures(ccon):
    p = cs.add_vs_global(cs.period_profiles(ccon, 2020))
    fig = cs.map_figure(p, "valence", title="t")
    assert fig.data[0].type == "choropleth" and "BRA" in list(fig.data[1].locations)  # hidden in grey
    fig = cs.map_figure(p, "valence", vs_global=True, show_low=True)
    assert fig.data[0].zmid == 0 and fig.data[-1].type == "scattergeo"  # ✕ marks low coverage
    gm = cs.country_monthly(ccon, "global")
    fig = cs.trends_figure(gm, cs.TREND_FEATURES, 3)
    assert len(fig.data) == 2 * len(cs.TREND_FEATURES) + 1
    fig = cs.region_figure(cs.region_monthly(ccon), "tempo", 3)
    assert len(fig.data) == 4
    fig = cs.keymode_figure(cs.keymode_shares(ccon, "us", 2020, "United States"))
    assert [t.type for t in fig.data] == ["barpolar"] * 4 and fig.layout.barmode == "stack"
    fig = cs.radar_figure(cs.radar_frame(p, "us", list(cs.FEATURES)))
    assert len(fig.data) == 2
    fig = cs.coverage_figure(p, "us")
    assert fig.data[0].orientation == "h"
    with pytest.raises(ValueError):
        cs.map_figure(p, "nope")


@pytest.fixture
def page_db(db_file, fixtures_dir, tmp_path):
    con = db.connect(db_file)
    _load(con, fixtures_dir, tmp_path)
    con.close()
    return db_file


def test_page_renders_with_data(page_db):
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.selectbox(key="cs_country").value == "us"
    assert len(at.tabs) == 5
    assert len(at.dataframe) >= 6
    labels = {m.label for m in at.metric}
    assert any(label.startswith("Coverage") for label in labels)

    for feature in cs.FEATURES:
        at.selectbox(key="cs_feature").set_value(feature).run()
        assert not at.exception, (feature, [e.value for e in at.exception])
    at.radio(key="cs_map_mode").set_value("vs global").run()
    at.toggle(key="cs_show_low").set_value(True).run()
    assert not at.exception, [e.value for e in at.exception]

    # a low-coverage country/year warns
    at.selectbox(key="cs_year").set_value(2021).run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("coverage" in w.value.lower() or "streams" in w.value for w in at.warning)

    for c in ("global", "br", "gb"):
        at.selectbox(key="cs_country").set_value(c).run()
        assert not at.exception, (c, [e.value for e in at.exception])
    at.slider(key="cs_window").set_value(1).run()
    at.selectbox(key="cs_rank_by").set_value("tempo").run()
    assert not at.exception, [e.value for e in at.exception]
