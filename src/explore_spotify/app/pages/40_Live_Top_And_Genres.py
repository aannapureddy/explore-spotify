"""Page 40 - Live Top & Genres: your top artists/tracks per term, snapshot diffs, genre map, artist-genre
network and taste drift between terms. PRIVATE data from the live Web API (`explore-spotify api sync top`)."""

from __future__ import annotations

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from explore_spotify.analytics import livetop
from explore_spotify.app.common import get_con, page_setup, plot, require_data
from explore_spotify.config import get_settings
from explore_spotify.viz import theme

page_setup(
    "Live Top & Genres",
    "Your top artists and tracks from the Spotify Web API: rankings, snapshot diffs, genres and taste drift.",
    icon="🔥",
)
require_data(
    ["api_top_items"],
    hint="explore-spotify api sync top      # re-run on later days to build up snapshots\n"
    "explore-spotify api enrich artists  # genres / followers for every artist",
)

DB = str(get_settings().database)
UP, DOWN, NEUTRAL = theme.DIVERGING[1], theme.DIVERGING[5], theme.OTHER_COLOR
STATUS_STYLE = {  # max 3 hues: blue = better, red = worse, grey = unchanged
    "climber": (UP, "circle"),
    "new": (UP, "star"),
    "steady": (NEUTRAL, "circle"),
    "faller": (DOWN, "circle"),
    "dropped": (DOWN, "x"),
}


@st.cache_data(show_spinner=False, ttl=600)
def _q(db_path: str, fn: str, *args):
    """Cached call of an ``analytics.livetop`` function (keyed on the database path)."""
    return getattr(livetop, fn)(get_con().cursor(), *args)


@st.cache_data(show_spinner=False, ttl=600)
def _network(db_path: str, term: str, snap, top_n: int, min_artists: int):
    graph = livetop.artist_genre_graph(get_con().cursor(), term, snap, top_n, min_artists)
    return livetop.graph_layout(graph)


def _show(fig: go.Figure) -> None:
    """Render with room for the title above a top legend (they overlap with the default margin)."""
    fig.update_layout(
        margin_t=96,
        title=dict(y=0.98, yref="container", yanchor="top"),
        legend=dict(title_text="", y=1.02, yanchor="bottom"),
    )
    plot(fig)


def _data(df: pd.DataFrame, **kwargs) -> None:
    with st.expander("Data"):
        st.dataframe(df, hide_index=True, width="stretch", **kwargs)


# --------------------------------------------------------------------------------------------- controls

with st.sidebar:
    kind = st.radio("Show", livetop.KINDS, format_func=lambda k: f"{k.title()}s", horizontal=True)
    term = st.radio("Time range", list(livetop.TERMS), format_func=livetop.TERMS.get, index=0)
    dates = _q(DB, "snapshot_dates", kind, term)
    if not dates:
        st.info(f"No {kind} snapshots for this time range yet.")
        st.stop()
    snap = st.selectbox("Snapshot", dates, index=0, format_func=lambda d: d.isoformat())
    st.caption(
        f"{len(dates)} snapshot(s). Spotify computes short ≈ 4 weeks, medium ≈ 6 months, long ≈ years."
    )

noun = "artists" if kind == "artist" else "tracks"
tab_top, tab_diff, tab_genres, tab_net, tab_drift = st.tabs(
    ["🏆 Top list", "↕️ Snapshot diff", "🧬 Genres", "🕸️ Artist–genre network", "🧭 Taste drift"]
)

# --------------------------------------------------------------------------------------------- top list

with tab_top:
    top = _q(DB, "top_items", kind, term, snap)
    st.subheader(f"Your top {noun} · {livetop.TERMS[term]} · {snap:%Y-%m-%d}")
    gallery = top[top["image_url"].notna()].head(8)
    if len(gallery):
        for col, row in zip(st.columns(8), gallery.itertuples(index=False), strict=False):
            with col:
                st.image(row.image_url, caption=f"#{row.rank} {row.name}", width=110)
    columns = ["rank", "image_url", "name", "popularity"]
    columns += ["followers", "genres"] if kind == "artist" else ["artist_names", "album_name", "release_year"]
    st.dataframe(
        top[columns],
        hide_index=True,
        width="stretch",
        height=min(36 * (len(top) + 1) + 3, 720),
        column_config={
            "rank": st.column_config.NumberColumn("#", width="small"),
            "image_url": st.column_config.ImageColumn("Art", width="small"),
            "name": st.column_config.TextColumn(kind.title()),
            "popularity": st.column_config.ProgressColumn(
                "Popularity", min_value=0, max_value=100, format="%d", help="Spotify popularity, 0-100"
            ),
            "followers": st.column_config.NumberColumn("Followers", format="compact"),
            "genres": st.column_config.ListColumn("Genres"),
            "artist_names": st.column_config.TextColumn("Artists"),
            "album_name": st.column_config.TextColumn("Album"),
            "release_year": st.column_config.NumberColumn("Released", format="%d"),
        },
    )
    missing_meta = int(top["popularity"].isna().sum())
    if missing_meta:
        st.caption(f"{missing_meta} item(s) lack metadata - run `explore-spotify api enrich artists`.")

# --------------------------------------------------------------------------------------------- diffs


def slope_figure(diff: pd.DataFrame, before, after) -> go.Figure:
    fig = go.Figure()
    shown: set[str] = set()
    max_rank = int(pd.concat([diff["rank_before"], diff["rank_after"]]).max())
    for r in diff.itertuples(index=False):
        color, symbol = STATUS_STYLE[r.status]
        xs, ys = [], []
        if pd.notna(r.rank_before):
            xs.append(0)
            ys.append(r.rank_before)
        if pd.notna(r.rank_after):
            xs.append(1)
            ys.append(r.rank_after)
        change = "" if pd.isna(r.change) else f"{int(r.change):+d}"
        fig.add_trace(
            go.Scatter(
                x=xs,
                y=ys,
                mode="lines+markers+text" if len(xs) == 2 else "markers+text",
                line=dict(color=color, width=2 if r.status != "steady" else 1),
                marker=dict(color=color, symbol=symbol, size=8),
                text=[""] * (len(xs) - 1) + [r.name],
                textposition="middle right" if xs[-1] == 1 else "middle left",
                textfont=dict(size=11, color=theme.INK_SECONDARY),
                name=r.status,
                legendgroup=r.status,
                showlegend=r.status not in shown,
                hovertemplate=(
                    f"<b>{r.name}</b><br>{r.status} {change}<br>"
                    f"before: {'' if pd.isna(r.rank_before) else int(r.rank_before)} · "
                    f"after: {'' if pd.isna(r.rank_after) else int(r.rank_after)}<extra></extra>"
                ),
            )
        )
        shown.add(r.status)
    fig.update_xaxes(
        tickvals=[0, 1],
        ticktext=[f"{before:%Y-%m-%d}", f"{after:%Y-%m-%d}"],
        range=[-0.6, 1.6],
        showgrid=False,
    )
    fig.update_yaxes(title="Rank", dtick=5 if max_rank > 15 else 1)
    fig.update_layout(
        title=f"Rank changes in your top {noun} ({livetop.TERMS[term]})", height=max(420, 16 * max_rank)
    )
    return theme.invert_rank_axis(fig, max_rank)


with tab_diff:
    if len(dates) < 2:
        st.info(
            "Only one snapshot so far. Run `explore-spotify api sync top` again on another day "
            "(e.g. weekly) to see climbers and fallers."
        )
    else:
        c1, c2 = st.columns(2)
        after = c1.selectbox("Compare", dates, index=0, format_func=lambda d: d.isoformat(), key="diff_to")
        before = c2.selectbox("against", dates, index=1, format_func=lambda d: d.isoformat(), key="diff_from")
        if before == after:
            st.warning("Pick two different snapshots.")
        else:
            if before > after:
                before, after = after, before
            diff = _q(DB, "snapshot_diff", kind, term, before, after)
            counts = livetop.diff_summary(diff)
            for col, (label, key) in zip(
                st.columns(4),
                [
                    ("Climbers", "climber"),
                    ("Fallers", "faller"),
                    ("New entries", "new"),
                    ("Dropped", "dropped"),
                ],
                strict=True,
            ):
                col.metric(label, counts[key])
            _show(slope_figure(diff, before, after))
            m1, m2 = st.columns(2)
            moves = diff.dropna(subset=["change"])
            with m1:
                st.markdown("**Biggest climbers**")
                st.dataframe(
                    moves[moves["change"] > 0].nlargest(10, "change")[
                        ["name", "rank_before", "rank_after", "change"]
                    ],
                    hide_index=True,
                    width="stretch",
                )
                st.markdown("**New entries**")
                st.dataframe(
                    diff[diff["status"] == "new"].sort_values("rank_after")[["name", "rank_after"]],
                    hide_index=True,
                    width="stretch",
                )
            with m2:
                st.markdown("**Biggest fallers**")
                st.dataframe(
                    moves[moves["change"] < 0].nsmallest(10, "change")[
                        ["name", "rank_before", "rank_after", "change"]
                    ],
                    hide_index=True,
                    width="stretch",
                )
                st.markdown("**Dropped out**")
                st.dataframe(
                    diff[diff["status"] == "dropped"].sort_values("rank_before")[["name", "rank_before"]],
                    hide_index=True,
                    width="stretch",
                )
            _data(diff.drop(columns=["item_id"]))

# --------------------------------------------------------------------------------------------- genres

with tab_genres:
    st.caption(
        f"Genres of your top **artists** ({livetop.TERMS[term]}, {snap:%Y-%m-%d}) weighted by rank: "
        f"#1 weighs {livetop.TOP_LIMIT}, #{livetop.TOP_LIMIT} weighs 1. "
        "Families are a simple keyword grouping of Spotify's micro-genres (hip hop, rock, electronic, ...)."
    )
    g1, g2 = st.columns([1, 2])
    shape = g1.radio("Chart", ["Treemap", "Sunburst"], horizontal=True)
    split = g2.toggle("Split each artist's weight across its genres", value=True)
    genres = _q(DB, "genre_weights", term, snap, livetop.TOP_LIMIT, split)
    coverage = _q(DB, "genre_coverage", term, snap)
    if genres.empty:
        st.info(
            "No genres for these artists yet. Run `explore-spotify api enrich artists` "
            "(Spotify also leaves many artists untagged)."
        )
    else:
        gdf = genres.assign(top_artists=[", ".join(a[:6]) for a in genres["artists"]])
        kwargs = dict(
            path=[px.Constant("all genres"), "family", "genre"],
            values="weight",
            color="weight",
            color_continuous_scale=theme.SEQUENTIAL_SCALE,
            custom_data=["n_artists", "top_artists"],
        )
        fig = px.treemap(gdf, **kwargs) if shape == "Treemap" else px.sunburst(gdf, **kwargs)
        fig.update_traces(
            hovertemplate="<b>%{label}</b><br>weight %{value:.1f}<br>%{customdata[0]} artist(s): "
            "%{customdata[1]}<extra></extra>",
            selector=dict(type=shape.lower()),
        )
        fig.update_layout(
            title=f"Your genre map · {livetop.TERMS[term]}", height=560, coloraxis_colorbar_title="Weight"
        )
        _show(fig)
        st.caption(
            f"{coverage['with_genres']} of {coverage['artists']} top artists have Spotify genres; "
            "untagged artists are left out. Hover a parent tile for its family total."
        )

        # Family share in each term, same snapshot date when available.
        rows = []
        for t in livetop.TERMS:
            fam = livetop.family_weights(_q(DB, "genre_weights", t, snap, livetop.TOP_LIMIT, split))
            rows.append(fam.assign(term=livetop.TERMS[t]))
        fams = pd.concat(rows, ignore_index=True)
        if not fams.empty:
            order = (
                fams.groupby("family")["weight"].sum().sort_values(ascending=False).index.tolist()
            )  # stable across terms
            term_colors = dict(zip(livetop.TERMS.values(), theme.CATEGORICAL, strict=False))
            fig2 = px.bar(
                fams,
                x="share",
                y="family",
                color="term",
                barmode="group",
                orientation="h",
                category_orders={"family": order, "term": list(livetop.TERMS.values())},
                color_discrete_map=term_colors,
                hover_data={"weight": ":.1f", "n_genres": True, "share": ":.0%"},
            )
            fig2.update_layout(
                title="Genre families by time range (share of rank weight)",
                height=max(320, 26 * len(order) * 1.6),
                xaxis_tickformat=".0%",
                xaxis_title="Share of weight",
                yaxis_title=None,
            )
            _show(fig2)
            _data(fams)
        _data(genres)

# --------------------------------------------------------------------------------------------- network

with tab_net:
    n1, n2 = st.columns(2)
    top_n = n1.slider("Top artists", 5, livetop.TOP_LIMIT, 30, step=5)
    min_artists = n2.select_slider(
        "Show genres shared by at least",
        [1, 2, 3, 4],
        value=2,
        format_func=lambda n: f"{n} artist{'s' if n > 1 else ''}",
    )
    nodes, edges = _network(DB, term, snap, top_n, min_artists)
    if nodes.empty:
        st.info(
            "No shared genres among these artists. Lower the threshold or run "
            "`explore-spotify api enrich artists`."
        )
    else:
        fig = go.Figure()
        ex, ey = [], []
        for e in edges.itertuples(index=False):
            ex += [e.x0, e.x1, None]
            ey += [e.y0, e.y1, None]
        fig.add_trace(
            go.Scatter(
                x=ex,
                y=ey,
                mode="lines",
                line=dict(color=theme.AXIS, width=1),
                hoverinfo="skip",
                showlegend=False,
            )
        )
        art = nodes[nodes["type"] == "artist"]
        gen = nodes[nodes["type"] == "genre"]
        fig.add_trace(
            go.Scatter(
                x=art["x"],
                y=art["y"],
                mode="markers+text",
                name="Artist",
                text=[lbl if rank <= 10 else "" for lbl, rank in zip(art["label"], art["rank"], strict=True)],
                textposition="top center",
                textfont=dict(size=10, color=theme.INK_SECONDARY),
                marker=dict(
                    color=theme.CATEGORICAL[0],
                    size=8 + 18 * art["weight"] / livetop.TOP_LIMIT,
                    line=dict(width=1, color="white"),
                ),
                customdata=list(
                    zip(art["label"], art["rank"], [", ".join(n) for n in art["neighbors"]], strict=True)
                ),
                hovertemplate="<b>%{customdata[0]}</b><br>rank #%{customdata[1]}<br>%{customdata[2]}"
                "<extra></extra>",
            )
        )
        fig.add_trace(
            go.Scatter(
                x=gen["x"],
                y=gen["y"],
                mode="markers+text",
                name="Genre",
                text=gen["label"],
                textposition="bottom center",
                textfont=dict(size=11, color=theme.INK),
                marker=dict(
                    color=theme.CATEGORICAL[1],
                    symbol="diamond",
                    size=8 + 4 * gen["degree"].clip(upper=8),
                    line=dict(width=1, color="white"),
                ),
                customdata=list(
                    zip(gen["family"], gen["degree"], [", ".join(n) for n in gen["neighbors"]], strict=True)
                ),
                hovertemplate="<b>%{text}</b> (%{customdata[0]})<br>%{customdata[1]} artist(s): "
                "%{customdata[2]}<extra></extra>",
            )
        )
        fig.update_xaxes(visible=False)
        fig.update_yaxes(visible=False, scaleanchor="x", scaleratio=1)
        fig.update_layout(
            title=f"Your top {top_n} artists linked by shared genres · {livetop.TERMS[term]}", height=640
        )
        _show(fig)
        st.caption(
            f"{len(art)} artists · {len(gen)} genres · {len(edges)} links. Artist size = rank weight; "
            "genre size = number of your artists in it; the top 10 artists are labelled, hover for the rest. "
            "Spring layout (networkx)."
        )
        _data(nodes.drop(columns=["id", "x", "y"]))

# --------------------------------------------------------------------------------------------- drift

with tab_drift:
    drift = _q(DB, "taste_drift", kind, snap)
    labels = {"long": "long term", "medium": "medium term", "short": "short term"}
    for col, r in zip(st.columns(3), drift.itertuples(index=False), strict=True):
        col.metric(
            f"{labels[r.from_term].capitalize()} → {labels[r.to_term]}",
            "–" if pd.isna(r.persist_share) else f"{r.persist_share:.0%}",
            help=f"{r.n_persist} of {r.n_base} {labels[r.from_term]} {noun} are also in your "
            f"{labels[r.to_term]} list (Jaccard {r.jaccard:.2f}).",
        )
        col.caption(f"{r.n_persist} of {r.n_base} {noun} persist")

    ranks = _q(DB, "term_ranks", kind, snap)
    longs = ranks[ranks["rank_long"].notna()].sort_values("rank_long")
    if longs.empty:
        st.info(f"No long-term {noun} in this snapshot.")
    else:
        fig = go.Figure()
        shown: set[str] = set()
        max_rank = int(ranks[["rank_long", "rank_medium", "rank_short"]].max().max())
        for r in longs.itertuples(index=False):
            persists = pd.notna(r.rank_short)
            group = "still in short term" if persists else "faded from short term"
            color = UP if persists else NEUTRAL
            ys = [r.rank_long, r.rank_medium, r.rank_short]
            fig.add_trace(
                go.Scatter(
                    x=["Long term", "Medium term", "Short term"],
                    y=ys,
                    mode="lines+markers",
                    line=dict(color=color, width=2 if persists else 1),
                    marker=dict(color=color, size=7),
                    connectgaps=True,
                    name=group,
                    legendgroup=group,
                    showlegend=group not in shown,
                    hovertemplate=f"<b>{r.name}</b><br>%{{x}}: #%{{y}}<extra></extra>",
                )
            )
            shown.add(group)
        fig.update_layout(
            title=f"Do your long-term top {noun} still show up recently? ({snap:%Y-%m-%d})",
            height=max(420, 14 * max_rank),
        )
        fig.update_yaxes(title="Rank")
        _show(theme.invert_rank_axis(fig, max_rank))
        st.caption("A line that skips a column means the item is not in that time range's top list.")
        _data(ranks.drop(columns=["item_id"]))

    over_time = _q(DB, "drift_over_time", kind)
    if len(over_time) > 1:
        long_df = over_time.melt(
            id_vars=["snapshot_date", "n_long"],
            value_vars=["long_in_short", "long_in_medium"],
            var_name="series",
            value_name="share",
        )
        long_df["series"] = long_df["series"].map(
            {"long_in_short": "long-term in short-term", "long_in_medium": "long-term in medium-term"}
        )
        fig = px.line(
            long_df,
            x="snapshot_date",
            y="share",
            color="series",
            markers=True,
            color_discrete_map={
                "long-term in short-term": theme.CATEGORICAL[0],
                "long-term in medium-term": theme.CATEGORICAL[1],
            },
            hover_data={"share": ":.0%", "n_long": True},
        )
        fig.update_layout(
            title=f"Taste drift over time: share of long-term {noun} still in recent lists",
            yaxis_tickformat=".0%",
            yaxis_range=[0, 1.05],
            yaxis_title="Share of long-term list",
            xaxis_title=None,
        )
        _show(fig)
        _data(over_time)
