"""Country Similarity (page 12): which countries share musical taste?

Data comes from the public marts in ``sql/marts/12_similarity__*.sql``:

* ``similarity_country_tracks``  - the SET of Top 200 tracks per (grain, period, country), with streams.
* ``similarity_country_periods`` - per (grain, period, country): chart-day coverage, set size, streams.
* ``similarity_pairs``           - Jaccard (track sets) and cosine (stream vectors) for every country pair,
  stored in both directions.

SQL is exposed as module constants so the page can run it through the cached ``query_df``; the thin
``f(con, ...)`` wrappers run the same SQL for tests. Everything else (matrix, clustering, network,
figures) is pure pandas / scipy / networkx / Plotly.
"""

from __future__ import annotations

from collections.abc import Sequence

import duckdb
import networkx as nx
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
from scipy.cluster import hierarchy
from scipy.spatial.distance import squareform

from explore_spotify.viz import theme

GRAINS: dict[str, str] = {"quarter": "Quarter", "year": "Year", "all": "All years"}
METRICS: dict[str, str] = {
    "jaccard": "Jaccard (shared Top 200 tracks)",
    "cosine": "Cosine (stream-weighted)",
}
METRIC_SHORT = {"jaccard": "Jaccard", "cosine": "Cosine"}
MAX_HUES = 3  # all-pairs forms (network, map): at most 3 categorical hues, the rest grey
MAX_PAIRS = 8  # pair trend lines
MAX_CLUSTERS = 15  # deepest tree cut offered
BACKGROUND_PULL = 0.05  # weak spring between every pair in the network layout
DEFAULT_MIN_COVERAGE = 0.5
OTHER = "Other clusters / outliers"

# Countries too small to see on Plotly's 110m world map: drawn as centroid markers (same list as page 11).
SMALL_COUNTRIES = frozenset(
    {"ad", "bh", "cy", "hk", "li", "lu", "mc", "mo", "mt", "qa", "sg", "sm", "va", "mu", "bb", "tt"}
)

# ----------------------------------------------------------------------------------------------- SQL

PERIODS_SQL = """
SELECT period, any_value(period_label) AS period_label, count(*) AS countries
FROM similarity_country_periods
WHERE grain = ?
GROUP BY period
ORDER BY period
"""

COUNTRIES_SQL = """
SELECT p.country, p.iso3, p.country_name, p.region, c.lat, c.lon,
       p.days, p.period_days, p.coverage, p.n_tracks, p.streams
FROM similarity_country_periods p
LEFT JOIN countries c ON c.iso2 = p.country
WHERE p.grain = ? AND p.period = CAST(? AS DATE)
ORDER BY p.streams DESC, p.country
"""

PAIRS_SQL = """
SELECT country_a, country_b, n_a, n_b, n_shared, jaccard, cosine, min_coverage
FROM similarity_pairs
WHERE grain = ? AND period = CAST(? AS DATE)
"""

# Every period for pairs among a list of countries (filter to the wanted pairs in pandas).
TREND_SQL = """
SELECT period, period_label, country_a, country_b, n_shared, jaccard, cosine, min_coverage
FROM similarity_pairs
WHERE grain = ? AND country_a < country_b
  AND list_contains(CAST(? AS VARCHAR[]), country_a) AND list_contains(CAST(? AS VARCHAR[]), country_b)
ORDER BY period
"""

SHARED_TRACKS_SQL = """
SELECT coalesce(t.name, a.track_id) AS track, t.primary_artist_name AS artist,
       a.streams AS streams_a, b.streams AS streams_b, a.days AS days_a, b.days AS days_b,
       a.track_id
FROM similarity_country_tracks a
JOIN similarity_country_tracks b
  ON b.grain = a.grain AND b.period = a.period AND b.track_id = a.track_id AND b.country = ?
LEFT JOIN tracks t ON t.track_id = a.track_id
WHERE a.grain = ? AND a.period = CAST(? AS DATE) AND a.country = ?
ORDER BY least(a.streams, b.streams) DESC, a.track_id
LIMIT ?
"""


def periods(con: duckdb.DuckDBPyConnection, grain: str) -> pd.DataFrame:
    return con.execute(PERIODS_SQL, [grain]).df()


def countries(con: duckdb.DuckDBPyConnection, grain: str, period) -> pd.DataFrame:
    return con.execute(COUNTRIES_SQL, [grain, period]).df()


def pairs(con: duckdb.DuckDBPyConnection, grain: str, period) -> pd.DataFrame:
    return con.execute(PAIRS_SQL, [grain, period]).df()


def trend(con: duckdb.DuckDBPyConnection, grain: str, country_list: Sequence[str]) -> pd.DataFrame:
    cl = list(country_list)
    return con.execute(TREND_SQL, [grain, cl, cl]).df()


def shared_tracks(
    con: duckdb.DuckDBPyConnection, grain: str, period, a: str, b: str, n: int = 20
) -> pd.DataFrame:
    return con.execute(SHARED_TRACKS_SQL, [b, grain, period, a, n]).df()


# -------------------------------------------------------------------------------------------- helpers


def select_countries(
    df: pd.DataFrame, min_coverage: float = DEFAULT_MIN_COVERAGE, include_global: bool = False
) -> pd.DataFrame:
    """Countries to compare: enough chart-day coverage in the period; 'global' only on request."""
    keep = df["coverage"] >= min_coverage
    if not include_global:
        keep &= df["country"] != "global"
    return df[keep].reset_index(drop=True)


def similarity_matrix(pair_df: pd.DataFrame, country_list: Sequence[str], metric: str) -> pd.DataFrame:
    """Square similarity matrix over ``country_list`` (diagonal 1, missing pairs 0)."""
    cl = list(country_list)
    sub = pair_df[pair_df["country_a"].isin(cl) & pair_df["country_b"].isin(cl)]
    m = sub.pivot(index="country_a", columns="country_b", values=metric)
    m = m.reindex(index=cl, columns=cl).astype(float).fillna(0.0)
    arr = m.to_numpy(copy=True)
    np.fill_diagonal(arr, 1.0)
    arr = (arr + arr.T) / 2  # exact symmetry for scipy
    return pd.DataFrame(arr, index=cl, columns=cl)


def linkage(matrix: pd.DataFrame, method: str = "average") -> np.ndarray | None:
    """Hierarchical clustering on distance = 1 - similarity. ``None`` for fewer than 2 countries."""
    if len(matrix) < 2:
        return None
    dist = np.clip(1.0 - matrix.to_numpy(), 0.0, None)
    np.fill_diagonal(dist, 0.0)
    return hierarchy.linkage(squareform(dist, checks=False), method=method)


def leaf_order(matrix: pd.DataFrame, z: np.ndarray | None) -> list[str]:
    """Countries in dendrogram leaf order (optimal leaf ordering for a smoother heatmap)."""
    labels = list(matrix.index)
    if z is None:
        return labels
    dist = squareform(np.clip(1.0 - matrix.to_numpy(), 0.0, None), checks=False)
    z = hierarchy.optimal_leaf_ordering(z, dist)
    return [labels[i] for i in hierarchy.leaves_list(z)]


def cluster_labels(
    matrix: pd.DataFrame, z: np.ndarray | None, n_clusters: int, order: Sequence[str] | None = None
) -> pd.Series:
    """Cut the tree into at most ``n_clusters`` clusters, numbered 1.. by size (largest first).

    Ties in size are broken by the first member's position in ``order`` (default: matrix order).
    """
    labels = list(matrix.index)
    if z is None:
        return pd.Series(1, index=labels, name="cluster", dtype=int)
    raw = pd.Series(hierarchy.fcluster(z, t=n_clusters, criterion="maxclust"), index=labels)
    pos = {c: i for i, c in enumerate(order or labels)}
    stats = [(-len(members), min(pos[c] for c in members.index), k) for k, members in raw.groupby(raw)]
    renumber = {k: i + 1 for i, (_, _, k) in enumerate(sorted(stats))}
    return raw.map(renumber).rename("cluster").astype(int)


def auto_n_clusters(z: np.ndarray | None, n_named: int = MAX_HUES, max_k: int = MAX_CLUSTERS) -> int:
    """Smallest tree cut with ``n_named`` clusters of 2+ countries.

    Average linkage splits off one-country outliers (Japan, Turkey, ...) first, so a plain 3-cluster cut is
    usually "everyone + two outliers". If no cut up to ``max_k`` gets there, the cut with the most
    multi-country clusters wins.
    """
    if z is None:
        return 1
    n = len(z) + 1
    best_k, best = 2, -1
    for k in range(2, min(max_k, n) + 1):
        sizes = np.bincount(hierarchy.fcluster(z, t=k, criterion="maxclust"))
        multi = int((sizes >= 2).sum())
        if multi >= n_named:
            return k
        if multi > best:
            best_k, best = k, multi
    return best_k


def cluster_names(clusters: pd.Series, info: pd.DataFrame) -> dict[int, str]:
    """``{cluster: "1 · Latin America (18)"}`` named after the most common region among its members."""
    region = info.set_index("country")["region"]
    names = {}
    for k, members in clusters.groupby(clusters):
        regions = region.reindex(members.index).fillna("?")
        top = regions.value_counts()
        lead = top.index[0]
        if top.iloc[0] / len(members) < 0.75 and len(top) > 1:
            lead = (
                f"{top.index[0]} & {top.index[1]}" if top.iloc[:2].sum() / len(members) >= 0.75 else "mixed"
            )
        if len(members) == 1:
            lead = info.set_index("country")["country_name"].get(members.index[0], members.index[0])
        names[int(k)] = f"{k} · {lead} ({len(members)})"
    return names


def cluster_colors(clusters: pd.Series) -> dict[int, str]:
    """The ``MAX_HUES`` largest clusters (of 2+ countries) get the first categorical hues; the rest grey.

    Clusters are numbered by size, so cluster k gets ``CATEGORICAL[k - 1]``: colour follows the cluster.
    """
    sizes = clusters.value_counts()
    return {
        int(k): theme.CATEGORICAL[k - 1] if k <= MAX_HUES and sizes[k] >= 2 else theme.OTHER_COLOR
        for k in sorted(sizes.index)
    }


def top_k_edges(matrix: pd.DataFrame, k: int) -> pd.DataFrame:
    """Undirected union of each country's ``k`` most similar partners (columns a, b, similarity, rank)."""
    rows = {}
    arr = matrix.to_numpy()
    labels = list(matrix.index)
    for i, a in enumerate(labels):
        sims = [(arr[i, j], labels[j]) for j in range(len(labels)) if j != i]
        sims.sort(key=lambda t: (-t[0], t[1]))
        for r, (s, b) in enumerate(sims[:k], start=1):
            key = tuple(sorted((a, b)))
            prev = rows.get(key)
            rows[key] = (s, min(r, prev[1]) if prev else r)
    return pd.DataFrame(
        [(a, b, s, r) for (a, b), (s, r) in rows.items()], columns=["a", "b", "similarity", "rank"]
    ).sort_values(["similarity", "a", "b"], ascending=[False, True, True], ignore_index=True)


def network_layout(
    nodes: Sequence[str], edges: pd.DataFrame, matrix: pd.DataFrame | None = None, seed: int = 42
) -> dict[str, np.ndarray]:
    """Spring layout weighted by similarity (stronger links pull countries closer).

    With ``matrix``, every other pair also gets a weak spring (``BACKGROUND_PULL`` x similarity) so
    disconnected groups (e.g. Latin America vs. the rest) stay on one compact canvas instead of drifting
    to the corners, and their distance still reflects how similar they are.
    """
    g = nx.Graph()
    g.add_nodes_from(nodes)
    if matrix is not None:
        labels = [c for c in matrix.index if c in g]
        sub = matrix.loc[labels, labels].to_numpy()
        for i, a in enumerate(labels):
            for j in range(i + 1, len(labels)):
                g.add_edge(a, labels[j], weight=BACKGROUND_PULL * max(sub[i, j], 0.0) + 1e-4)
    g.add_weighted_edges_from(edges[["a", "b", "similarity"]].itertuples(index=False, name=None))
    if g.number_of_nodes() == 0:
        return {}
    if g.number_of_nodes() == 1:
        return {next(iter(g.nodes)): np.zeros(2)}
    return nx.spring_layout(g, weight="weight", seed=seed, iterations=200, k=1.5 / np.sqrt(len(g)))


def similarity_to(matrix: pd.DataFrame, country: str) -> pd.Series:
    """Similarity of every other country to ``country`` (descending)."""
    s = matrix.loc[country].drop(country)
    return s.sort_values(ascending=False).rename("similarity")


def pair_key(a: str, b: str) -> str:
    return "|".join(sorted((a, b)))


def pair_label(key: str, names: dict[str, str]) -> str:
    a, b = key.split("|")
    return f"{names.get(a, a)} – {names.get(b, b)}"


def default_pairs(matrix: pd.DataFrame, focus: str, n: int = 4) -> list[str]:
    """Focus country with its most and least similar partners, plus the overall most similar pair."""
    if focus not in matrix.index or len(matrix) < 2:
        return []
    sims = similarity_to(matrix, focus)
    picks = [pair_key(focus, c) for c in sims.index[: max(1, n - 2)]]
    picks.append(pair_key(focus, sims.index[-1]))
    best = top_pairs(matrix, 1)
    if not best.empty:
        picks.append(pair_key(best["a"].iloc[0], best["b"].iloc[0]))
    return list(dict.fromkeys(picks))[:n]


def top_pairs(matrix: pd.DataFrame, n: int = 10, ascending: bool = False) -> pd.DataFrame:
    """Most (or least) similar distinct pairs."""
    labels = list(matrix.index)
    iu = np.triu_indices(len(labels), k=1)
    df = pd.DataFrame(
        {
            "a": [labels[i] for i in iu[0]],
            "b": [labels[j] for j in iu[1]],
            "similarity": matrix.to_numpy()[iu],
        }
    )
    return df.sort_values(
        ["similarity", "a", "b"], ascending=[ascending, True, True], ignore_index=True
    ).head(n)


def distinctiveness(matrix: pd.DataFrame) -> pd.Series:
    """Mean similarity to every other country (low = most distinctive taste)."""
    n = len(matrix)
    if n < 2:
        return pd.Series(dtype=float, name="mean_similarity")
    return ((matrix.sum(axis=1) - 1.0) / (n - 1)).sort_values().rename("mean_similarity")


# ------------------------------------------------------------------------------------------- figures


def _cluster_of_links(z: np.ndarray, clusters: list[int]) -> dict[int, int | None]:
    """Link id (n + i) -> the cluster all its leaves share, or None if they span several."""
    n = len(clusters)
    of: dict[int, int | None] = {i: clusters[i] for i in range(n)}
    for i, (left, right, *_rest) in enumerate(z):
        cl, cr = of[int(left)], of[int(right)]
        of[n + i] = cl if cl is not None and cl == cr else None
    return of


def clustered_heatmap_figure(
    matrix: pd.DataFrame,
    z: np.ndarray | None,
    clusters: pd.Series,
    colors: dict[int, str],
    names: dict[str, str],
    *,
    metric: str = "jaccard",
    n_clusters: int = 3,
    title: str | None = None,
) -> go.Figure:
    """Dendrogram (top) aligned over the similarity heatmap in dendrogram leaf order."""
    labels = list(matrix.index)
    n = len(labels)
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.18, 0.82], vertical_spacing=0.01)
    if z is not None:
        dist = squareform(np.clip(1.0 - matrix.to_numpy(), 0.0, None), checks=False)
        z = hierarchy.optimal_leaf_ordering(z, dist)
        cl_list = [int(clusters[c]) for c in labels]
        link_cluster = _cluster_of_links(z, cl_list)
        dn = hierarchy.dendrogram(
            z,
            no_plot=True,
            labels=labels,
            link_color_func=lambda k: colors.get(link_cluster.get(k), theme.AXIS),
        )
        order = list(dn["ivl"])
        for xs, ys, c in zip(dn["icoord"], dn["dcoord"], dn["color_list"], strict=True):
            fig.add_trace(
                go.Scatter(
                    x=xs,
                    y=ys,
                    mode="lines",
                    line=dict(color=c, width=1.5),
                    hoverinfo="skip",
                    showlegend=False,
                ),
                row=1,
                col=1,
            )
        if 1 < n_clusters < n:
            hi, lo = z[-n_clusters + 1, 2], z[-n_clusters, 2]
            fig.add_hline(
                y=(hi + lo) / 2,
                line=dict(color=theme.INK_SECONDARY, width=1, dash="dot"),
                row=1,
                col=1,
            )
    else:
        order = labels
    xs = [5 + 10 * i for i in range(n)]
    m = matrix.loc[order, order].to_numpy(copy=True)
    np.fill_diagonal(m, np.nan)  # self-similarity = 1 would flatten the scale
    off = m[~np.isnan(m)]
    zmax = float(off.max()) if off.size and off.max() > 0 else 1.0
    disp = [names.get(c, c) for c in order]
    hover = [[f"{disp[i]} – {disp[j]}" for j in range(n)] for i in range(n)]
    fig.add_trace(
        go.Heatmap(
            x=xs,
            y=xs,
            z=m,
            zmin=0,
            zmax=zmax,
            colorscale=theme.SEQUENTIAL_SCALE,
            text=hover,
            hovertemplate=f"%{{text}}<br>{METRIC_SHORT.get(metric, metric)}: %{{z:.3f}}<extra></extra>",
            colorbar=dict(title=dict(text=METRIC_SHORT.get(metric, metric), side="right"), len=0.8, y=0.4),
            xgap=0.5,
            ygap=0.5,
        ),
        row=2,
        col=1,
    )
    tick = dict(tickmode="array", tickvals=xs, ticktext=disp, tickfont=dict(size=9))
    fig.update_xaxes(showgrid=False, showticklabels=False, row=1, col=1)
    fig.update_yaxes(showgrid=False, title_text="1 − similarity", title_font=dict(size=11), row=1, col=1)
    fig.update_xaxes(showgrid=False, tickangle=-60, range=[0, 10 * n], **tick, row=2, col=1)
    fig.update_yaxes(showgrid=False, autorange="reversed", **tick, row=2, col=1)
    fig.update_layout(
        title=title or "Clustered similarity heatmap",
        height=max(520, 14 * n + 260),
        margin=dict(l=8, r=8, t=56, b=8),
        showlegend=False,
    )
    return fig


def network_figure(
    info: pd.DataFrame,
    edges: pd.DataFrame,
    pos: dict[str, np.ndarray],
    clusters: pd.Series,
    colors: dict[int, str],
    cluster_name: dict[int, str],
    *,
    metric: str = "jaccard",
    title: str | None = None,
) -> go.Figure:
    """Spring-layout network: nodes sized by streams, coloured by cluster (≤3 hues + grey)."""
    fig = go.Figure()
    ex, ey, mx, my, mtext = [], [], [], [], []
    names = dict(zip(info["country"], info["country_name"], strict=False))
    for a, b, s in edges[["a", "b", "similarity"]].itertuples(index=False, name=None):
        (x0, y0), (x1, y1) = pos[a], pos[b]
        ex += [x0, x1, None]
        ey += [y0, y1, None]
        mx.append((x0 + x1) / 2)
        my.append((y0 + y1) / 2)
        mtext.append(f"{names.get(a, a)} – {names.get(b, b)}<br>{METRIC_SHORT.get(metric, metric)}: {s:.3f}")
    fig.add_trace(
        go.Scatter(
            x=ex, y=ey, mode="lines", line=dict(color=theme.AXIS, width=1), hoverinfo="skip", showlegend=False
        )
    )
    fig.add_trace(
        go.Scatter(
            x=mx,
            y=my,
            mode="markers",
            marker=dict(size=6, color="rgba(0,0,0,0)"),
            text=mtext,
            hovertemplate="%{text}<extra></extra>",
            showlegend=False,
        )
    )
    df = info[info["country"].isin(pos.keys())].copy()
    df["cluster"] = df["country"].map(clusters)
    smax = float(df["streams"].max()) if len(df) and df["streams"].max() > 0 else 1.0
    df["size"] = 8 + 22 * np.sqrt(df["streams"].fillna(0) / smax)
    df["x"] = [pos[c][0] for c in df["country"]]
    df["y"] = [pos[c][1] for c in df["country"]]
    # Named clusters first, then everything grey folded into one legend entry.
    groups: dict[str, list[int]] = {}
    for k in sorted(colors):
        label = cluster_name.get(k, str(k)) if colors[k] != theme.OTHER_COLOR else OTHER
        groups.setdefault(label, []).append(k)
    for label, ks in groups.items():
        sub = df[df["cluster"].isin(ks)]
        if sub.empty:
            continue
        fig.add_trace(
            go.Scatter(
                x=sub["x"],
                y=sub["y"],
                mode="markers+text",
                name=label,
                text=sub["country"].str.upper(),
                textposition="top center",
                textfont=dict(size=9, color=theme.INK_SECONDARY),
                marker=dict(size=sub["size"], color=colors[ks[0]], line=dict(color="#ffffff", width=1)),
                customdata=np.stack(
                    [sub["country_name"], sub["streams"].map(theme.fmt_int), sub["cluster"].astype(str)],
                    axis=1,
                ),
                hovertemplate="<b>%{customdata[0]}</b><br>Top 200 streams: %{customdata[1]}"
                "<br>Cluster %{customdata[2]}<extra></extra>",
            )
        )
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False, scaleanchor="x", scaleratio=1)
    fig.update_layout(
        title=title or "Strongest links", height=640, showlegend=True, margin=dict(l=8, r=8, t=96, b=8)
    )
    return fig


def _geo_layout(fig: go.Figure) -> None:
    fig.update_geos(
        showland=True,
        landcolor="#f2f2f2",
        showcountries=True,
        countrycolor="#ffffff",
        countrywidth=0.5,
        showocean=False,
        showlakes=False,
        lataxis_range=[-58, 85],
    )
    fig.update_layout(height=560, margin=dict(l=0, r=0, t=90, b=0))


def similarity_map_figure(
    info: pd.DataFrame, sims: pd.Series, focus: str, *, metric: str = "jaccard", title: str | None = None
) -> go.Figure:
    """Choropleth of similarity to ``focus`` (sequential); the focus country is drawn as a dark marker."""
    df = info[info["iso3"].notna()].copy()
    df["similarity"] = df["country"].map(sims)
    others = df[df["country"] != focus]
    label = METRIC_SHORT.get(metric, metric)
    hi = float(others["similarity"].max()) if others["similarity"].notna().any() else 1.0
    hi = hi if hi > 0 else 1.0
    hover = others["country_name"] + f"<br>{label}: " + others["similarity"].map("{:.3f}".format)
    fig = go.Figure(
        go.Choropleth(
            locations=others["iso3"],
            z=others["similarity"],
            zmin=0,
            zmax=hi,
            colorscale=theme.SEQUENTIAL_SCALE,
            colorbar=dict(title=dict(text=label, side="right")),
            text=hover,
            hovertemplate="%{text}<extra></extra>",
            marker_line_color="#ffffff",
            marker_line_width=0.5,
            name="",
        )
    )
    small = others[others["country"].isin(SMALL_COUNTRIES)]
    fig.add_trace(
        go.Scattergeo(
            lat=small["lat"],
            lon=small["lon"],
            text=hover[small.index],
            hovertemplate="%{text}<extra></extra>",
            mode="markers",
            marker=dict(
                size=9,
                color=small["similarity"],
                colorscale=theme.SEQUENTIAL_SCALE,
                cmin=0,
                cmax=hi,
                line=dict(color="#ffffff", width=1),
            ),
            showlegend=False,
            name="small countries",
        )
    )
    me = df[df["country"] == focus]
    fig.add_trace(
        go.Scattergeo(
            lat=me["lat"],
            lon=me["lon"],
            text=me["country_name"],
            hovertemplate="%{text} (selected)<extra></extra>",
            mode="markers",
            marker=dict(size=12, symbol="star", color=theme.INK, line=dict(color="#ffffff", width=1)),
            showlegend=False,
            name="selected",
        )
    )
    _geo_layout(fig)
    fig.update_layout(title=title or f"Similarity to {focus}", showlegend=False)
    return fig


def cluster_map_figure(
    info: pd.DataFrame,
    clusters: pd.Series,
    colors: dict[int, str],
    cluster_name: dict[int, str],
    *,
    title: str | None = None,
) -> go.Figure:
    """Choropleth coloured by cluster (≤3 hues, smaller clusters grey)."""
    df = info[info["iso3"].notna() & info["country"].isin(clusters.index)].copy()
    df["cluster"] = df["country"].map(clusters).astype(int)
    df["label"] = [
        cluster_name.get(k, str(k)) if colors[k] != theme.OTHER_COLOR else OTHER for k in df["cluster"]
    ]
    legend = list(dict.fromkeys(cluster_name.get(k, str(k)) if colors[k] != theme.OTHER_COLOR else OTHER
                                for k in sorted(colors)))  # fmt: skip
    legend = [lab for lab in legend if lab in set(df["label"])]
    color_of = {}
    for k in sorted(colors):
        lab = cluster_name.get(k, str(k)) if colors[k] != theme.OTHER_COLOR else OTHER
        color_of.setdefault(lab, colors[k])
    code = {lab: i for i, lab in enumerate(legend)}
    df["code"] = df["label"].map(code)
    scale = []
    for i, lab in enumerate(legend):
        scale += [[i / len(legend), color_of[lab]], [(i + 1) / len(legend), color_of[lab]]]
    if len(legend) == 1:
        scale = [[0, color_of[legend[0]]], [1, color_of[legend[0]]]]
    hover = df["country_name"] + "<br>Cluster " + df["cluster"].astype(str) + " · " + df["label"]
    fig = go.Figure()
    if legend:
        fig.add_trace(
            go.Choropleth(
                locations=df["iso3"],
                z=df["code"],
                zmin=-0.5,
                zmax=len(legend) - 0.5,
                colorscale=scale,
                showscale=False,
                text=hover,
                hovertemplate="%{text}<extra></extra>",
                marker_line_color="#ffffff",
                marker_line_width=0.5,
                name="",
            )
        )
    small = df[df["country"].isin(SMALL_COUNTRIES)]
    fig.add_trace(
        go.Scattergeo(
            lat=small["lat"],
            lon=small["lon"],
            text=hover[small.index],
            hovertemplate="%{text}<extra></extra>",
            mode="markers",
            marker=dict(
                size=9, color=[color_of[lab] for lab in small["label"]], line=dict(color="#fff", width=1)
            ),
            showlegend=False,
            name="small countries",
        )
    )
    for lab in legend:
        fig.add_trace(
            go.Scattergeo(
                lat=[None],
                lon=[None],
                mode="markers",
                marker=dict(size=11, symbol="square", color=color_of[lab]),
                name=lab,
                showlegend=True,
                hoverinfo="skip",
            )
        )
    _geo_layout(fig)
    fig.update_layout(title=title or "Countries by cluster", showlegend=True)
    return fig


def trend_frame(trend_df: pd.DataFrame, keys: Sequence[str], min_coverage: float = 0.0) -> pd.DataFrame:
    """Rows of ``trend_df`` for the wanted pair keys; periods below ``min_coverage`` are dropped."""
    df = trend_df.copy()
    df["pair"] = [pair_key(a, b) for a, b in zip(df["country_a"], df["country_b"], strict=True)]
    df = df[df["pair"].isin(keys) & (df["min_coverage"] >= min_coverage)]
    df["period"] = pd.to_datetime(df["period"])
    return df.sort_values(["pair", "period"]).reset_index(drop=True)


def trend_figure(
    df: pd.DataFrame,
    keys: Sequence[str],
    names: dict[str, str],
    *,
    metric: str = "jaccard",
    title: str | None = None,
) -> go.Figure:
    """One line per pair (≤8, colour follows the pair's position in ``keys``)."""
    keys = list(keys)[:MAX_PAIRS]
    cmap = theme.color_map(keys)
    label = METRIC_SHORT.get(metric, metric)
    fig = go.Figure()
    for k in keys:
        sub = df[df["pair"] == k]
        if sub.empty:
            continue
        fig.add_trace(
            go.Scatter(
                x=sub["period"],
                y=sub[metric],
                mode="lines+markers",
                name=pair_label(k, names),
                line=dict(color=cmap[k], width=2),
                marker=dict(size=5, color=cmap[k]),
                customdata=np.stack([sub["period_label"], sub["n_shared"]], axis=1),
                hovertemplate=f"{pair_label(k, names)}<br>%{{customdata[0]}}<br>{label}: %{{y:.3f}}"
                "<br>Shared tracks: %{customdata[1]}<extra></extra>",
            )
        )
    fig.update_yaxes(title_text=label, rangemode="tozero")
    fig.update_xaxes(title_text=None)
    fig.update_layout(
        title=title or f"{label} similarity over time",
        height=460,
        hovermode="closest",
        margin=dict(l=8, r=8, t=96, b=8),
    )
    return fig
