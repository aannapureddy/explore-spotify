"""Country Similarity (page 12): marts, analytics helpers, figures and the page on a tiny fixture.

Fixture (tests/fixtures/similarity_charts.csv), Top 200 only (one viral50 row must be ignored):
* 2020-Q1, 2 chart days: US {1,2,3}, CA {1,2,3}, MX {4,5,1}, AR {4,5,6}, Global {1,4}, LU {1} on 1 day.
* 2020-Q2, 1 chart day:  US {1,6}, CA {6,2}, MX {4}, AR {4}.
So in Q1 US~CA (Jaccard 1), MX~AR (2/4), US-AR share nothing; Luxembourg has 50 % coverage.
"""

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from explore_spotify import db
from explore_spotify.analytics import similarity as sim
from explore_spotify.ingest import charts
from explore_spotify.viz import theme

Q1, Q2, Y = date(2020, 1, 1), date(2020, 4, 1), date(2020, 1, 1)
T = "0ssssssssssssssssssss"
PAGE = Path(__file__).parents[1] / "src" / "explore_spotify" / "app" / "pages" / "12_Country_Similarity.py"


@pytest.fixture
def scon(con, fixtures_dir, tmp_path):
    charts.load(con, fixtures_dir / "similarity_charts.csv", extract_dir=tmp_path)
    db.build_marts(con)
    return con


def _pair(con, grain, period, a, b):
    df = con.execute(
        "SELECT * FROM similarity_pairs WHERE grain = ? AND period = ? AND country_a = ? AND country_b = ?",
        [grain, period, a, b],
    ).df()
    assert len(df) == 1
    return df.iloc[0]


def _cos(u: dict, v: dict) -> float:
    keys = set(u) | set(v)
    a = np.array([u.get(k, 0) for k in keys], float)
    b = np.array([v.get(k, 0) for k in keys], float)
    return float(a @ b / np.linalg.norm(a) / np.linalg.norm(b))


def test_marts_registered_public_and_build_empty(con):
    vis = db.table_visibility(con)
    for t in ("similarity_country_tracks", "similarity_country_periods", "similarity_pairs"):
        assert vis[t] == "public"
        assert db.row_count(con, t) == 0


def test_country_sets_and_coverage(scon):
    sets = scon.execute(
        "SELECT country, list_sort(list(track_id)) FROM similarity_country_tracks "
        "WHERE grain = 'quarter' AND period = ? GROUP BY country",
        [Q1],
    ).fetchall()
    sets = {c: [t[-1] for t in ts] for c, ts in sets}
    assert sets == {
        "us": ["1", "2", "3"],
        "ca": ["1", "2", "3"],
        "mx": ["1", "4", "5"],
        "ar": ["4", "5", "6"],
        "global": ["1", "4"],
        "lu": ["1"],
    }  # the viral50 row (US, track 6) is ignored
    us1 = scon.execute(
        "SELECT days, streams FROM similarity_country_tracks WHERE grain = 'quarter' AND period = ? "
        "AND country = 'us' AND track_id = ?",
        [Q1, T + "1"],
    ).fetchone()
    assert us1 == (2, 200)

    cp = sim.countries(scon, "quarter", Q1).set_index("country")
    assert cp.loc["lu", "coverage"] == 0.5 and cp.loc["us", "coverage"] == 1.0
    assert cp.loc["us", "n_tracks"] == 3 and cp.loc["us", "streams"] == 310
    assert cp.loc["us", "iso3"] == "USA" and cp.loc["us", "region"] == "North America"
    year = sim.countries(scon, "year", Y).set_index("country")
    assert year.loc["lu", "coverage"] == pytest.approx(1 / 3)
    assert year.loc["us", "n_tracks"] == 4

    ps = sim.periods(scon, "quarter")
    assert list(ps["period_label"]) == ["2020-Q1", "2020-Q2"]
    assert list(ps["countries"]) == [6, 4]
    assert list(sim.periods(scon, "year")["period_label"]) == ["2020"]
    assert list(sim.periods(scon, "all")["period_label"]) == ["All years"]


def test_pair_similarities(scon):
    p = _pair(scon, "quarter", Q1, "us", "ca")
    assert (p.n_a, p.n_b, p.n_shared, p.jaccard) == (3, 3, 3, 1.0)
    assert p.cosine == pytest.approx(_cos({1: 200, 2: 100, 3: 10}, {1: 160, 2: 80, 3: 5}))
    assert _pair(scon, "quarter", Q1, "us", "mx").jaccard == pytest.approx(1 / 5)
    assert _pair(scon, "quarter", Q1, "mx", "ar").jaccard == pytest.approx(2 / 4)
    zero = _pair(scon, "quarter", Q1, "us", "ar")  # no shared track: row exists with 0
    assert (zero.n_shared, zero.jaccard, zero.cosine) == (0, 0.0, 0.0)
    assert _pair(scon, "quarter", Q1, "us", "lu").min_coverage == 0.5
    # both directions stored, symmetric
    assert _pair(scon, "quarter", Q1, "ar", "mx").jaccard == _pair(scon, "quarter", Q1, "mx", "ar").jaccard
    assert _pair(scon, "quarter", Q2, "us", "ca").jaccard == pytest.approx(1 / 3)
    y = _pair(scon, "year", Y, "us", "ca")
    assert y.jaccard == 1.0
    assert y.cosine == pytest.approx(_cos({1: 300, 2: 100, 3: 10, 6: 20}, {1: 160, 2: 90, 3: 5, 6: 30}))
    assert _pair(scon, "year", Y, "us", "ar").jaccard == pytest.approx(1 / 6)
    n = scon.execute("SELECT count(*) FROM similarity_pairs WHERE grain = 'quarter' AND period = ?", [Q1])
    assert n.fetchone()[0] == 6 * 5


def test_matrix_clustering_and_colors(scon):
    everyone = sim.countries(scon, "quarter", Q1)
    assert set(sim.select_countries(everyone)["country"]) == {"us", "ca", "mx", "ar", "lu"}  # 0.5 >= 0.5
    info = sim.select_countries(everyone, 0.6)
    assert set(info["country"]) == {"us", "ca", "mx", "ar"}  # no global, LU below coverage
    with_global = sim.select_countries(sim.countries(scon, "quarter", Q1), 0.0, include_global=True)
    assert {"global", "lu"} <= set(with_global["country"])

    cl = ["us", "ca", "mx", "ar"]
    m = sim.similarity_matrix(sim.pairs(scon, "quarter", Q1), cl, "jaccard")
    assert list(m.index) == cl and np.allclose(np.diag(m), 1) and np.allclose(m, m.T)
    assert m.loc["us", "ar"] == 0 and m.loc["mx", "ar"] == 0.5

    z = sim.linkage(m)
    order = sim.leaf_order(m, z)
    assert {frozenset(order[:2]), frozenset(order[2:])} == {frozenset({"us", "ca"}), frozenset({"mx", "ar"})}
    assert sim.auto_n_clusters(z) == 2  # 4 countries can't make 3 clusters of 2+
    clusters = sim.cluster_labels(m, z, 2, order)
    assert clusters["us"] == clusters["ca"] != clusters["mx"] == clusters["ar"]
    assert clusters[order[0]] == 1  # equal sizes: first in leaf order is cluster 1
    colors = sim.cluster_colors(clusters)
    assert colors == {1: theme.CATEGORICAL[0], 2: theme.CATEGORICAL[1]}
    names = sim.cluster_names(clusters, info)
    assert names[clusters["mx"]] == f"{clusters['mx']} · Latin America (2)"
    assert names[clusters["us"]] == f"{clusters['us']} · North America (2)"

    # singletons are never coloured, and at most MAX_HUES clusters are
    four = sim.cluster_labels(m, z, 4, order)
    assert set(sim.cluster_colors(four).values()) == {theme.OTHER_COLOR}
    many = pd.Series([1, 1, 2, 2, 3, 3, 4, 4], index=list("abcdefgh"))
    assert list(sim.cluster_colors(many).values()) == [*theme.CATEGORICAL[:3], theme.OTHER_COLOR]

    assert sim.linkage(m.iloc[:1, :1]) is None
    assert list(sim.cluster_labels(m.iloc[:1, :1], None, 3)) == [1]

    top = sim.top_pairs(m, 2)
    assert (top["a"].iloc[0], top["b"].iloc[0], top["similarity"].iloc[0]) == ("us", "ca", 1.0)
    assert sim.distinctiveness(m).index[0] in {"us", "ca", "ar"}
    assert sim.distinctiveness(m)["mx"] == pytest.approx((0.2 + 0.2 + 0.5) / 3)


def test_edges_network_and_pairs(scon):
    cl = ["us", "ca", "mx", "ar"]
    m = sim.similarity_matrix(sim.pairs(scon, "quarter", Q1), cl, "jaccard")
    e1 = sim.top_k_edges(m, 1)
    assert {tuple(sorted(x)) for x in e1[["a", "b"]].itertuples(index=False)} == {("ca", "us"), ("ar", "mx")}
    assert len(sim.top_k_edges(m, 3)) == 6  # complete graph
    pos = sim.network_layout(cl, e1, m)
    assert set(pos) == set(cl)
    assert np.linalg.norm(pos["us"] - pos["ca"]) < np.linalg.norm(pos["us"] - pos["ar"])
    assert sim.network_layout([], e1.iloc[0:0]) == {}

    s = sim.similarity_to(m, "us")
    assert list(s.index) == ["ca", "mx", "ar"]
    assert sim.pair_key("us", "ca") == "ca|us"
    assert sim.pair_label("ca|us", {"ca": "Canada", "us": "United States"}) == "Canada – United States"
    assert sim.default_pairs(m, "us") == ["ca|us", "mx|us", "ar|us"]
    assert sim.default_pairs(m, "xx") == []

    tr = sim.trend_frame(sim.trend(scon, "quarter", cl), ["ca|us", "ar|mx"])
    assert len(tr) == 4 and list(tr[tr["pair"] == "ca|us"]["jaccard"]) == pytest.approx([1.0, 1 / 3])
    lu = sim.trend_frame(sim.trend(scon, "quarter", ["us", "lu"]), ["lu|us"], min_coverage=0.6)
    assert lu.empty

    shared = sim.shared_tracks(scon, "quarter", Q1, "us", "mx")
    assert list(shared["track"]) == ["One"] and list(shared["streams_a"]) == [200]


def test_figures(scon):
    info = sim.select_countries(sim.countries(scon, "quarter", Q1), 0.6)
    cl = list(info["country"])
    names = dict(zip(info["country"], info["country_name"], strict=True))
    m = sim.similarity_matrix(sim.pairs(scon, "quarter", Q1), cl, "cosine")
    z = sim.linkage(m)
    order = sim.leaf_order(m, z)
    clusters = sim.cluster_labels(m, z, 2, order)
    colors = sim.cluster_colors(clusters)
    cname = sim.cluster_names(clusters, info)

    heat = sim.clustered_heatmap_figure(m, z, clusters, colors, names, metric="cosine", n_clusters=2)
    hm = [t for t in heat.data if t.type == "heatmap"][0]
    assert [c[1] for c in hm.colorscale] == theme.SEQUENTIAL
    assert np.isnan(np.asarray(hm.z, float)[0, 0])  # diagonal blank
    assert list(heat.layout.xaxis2.ticktext) == [names[c] for c in order]
    assert len([t for t in heat.data if t.type == "scatter"]) == len(cl) - 1  # one per dendrogram link

    edges = sim.top_k_edges(m, 1)
    net = sim.network_figure(
        info, edges, sim.network_layout(cl, edges, m), clusters, colors, cname, metric="cosine"
    )
    node_traces = [t for t in net.data if t.mode == "markers+text"]
    assert {t.name for t in node_traces} == set(cname.values())
    assert sum(len(t.x) for t in node_traces) == 4

    smap = sim.similarity_map_figure(info, sim.similarity_to(m, "us"), "us")
    assert smap.data[0].type == "choropleth" and "USA" not in list(smap.data[0].locations)
    cmap = sim.cluster_map_figure(info, clusters, colors, cname)
    assert cmap.data[0].type == "choropleth" and len(cmap.data[0].locations) == 4
    assert [t.name for t in cmap.data if t.showlegend] == [cname[1], cname[2]]

    tr = sim.trend_frame(sim.trend(scon, "quarter", cl), ["ca|us", "ar|mx"])
    fig = sim.trend_figure(tr, ["ca|us", "ar|mx"], names)
    assert [t.line.color for t in fig.data] == theme.CATEGORICAL[:2]


@pytest.fixture
def page_db(db_file, fixtures_dir, tmp_path):
    con = db.connect(db_file)
    charts.load(con, fixtures_dir / "similarity_charts.csv", extract_dir=tmp_path)
    db.build_marts(con)
    con.close()
    return db_file


def test_page_renders_with_data(page_db):
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    labels = {m.label: m.value for m in at.metric}
    assert labels["Countries compared"] == "4"  # year 2020: global excluded, LU below coverage
    assert labels["Most similar pair"] == "United States – Canada"
    assert len(at.dataframe) >= 5
    assert at.selectbox(key="sim_focus").value == "us"

    steps = [
        lambda: at.radio(key="sim_metric").set_value("cosine"),
        lambda: at.radio(key="sim_grain").set_value("quarter"),
        lambda: at.radio(key="sim_grain").set_value("all"),
        lambda: at.checkbox(key="sim_global").check(),
        lambda: at.checkbox(key="sim_auto_k").uncheck(),
        lambda: at.radio(key="sim_map_mode").set_value("Cluster"),
        lambda: at.selectbox(key="sim_focus").set_value("mx"),
        lambda: at.slider(key="sim_topk").set_value(3),
        lambda: at.slider(key="sim_min_cov").set_value(1.0),
    ]
    for step in steps:
        step()
        at.run()
        assert not at.exception, [e.value for e in at.exception]
