"""Audio Feature Lab: distributions by genre, feature correlations, radar comparisons and a PCA map."""

from __future__ import annotations

import plotly.graph_objects as go
import streamlit as st

from explore_spotify.analytics import featurelab as fl
from explore_spotify.app.common import get_con, page_setup, plot, query_df, require_data
from explore_spotify.config import get_settings
from explore_spotify.viz import theme

page_setup(
    "Audio Feature Lab",
    "Distributions, correlations and a 2-D map of the audio-feature space (~90k tracks, 114 genres).",
    icon="🎛️",
)
require_data(["track_features", "track_genres"], hint="explore-spotify ingest tracks")

DB = str(get_settings().database)
LEGEND_TOP = 90  # top margin that fits the title above a horizontal legend
LABELS = fl.FEATURES


@st.cache_data(show_spinner=False, ttl=600)
def cached(fn: str, db_path: str, *args):
    """Run ``featurelab.<fn>(con, *args)`` with Streamlit caching keyed on the database and arguments."""
    return getattr(fl, fn)(get_con().cursor(), *args)


@st.cache_data(show_spinner="Computing PCA…", ttl=3600)
def projection(db_path: str) -> fl.Projection:
    return fl.pca_projection(get_con().cursor())


def flabel(f: str) -> str:
    return LABELS.get(f, f)


genre_df = query_df("SELECT genre, n_tracks FROM featurelab_genre_fingerprint ORDER BY n_tracks DESC, genre")
ALL_GENRES = sorted(genre_df["genre"].tolist())


def defaults(preferred: list[str], k: int) -> list[str]:
    picked = [g for g in preferred if g in ALL_GENRES][:k]
    return picked or genre_df["genre"].head(k).tolist()


tab_dist, tab_corr, tab_cmp, tab_map = st.tabs(["Distributions", "Correlations", "Compare", "Map"])

# ------------------------------------------------------------------------------------- distributions
with tab_dist:
    c1, c2, c3 = st.columns([1, 3, 1])
    feature = c1.selectbox("Feature", list(LABELS), format_func=flabel, key="dist_feature")
    picked = c2.multiselect(
        "Genres (up to 8)",
        ALL_GENRES,
        default=defaults(["pop", "rock", "hip-hop", "classical", "edm", "jazz"], 6),
        max_selections=8,
        key="dist_genres",
    )
    style = c3.radio("Style", ["Box", "Violin"], horizontal=True, key="dist_style")

    colors = theme.color_map(picked)
    if picked:
        values = cached("feature_values", DB, feature, tuple(picked))
        fig = go.Figure()
        for g in picked:
            v = values.loc[values["genre"] == g]
            common = dict(
                x=v["genre"].astype(str),
                y=v["value"],
                name=g,
                marker_color=colors[g],
                line=dict(width=1.5),
            )
            if style == "Violin":
                fig.add_trace(go.Violin(**common, box_visible=True, meanline_visible=True, points=False))
            else:
                fig.add_trace(go.Box(**common, boxmean=True, boxpoints="outliers", marker_size=3))
        fig.update_layout(
            title=f"{flabel(feature)} by genre",
            showlegend=False,
            xaxis=dict(categoryorder="array", categoryarray=picked, title=None),
            yaxis_title=flabel(feature),
            height=440,
        )
        plot(fig)
        with st.expander("Data"):
            summary = (
                values.groupby("genre", observed=True)["value"]
                .describe()
                .reset_index()
                .rename(columns={"count": "tracks"})
            )
            st.dataframe(summary, hide_index=True)
    else:
        st.info("Pick at least one genre.")

    ranking = cached("genre_ranking", DB, feature)
    if not ranking.empty:
        bar_colors = [colors.get(g, theme.OTHER_COLOR) for g in ranking["genre"]]
        fig = go.Figure()
        fig.add_trace(
            go.Bar(
                x=ranking["genre"],
                y=ranking["q75"] - ranking["q25"],
                base=ranking["q25"],
                marker_color=bar_colors,
                opacity=0.35,
                name="Inter-quartile range",
                customdata=ranking[["q25", "q75"]].to_numpy(),
                hovertemplate="%{x}<br>IQR %{customdata[0]:.3g} – %{customdata[1]:.3g}<extra></extra>",
            )
        )
        fig.add_trace(
            go.Scatter(
                x=ranking["genre"],
                y=ranking["mean"],
                mode="markers",
                marker=dict(color=bar_colors, size=6),
                name="Mean",
                customdata=ranking[["n", "median"]].to_numpy(),
                hovertemplate=(
                    "%{x}<br>mean %{y:.3g} · median %{customdata[1]:.3g}<br>%{customdata[0]:,} tracks"
                    "<extra></extra>"
                ),
            )
        )
        fig.update_layout(
            title=f"All {len(ranking)} genres ranked by mean {flabel(feature).lower()} (bar = IQR)",
            xaxis=dict(
                categoryorder="array",
                categoryarray=ranking["genre"],
                tickmode="linear",
                tickangle=-90,
                tickfont_size=9,
            ),
            yaxis_title=flabel(feature),
            showlegend=False,
            bargap=0.35,
            height=500,
        )
        plot(fig)
        st.caption("Dot = mean, bar = 25th–75th percentile. Selected genres are coloured; the rest are grey.")
        with st.expander("Data"):
            st.dataframe(ranking, hide_index=True)

# -------------------------------------------------------------------------------------- correlations
with tab_corr:
    c1, c2, c3 = st.columns([3, 1, 1])
    feats = c1.multiselect(
        "Features", list(LABELS), default=fl.CORR_FEATURES, format_func=flabel, key="corr_features"
    )
    genre = c2.selectbox("Genre", ["All genres", *ALL_GENRES], key="corr_genre")
    method = c3.radio("Method", ["pearson", "spearman"], horizontal=True, key="corr_method")
    if len(feats) < 2:
        st.info("Pick at least two features.")
    else:
        g = None if genre == "All genres" else genre
        matrix = cached("correlation_matrix", DB, tuple(feats), g, method)
        names = [flabel(f) for f in matrix.columns]
        fig = go.Figure(
            go.Heatmap(
                z=matrix.to_numpy(),
                x=names,
                y=names,
                zmin=-1,
                zmax=1,
                zmid=0,
                colorscale=theme.DIVERGING_SCALE,
                text=matrix.round(2).to_numpy(),
                texttemplate="%{text}",
                textfont_size=10,
                hovertemplate="%{y} × %{x}<br>r = %{z:.3f}<extra></extra>",
                colorbar=dict(title="r", thickness=12),
            )
        )
        fig.update_layout(
            title=f"{method.title()} correlation of audio features — {genre}",
            yaxis=dict(autorange="reversed"),
            height=max(380, 42 * len(feats) + 120),
        )
        plot(fig)
        pairs = fl.correlation_pairs(matrix)
        if not pairs.empty:
            top = pairs.iloc[0]
            st.caption(
                f"Strongest pair: **{flabel(top.feature_a)}** × **{flabel(top.feature_b)}** "
                f"(r = {top.r:.2f})."
            )
        with st.expander("Data"):
            st.dataframe(pairs, hide_index=True)

# ------------------------------------------------------------------------------------------- compare
with tab_cmp:
    c1, c2 = st.columns([1, 3])
    kind = c1.radio("Compare", ["genre", "artist", "track"], horizontal=True, format_func=str.title)
    if kind == "genre":
        options = dict(zip(ALL_GENRES, ALL_GENRES, strict=True))
        default_ids = defaults(["classical", "edm", "hip-hop"], 3)
    else:
        q = c2.text_input(f"Search {kind}s", key=f"cmp_q_{kind}", placeholder="type a name…")
        found = cached("search_tracks" if kind == "track" else "search_artists", DB, q, 50)
        options = dict(zip(found["id"], found["label"], strict=True))
        default_ids = list(found["id"].head(2))
    sel_key = f"cmp_sel_{kind}"
    previous = st.session_state.get(sel_key, [])
    seen = st.session_state.setdefault("cmp_labels", {})
    seen.update(options)
    for i in previous:  # keep earlier picks selectable (with their labels) after a new search
        options.setdefault(i, seen.get(i, i))
    chosen = st.multiselect(
        f"{kind.title()}s (up to 3)",
        list(options),
        default=[i for i in (previous or default_ids) if i in options],
        format_func=lambda i: options.get(i, i),
        max_selections=3,
        key=sel_key,
    )
    profiles = cached("radar_profiles", DB, kind, tuple(chosen))
    if profiles.empty:
        st.info(f"Pick up to three {kind}s to compare.")
    else:
        axes = [flabel(f) for f in fl.RADAR_FEATURES]
        colors = theme.color_map(profiles["label"].tolist(), max_series=3)
        fig = go.Figure()
        for _, row in profiles.iterrows():
            r = [row[f"{f}_scaled"] for f in fl.RADAR_FEATURES]
            raw = [row[f] for f in fl.RADAR_FEATURES]
            fig.add_trace(
                go.Scatterpolar(
                    r=[*r, r[0]],
                    theta=[*axes, axes[0]],
                    customdata=[*raw, raw[0]],
                    name=row["label"],
                    line=dict(color=colors[row["label"]], width=2),
                    fill="toself",
                    opacity=0.75,
                    hovertemplate="%{theta}: %{customdata:.3g} (scaled %{r:.2f})<extra>"
                    + row["label"]
                    + "</extra>",
                )
            )
        fig.update_layout(
            title=f"Audio profile of {len(profiles)} {kind}{'s' if len(profiles) > 1 else ''}",
            polar=dict(radialaxis=dict(range=[0, 1], tickfont_size=9), bgcolor="rgba(0,0,0,0)"),
            margin=dict(t=LEGEND_TOP, b=40),
            height=560,
        )
        plot(fig)
        st.caption(
            "Tempo and loudness are min-max scaled to 0..1 over all tracks; the other features are already "
            "0..1. Artist and genre profiles are means over their tracks."
        )
        with st.expander("Data"):
            st.dataframe(profiles[["label", "n_tracks", *fl.RADAR_FEATURES]], hide_index=True)

# ----------------------------------------------------------------------------------------------- map
with tab_map:
    c1, c2, c3 = st.columns([1, 2, 1])
    families = {
        k: [g for g in v if g in ALL_GENRES]
        for k, v in fl.GENRE_FAMILIES.items()
        if any(g in ALL_GENRES for g in v)
    }
    family = c1.selectbox("Genre family", [*families, "Custom"], key="map_family")
    if family == "Custom":
        highlight = c2.multiselect(
            "Highlight genres (up to 3)",
            ALL_GENRES,
            default=defaults(["classical", "edm", "metal"], 3),
            max_selections=3,
            key="map_custom",
        )
    else:
        highlight = families[family]
        c2.markdown("Highlighted: " + ", ".join(f"`{g}`" for g in highlight))
    n_points = c3.select_slider("Points", [5_000, 10_000, 15_000, 25_000], value=15_000, key="map_n")

    proj = projection(DB)
    if proj.points.empty:
        st.info("Not enough tracks with complete features for a PCA map.")
    else:
        sample = fl.map_sample(get_con().cursor(), proj.points, highlight, n=n_points, seed=0)
        hue = {g: theme.CATEGORICAL[i] for i, g in enumerate(highlight)}
        fig = go.Figure()
        for group in [fl.OTHER, *highlight]:  # grey first so highlights sit on top
            d = sample[sample["group"] == group]
            if d.empty:
                continue
            other = group == fl.OTHER
            fig.add_trace(
                go.Scattergl(
                    x=d["pc1"],
                    y=d["pc2"],
                    mode="markers",
                    name=f"{group} ({len(d):,})",
                    marker=dict(
                        size=3 if other else 4,
                        color=theme.OTHER_COLOR if other else hue[group],
                        opacity=0.25 if other else 0.7,
                    ),
                    customdata=d[["name", "artist", "genres"]].to_numpy(),
                    hovertemplate=(
                        "<b>%{customdata[0]}</b><br>%{customdata[1]}<br>%{customdata[2]}<extra></extra>"
                    ),
                )
            )
        e1, e2 = proj.explained
        fig.update_layout(
            title=f"PCA map of the audio-feature space ({len(sample):,} of {len(proj.points):,} tracks)",
            xaxis_title=f"PC1 ({e1:.0%} of variance)",
            yaxis_title=f"PC2 ({e2:.0%} of variance)",
            legend=dict(itemsizing="constant"),
            margin=dict(t=LEGEND_TOP),
            height=620,
        )
        plot(fig)
        st.caption(
            "PCA is fit on all tracks using standardised "
            + ", ".join(flabel(f).lower() for f in fl.PCA_FEATURES)
            + ". Highlighted genres are always shown; the rest is a random sample. "
            "A track in several highlighted genres takes the first one's colour."
        )
        load = proj.loadings.assign(feature=lambda d: d["feature"].map(flabel)).set_index("feature")
        fig = go.Figure(
            go.Heatmap(
                z=load.to_numpy().T,
                x=load.index,
                y=["PC1", "PC2"],
                zmid=0,
                colorscale=theme.DIVERGING_SCALE,
                text=load.round(2).to_numpy().T,
                texttemplate="%{text}",
                hovertemplate="%{y} · %{x}: %{z:.3f}<extra></extra>",
                colorbar=dict(title="weight", thickness=12),
            )
        )
        fig.update_layout(
            title="What the axes mean: component loadings", yaxis=dict(autorange="reversed"), height=240
        )
        plot(fig)
        with st.expander("Data"):
            st.dataframe(
                sample[["track_id", "name", "artist", "genres", "group", "pc1", "pc2"]], hide_index=True
            )
            st.dataframe(proj.loadings, hide_index=True)
