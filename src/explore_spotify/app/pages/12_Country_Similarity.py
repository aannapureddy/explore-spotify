"""Page 12: Country Similarity - which countries share musical taste?"""

from __future__ import annotations

import pandas as pd
import streamlit as st

from explore_spotify.analytics import similarity as sim
from explore_spotify.app.common import page_setup, plot, query_df, require_data
from explore_spotify.viz.theme import fmt_int

page_setup(
    "Country Similarity",
    "Which countries share musical taste? Overlap of Top 200 track sets, clustered (Spotify Charts 2017–21).",
    icon="🧬",
)
require_data(["similarity_country_periods"], hint="explore-spotify ingest charts")

# ----------------------------------------------------------------------------------------- controls
with st.sidebar:
    st.header("Similarity")
    grain = st.radio(
        "Period", list(sim.GRAINS), format_func=sim.GRAINS.get, horizontal=True, index=1, key="sim_grain"
    )
    metric = st.radio("Measure", list(sim.METRICS), format_func=sim.METRICS.get, key="sim_metric")
    min_cov = st.slider(
        "Min. chart-day coverage",
        0.0,
        1.0,
        sim.DEFAULT_MIN_COVERAGE,
        0.05,
        format="%.2f",
        help="Share of the period's chart days a country must have. Late starters and gappy charts have "
        "smaller track sets, which lowers their Jaccard similarity to everyone.",
        key="sim_min_cov",
    )
    include_global = st.checkbox("Include the Global chart", value=False, key="sim_global")
    auto_cut = st.checkbox(
        "Auto cluster cut",
        value=True,
        help=f"Cut the tree just deep enough to get {sim.MAX_HUES} clusters of 2+ countries "
        "(average linkage splits off one-country outliers first).",
        key="sim_auto_k",
    )
    manual_k = None
    if not auto_cut:
        manual_k = st.slider("Clusters (tree cut)", 2, sim.MAX_CLUSTERS, 6, key="sim_k")
    st.caption(f"The {sim.MAX_HUES} largest clusters get a colour; smaller ones and outliers are grey.")

periods = query_df(sim.PERIODS_SQL, [grain])
periods["period"] = pd.to_datetime(periods["period"]).dt.date
if periods.empty:
    st.info("No periods available.")
    st.stop()
labels = dict(zip(periods["period"], periods["period_label"], strict=True))
if len(periods) > 1:
    period = st.select_slider(
        "Period",
        options=list(periods["period"]),
        value=periods["period"].iloc[-2] if grain == "quarter" else periods["period"].iloc[-1],
        format_func=labels.get,
        key=f"sim_period_{grain}",
    )
else:
    period = periods["period"].iloc[0]
period_label = labels[period]

info_all = query_df(sim.COUNTRIES_SQL, [grain, period])
info = sim.select_countries(info_all, min_cov, include_global)
names = dict(zip(info_all["country"], info_all["country_name"], strict=True))
dropped = sorted(set(info_all["country"]) - set(info["country"]) - {"global"})
if len(info) < 3:
    st.warning(
        f"Only {len(info)} countries pass the coverage filter in {period_label}; lower it or pick another "
        "period."
    )
    st.stop()

pair_df = query_df(sim.PAIRS_SQL, [grain, period])
countries = list(info["country"])
matrix = sim.similarity_matrix(pair_df, countries, metric)
z = sim.linkage(matrix)
order = sim.leaf_order(matrix, z)
n_clusters = manual_k or sim.auto_n_clusters(z)
clusters = sim.cluster_labels(matrix, z, n_clusters, order)
colors = sim.cluster_colors(clusters)
cluster_name = sim.cluster_names(clusters, info)
mlabel = sim.METRIC_SHORT[metric]

# --------------------------------------------------------------------------------------------- KPIs
best = sim.top_pairs(matrix, 1)
distinct = sim.distinctiveness(matrix)
c1, c2, c3, c4 = st.columns(4)
c1.metric("Countries compared", f"{len(countries)}", f"{len(dropped)} below coverage", delta_color="off")
c2.metric(
    "Most similar pair",
    f"{names[best['a'].iloc[0]]} – {names[best['b'].iloc[0]]}",
    f"{mlabel} {best['similarity'].iloc[0]:.2f}",
    delta_color="off",
)
c3.metric(
    "Most distinctive taste",
    names[distinct.index[0]],
    f"mean {mlabel} {distinct.iloc[0]:.2f}",
    delta_color="off",
)
c4.metric("Median pair similarity", f"{sim.top_pairs(matrix, len(matrix) ** 2)['similarity'].median():.3f}")
if dropped:
    st.caption(
        f"Left out for low chart-day coverage in {period_label}: "
        + ", ".join(names[c] for c in dropped)
        + "."
    )

# ------------------------------------------------------------------------------------------ heatmap
st.subheader("Clustered heatmap")
fig = sim.clustered_heatmap_figure(
    matrix,
    z,
    clusters,
    colors,
    names,
    metric=metric,
    n_clusters=n_clusters,
    title=f"{mlabel} similarity of Top 200s · {period_label} · average-linkage clustering on 1 − similarity",
)
plot(fig)
st.caption(
    "Rows and columns follow the dendrogram above (scipy average linkage, optimal leaf ordering). The dotted "
    f"line is the cut into {n_clusters} clusters; branches inside one coloured cluster share its colour. "
    "The diagonal (a country with itself) is blank."
)
with st.expander("Data"):
    st.dataframe(
        matrix.loc[order, order].rename(index=names, columns=names).round(3),
        width="stretch",
    )
    members = info.assign(cluster=info["country"].map(clusters))
    members["cluster_name"] = members["cluster"].map(cluster_name)
    st.dataframe(
        members.sort_values(["cluster", "country_name"])[
            ["cluster_name", "country_name", "region", "n_tracks", "streams", "coverage"]
        ],
        hide_index=True,
        width="stretch",
    )

# ------------------------------------------------------------------------------------------ network
st.subheader("Network of strongest links")
k = st.slider("Links per country (top-k most similar)", 1, 6, 2, key="sim_topk")
edges = sim.top_k_edges(matrix, k)
pos = sim.network_layout(countries, edges, matrix)
fig = sim.network_figure(
    info,
    edges,
    pos,
    clusters,
    colors,
    cluster_name,
    metric=metric,
    title=f"Each country linked to its {k} most similar · {period_label} · node size = Top 200 streams",
)
plot(fig)
st.caption("Spring layout weighted by similarity: tightly linked countries pull together. Hover a link's "
           "midpoint for its similarity.")  # fmt: skip
with st.expander("Data"):
    st.dataframe(
        edges.assign(a=edges["a"].map(names), b=edges["b"].map(names)).rename(
            columns={"a": "country A", "b": "country B", "rank": "best rank (1 = closest)"}
        ),
        hide_index=True,
        width="stretch",
    )

# ---------------------------------------------------------------------------------------------- map
st.subheader("Map")
mc1, mc2 = st.columns([2, 3])
default_focus = "us" if "us" in countries else countries[0]
if st.session_state.get("sim_focus") not in countries:
    st.session_state["sim_focus"] = default_focus
focus = mc1.selectbox("Country", countries, format_func=lambda c: names.get(c, c), key="sim_focus")
map_mode = mc2.radio("Colour by", ["Similarity to country", "Cluster"], horizontal=True, key="sim_map_mode")
sims = sim.similarity_to(matrix, focus)
if map_mode == "Cluster":
    fig = sim.cluster_map_figure(
        info, clusters, colors, cluster_name, title=f"Taste clusters · {mlabel} · {period_label}"
    )
else:
    fig = sim.similarity_map_figure(
        info,
        sims,
        focus,
        metric=metric,
        title=f"{mlabel} similarity to {names.get(focus, focus)} · {period_label}",
    )
plot(fig)
with st.expander("Data"):
    st.dataframe(
        pd.DataFrame(
            {
                "country": [names.get(c, c) for c in sims.index],
                f"{mlabel} similarity to {names.get(focus, focus)}": sims.round(4).to_numpy(),
                "cluster": [cluster_name[clusters[c]] for c in sims.index],
            }
        ),
        hide_index=True,
        width="stretch",
    )

# -------------------------------------------------------------------------------------- pair trend
st.subheader("Similarity over time")
trend_grain = "quarter" if grain == "all" else grain
all_pairs = [sim.pair_key(a, b) for i, a in enumerate(countries) for b in countries[i + 1 :]]
picked = st.multiselect(
    f"Country pairs (up to {sim.MAX_PAIRS})",
    sorted(all_pairs, key=lambda p: sim.pair_label(p, names)),
    default=sim.default_pairs(matrix, focus),
    format_func=lambda p: sim.pair_label(p, names),
    max_selections=sim.MAX_PAIRS,
    key=f"sim_pairs_{focus}",
)
if not picked:
    st.info("Pick at least one pair.")
else:
    involved = sorted({c for p in picked for c in p.split("|")})
    tdf = sim.trend_frame(query_df(sim.TREND_SQL, [trend_grain, involved, involved]), picked, min_cov)
    fig = sim.trend_figure(
        tdf,
        picked,
        names,
        metric=metric,
        title=f"{mlabel} similarity by {sim.GRAINS[trend_grain].lower()}",
    )
    plot(fig)
    st.caption(
        "Periods where either country is below the coverage threshold are left out (gaps in the line)."
    )
    with st.expander("Data"):
        st.dataframe(
            tdf.assign(pair=tdf["pair"].map(lambda p: sim.pair_label(p, names)))[
                ["pair", "period_label", "n_shared", "jaccard", "cosine", "min_coverage"]
            ],
            hide_index=True,
            width="stretch",
        )

# ----------------------------------------------------------------------------------- shared tracks
st.subheader("What do they share?")
pair_options = picked or all_pairs[:1]
pair = st.selectbox(
    "Pair", pair_options, format_func=lambda p: sim.pair_label(p, names), key="sim_shared_pair"
)
if pair:
    a, b = pair.split("|")
    shared = query_df(sim.SHARED_TRACKS_SQL, [b, grain, period, a, 20])
    row = pair_df[(pair_df["country_a"] == a) & (pair_df["country_b"] == b)]
    if not row.empty:
        r = row.iloc[0]
        st.markdown(
            f"**{names[a]}** charted {fmt_int(r.n_a)} tracks and **{names[b]}** {fmt_int(r.n_b)} in "
            f"{period_label}; {fmt_int(r.n_shared)} are shared (Jaccard {r.jaccard:.3f}, "
            f"cosine {r.cosine:.3f})."
        )
    st.dataframe(
        shared.rename(
            columns={
                "streams_a": f"streams {names[a]}",
                "streams_b": f"streams {names[b]}",
                "days_a": f"days {names[a]}",
                "days_b": f"days {names[b]}",
            }
        ),
        hide_index=True,
        width="stretch",
    )
    st.caption("Top 20 shared tracks, ranked by the smaller of the two countries' streams.")
