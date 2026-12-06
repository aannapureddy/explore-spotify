"""Song Similarity: 'songs like X' by cosine similarity over standardised audio features."""

from __future__ import annotations

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from explore_spotify.analytics import songsim as ss
from explore_spotify.app.common import get_con, page_setup, plot, require_data, row_count
from explore_spotify.config import get_settings
from explore_spotify.viz import theme

page_setup(
    "Song Similarity",
    "Nearest neighbours in standardised audio-feature space "
    "(DuckDB array_cosine_similarity over ~90k tracks).",
    icon="🧭",
)
require_data(["songsim_vectors"], hint="explore-spotify ingest tracks PATH\nexplore-spotify build")

DB = str(get_settings().database)


@st.cache_data(show_spinner=False, ttl=600)
def cached(fn: str, db_path: str, *args):
    """Run ``songsim.<fn>(con, *args)`` with Streamlit caching keyed on the database and arguments."""
    return getattr(ss, fn)(get_con().cursor(), *args)


def label(row) -> str:
    return f"{row['name']} — {row['artists']}"


def options_for(text: str, keep: list[str]) -> dict[str, str]:
    """track_id -> label for the search results plus any ids that are already selected."""
    found = cached("search_tracks", DB, text, 50)
    kept = cached("tracks", DB, tuple(keep)) if keep else found.iloc[0:0]
    both = pd.concat([kept, found]).drop_duplicates("track_id")
    return {r["track_id"]: label(r) for _, r in both.iterrows()}


# ----------------------------------------------------------------------------------------- sidebar
with st.sidebar:
    st.subheader("Similarity settings")
    k = st.slider("Results", 5, 50, 15, step=5, key="k")
    metric = st.radio(
        "Rank by",
        list(ss.METRICS),
        format_func=ss.METRICS.get,
        key="metric",
        help="Cosine compares the direction of the standardised vectors, so a more extreme track with the "
        "same character can rank high; Euclidean also requires similar magnitudes.",
    )
    same_genre = st.checkbox("Same genre only", key="same_genre", help="Share at least one genre with a seed")
    exclude_artist = st.checkbox("Exclude seed artists", value=True, key="exclude_artist")
    pop = st.slider("Popularity", 0, 100, (0, 100), key="pop")
    popularity = None if pop == (0, 100) else (int(pop[0]), int(pop[1]))
    with st.expander("Feature weights", expanded=False):
        st.caption("0 ignores a feature; 2 counts it double. Key and mode are off by default.")
        weights = {
            f: st.slider(lbl, 0.0, 3.0, ss.DEFAULT_WEIGHTS[f], step=0.25, key=f"w_{f}")
            for f, lbl in ss.FEATURES.items()
        }
WEIGHTS = tuple(sorted(weights.items()))


# ------------------------------------------------------------------------------------------ render
def diff_heatmap(diffs: pd.DataFrame, recs: pd.DataFrame, seed_name: str) -> go.Figure:
    names = dict(zip(recs["track_id"], recs.apply(label, axis=1), strict=True))
    mat = diffs.pivot(index="track_id", columns="label", values="diff").reindex(recs["track_id"])
    mat = mat[[ss.FEATURES[f] for f in ss.EXPLAIN_FEATURES]]
    m = max(float(np.nanmax(np.abs(mat.to_numpy()))), 0.5)
    fig = go.Figure(
        go.Heatmap(
            z=mat.to_numpy(),
            x=mat.columns,
            y=[names[t] for t in mat.index],
            colorscale=theme.DIVERGING_SCALE,
            zmid=0,
            zmin=-m,
            zmax=m,
            colorbar=dict(title="σ vs seed"),
            hovertemplate="%{y}<br>%{x}: %{z:+.2f} σ<extra></extra>",
        )
    )
    fig.update_yaxes(autorange="reversed")
    fig.update_layout(
        title=f"How each recommendation differs from {seed_name} (standard deviations)",
        height=max(320, 26 * len(mat) + 120),
    )
    return fig


def diff_bars(d: pd.DataFrame, rec_name: str, seed_name: str) -> go.Figure:
    m = max(float(d["diff"].abs().max()), 0.5)
    fig = go.Figure(
        go.Bar(
            x=d["diff"],
            y=d["label"],
            orientation="h",
            marker=dict(color=d["diff"], colorscale=theme.DIVERGING_SCALE, cmid=0, cmin=-m, cmax=m),
            hovertemplate="%{y}: %{x:+.2f} σ<extra></extra>",
        )
    )
    fig.update_xaxes(range=[-m * 1.1, m * 1.1], title="← lower than seed · σ · higher than seed →")
    fig.update_yaxes(autorange="reversed")
    fig.update_layout(title=f"{rec_name} vs {seed_name}", height=380)
    return fig


def radar(rows: dict[str, pd.DataFrame], seed_label: str) -> tuple[go.Figure, pd.DataFrame]:
    prof = ss.radar_profiles(get_con().cursor(), rows)
    fig = go.Figure()
    colors = [theme.OTHER_COLOR, *theme.CATEGORICAL[:3]]  # seed in neutral grey + at most 3 hues
    for color, (series, g) in zip(colors, prof.groupby("series", sort=False), strict=False):
        is_seed = series == seed_label
        fig.add_trace(
            go.Scatterpolar(
                r=[*g["value"], g["value"].iloc[0]],
                theta=[*g["label"], g["label"].iloc[0]],
                name=series,
                line=dict(color=color, width=3 if is_seed else 2, dash="dash" if is_seed else "solid"),
                customdata=[*g["raw"], g["raw"].iloc[0]],
                hovertemplate="%{theta}: %{customdata:.3g}<extra>" + series + "</extra>",
            )
        )
    fig.update_layout(
        title="Audio profile: seed vs top 3",
        polar=dict(radialaxis=dict(range=[0, 1], showticklabels=False)),
        height=440,
    )
    return fig, prof


def show_results(seeds: pd.DataFrame, recs: pd.DataFrame, seed_name: str, key: str) -> None:
    """Results table + explanation charts for one recommendation run."""
    if recs.empty:
        st.info("No tracks match these filters — widen the popularity range or untick 'Same genre only'.")
        return
    seed_vec = ss.centroid(seeds)
    seed_key = (seeds["key"].iloc[0], seeds["mode"].iloc[0]) if len(seeds) == 1 else None
    table = pd.DataFrame(
        {
            "#": range(1, len(recs) + 1),
            "Track": recs["name"],
            "Artists": recs["artists"],
            "Genres": recs["genres"].map(", ".join),
            "Popularity": recs["popularity"],
            "Similarity": recs["similarity"],
            "Distance": recs["distance"].round(2),
            "Why": ss.explain(seed_vec, recs, dict(WEIGHTS), seed_key),
            "Key": [ss.key_name(a, b) for a, b in zip(recs["key"], recs["mode"], strict=True)],
            "Tempo": recs["tempo"].round(0),
        }
    )
    st.dataframe(
        table,
        hide_index=True,
        width="stretch",
        column_config={
            "Similarity": st.column_config.ProgressColumn(
                "Similarity", min_value=0.0, max_value=1.0, format="%.3f"
            ),
            "Popularity": st.column_config.NumberColumn(format="%d"),
        },
    )

    diffs = ss.feature_diffs(seed_vec, recs)
    left, right = st.columns([3, 2])
    with left:
        names = dict(zip(recs["track_id"], recs.apply(label, axis=1), strict=True))
        pick = st.selectbox(
            "Explain recommendation", list(names), format_func=names.get, key=f"{key}_explain"
        )
        plot(
            diff_bars(
                diffs[diffs["track_id"] == pick], recs.set_index("track_id").loc[pick, "name"], seed_name
            )
        )
    with right:
        top3 = recs.head(3)
        rows = {seed_name: seeds} | {
            f"#{i + 1} {r['name']}": top3.iloc[[i]] for i, (_, r) in enumerate(top3.iterrows())
        }
        fig, prof = radar(rows, seed_name)
        plot(fig)
    plot(diff_heatmap(diffs, recs, seed_name))
    with st.expander("Data"):
        st.dataframe(
            diffs.pivot(index="track_id", columns="label", values="diff")
            .reindex(recs["track_id"])
            .rename(index=names)
            .round(2),
            width="stretch",
        )
        st.dataframe(prof, hide_index=True, width="stretch")


tab_one, tab_blend, tab_me = st.tabs(["Songs like…", "Blend", "More like my top tracks"])

# ----------------------------------------------------------------------------------------- one seed
with tab_one:
    c1, c2 = st.columns([1, 2])
    text = c1.text_input("Search title / artist", key="seed_search", placeholder="e.g. bohemian queen")
    opts = options_for(text, [])
    if not opts:
        st.info(f"No track matches “{text}”.")
    else:
        seed_id = c2.selectbox("Seed track", list(opts), format_func=opts.get, key="seed")
        seeds = cached("tracks", DB, (seed_id,))
        recs = cached(
            "similar_to", DB, (seed_id,), k, WEIGHTS, same_genre, exclude_artist, popularity, metric
        )
        s = seeds.iloc[0]
        st.caption(
            f"**{label(s)}** · {', '.join(s['genres']) or 'no genre'} · {ss.key_name(s['key'], s['mode'])}"
            f" · {s['tempo']:.0f} BPM · popularity {s['popularity']}"
        )
        show_results(seeds, recs, s["name"], "one")

# ------------------------------------------------------------------------------------------- blend
with tab_blend:
    st.caption("Pick 2–3 tracks; recommendations sit near the centre of their feature vectors.")
    c1, c2 = st.columns([1, 2])
    btext = c1.text_input("Search title / artist", key="blend_search")
    if "blend_seeds" not in st.session_state:
        st.session_state["blend_seeds"] = cached("search_tracks", DB, "", 2)["track_id"].tolist()
    bopts = options_for(btext, list(st.session_state["blend_seeds"]))
    picked = c2.multiselect(
        "Seed tracks", list(bopts), format_func=bopts.get, max_selections=3, key="blend_seeds"
    )
    if len(picked) < 2:
        st.info("Select at least two tracks to blend.")
    else:
        seeds = cached("tracks", DB, tuple(picked))
        recs = cached(
            "similar_to", DB, tuple(picked), k, WEIGHTS, same_genre, exclude_artist, popularity, metric
        )
        show_results(seeds, recs, "Blend centroid", "blend")

# ------------------------------------------------------------------------------------ personal data
with tab_me:
    if row_count("plays") == 0:
        st.info(
            "This section uses your own streaming history, and none is loaded. Import it with "
            "`explore-spotify ingest history PATH` to get recommendations near the centre of your "
            "top 20 tracks.",
            icon="🔒",
        )
    else:
        st.caption("🔒 Computed on the fly from your private history (`plays_enriched`); nothing is stored.")
        top, recs = cached("more_like_my_top", DB, 20, k, WEIGHTS, popularity, metric)
        if top.empty:
            st.info("None of your streamed tracks could be matched to a track with audio features yet.")
        else:
            with st.expander(f"Your top {len(top)} matched tracks"):
                st.dataframe(
                    top[["name", "artists", "streams", "popularity"]].rename(columns=str.title),
                    hide_index=True,
                    width="stretch",
                )
            show_results(top, recs, "Your top tracks", "me")
