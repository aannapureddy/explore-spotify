"""Page 41 - Playlist Analyzer: overview of your playlists, per-playlist composition, duplicates, overlap
(UpSet + Jaccard heatmap) and "playlist doctor" suggestions. PRIVATE data from the live Web API
(`explore-spotify api sync playlists`)."""

from __future__ import annotations

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from explore_spotify.analytics import playlists as pl
from explore_spotify.app.common import get_con, page_setup, plot, require_data, row_count
from explore_spotify.config import get_settings
from explore_spotify.viz import theme

page_setup(
    "Playlist Analyzer",
    "Your playlists from the Spotify Web API: composition, duplicates, overlap and clean-up suggestions.",
    icon="🗂️",
)
require_data(
    ["playlists"],
    hint="explore-spotify api sync playlists\nexplore-spotify api enrich artists  # genres for every artist",
)

DB = str(get_settings().database)
MAIN = theme.CATEGORICAL[0]


@st.cache_data(show_spinner=False, ttl=600)
def _q(db_path: str, fn: str, *args, **kwargs):
    """Cached call of an ``analytics.playlists`` function (keyed on the database path)."""
    return getattr(pl, fn)(get_con().cursor(), *args, **kwargs)


def _data(df: pd.DataFrame, **kwargs) -> None:
    with st.expander("Data"):
        st.dataframe(df, hide_index=True, width="stretch", **kwargs)


def _bar_h(df: pd.DataFrame, label: str, title: str, noun: str) -> go.Figure:
    d = df.iloc[::-1]
    fig = go.Figure(
        go.Bar(
            x=d["n_tracks"],
            y=d[label],
            orientation="h",
            marker_color=MAIN,
            customdata=d["share"],
            hovertemplate=f"<b>%{{y}}</b><br>%{{x}} {noun} · %{{customdata:.0%}} of the playlist"
            "<extra></extra>",
        )
    )
    fig.update_layout(title=title, height=max(300, 24 * len(d) + 120), xaxis_title=noun.capitalize())
    return fig


# --------------------------------------------------------------------------------------------- controls

names = _q(DB, "playlist_names")
owners = _q(DB, "owners")
guess = _q(DB, "guess_me")
with st.sidebar:
    owner_ids = owners["owner_id"].tolist()
    owner_label = dict(zip(owners["owner_id"], owners["owner_name"], strict=True))
    me = st.selectbox(
        "You are",
        owner_ids,
        index=owner_ids.index(guess) if guess in owner_ids else 0,
        format_func=lambda o: f"{owner_label.get(o) or o} ({o})",
        help="Guessed as the owner of most of your synced playlists - "
        "the API tables don't store who you are.",
    )
    scope = st.radio("Playlists", list(pl.SCOPES), format_func=pl.SCOPES.get, horizontal=False)
    key = st.radio(
        "Match tracks by",
        list(pl.KEYS),
        format_func=pl.KEY_LABELS.get,
        help="'Same song' treats the single and album version, or a remaster, as one track "
        "(normalised title + primary artist). 'Exact track id' uses Spotify ids only.",
    )

ov = _q(DB, "overview", me, scope)
if ov.empty:
    st.info(f"No playlists for “{pl.SCOPES[scope]}”. Pick another filter in the sidebar.")
    st.stop()
scope_ids = ov["playlist_id"].tolist()
with_tracks = ov[ov["n_tracks"] > 0]

tab_ov, tab_detail, tab_dup, tab_overlap, tab_doc = st.tabs(
    ["📋 Overview", "🔍 Playlist detail", "♊ Duplicates", "🔀 Overlap", "🩺 Playlist doctor"]
)

# --------------------------------------------------------------------------------------------- overview

with tab_ov:
    cols = st.columns(5)
    cols[0].metric("Playlists", f"{len(ov):,}")
    cols[1].metric("Entries", theme.fmt_int(ov["n_tracks"].sum()))
    cols[2].metric("Total length", theme.fmt_duration_ms(ov["duration_ms"].sum()))
    resolved = ov["n_resolved"].sum() / max(ov["n_tracks"].sum(), 1)
    cols[3].metric(
        "Resolved to features", f"{resolved:.0%}", help="Entries matched to the audio-features dataset."
    )
    cols[4].metric("Owned by you", f"{int(ov['is_mine'].sum()):,}")
    st.dataframe(
        ov[
            [
                "name",
                "owner_name",
                "is_mine",
                "collaborative",
                "public",
                "n_tracks",
                "duration_h",
                "n_artists",
                "last_added",
                "pct_resolved",
                "n_exact_duplicates",
                "n_song_duplicates",
                "n_local",
            ]
        ],
        hide_index=True,
        width="stretch",
        height=min(36 * (len(ov) + 1) + 3, 600),
        column_config={
            "name": st.column_config.TextColumn("Playlist"),
            "owner_name": st.column_config.TextColumn("Owner"),
            "is_mine": st.column_config.CheckboxColumn("Mine"),
            "collaborative": st.column_config.CheckboxColumn("Collab"),
            "public": st.column_config.CheckboxColumn("Public"),
            "n_tracks": st.column_config.NumberColumn("Tracks"),
            "duration_h": st.column_config.NumberColumn("Hours", format="%.1f"),
            "n_artists": st.column_config.NumberColumn("Artists"),
            "last_added": st.column_config.DatetimeColumn("Last added", format="YYYY-MM-DD"),
            "pct_resolved": st.column_config.ProgressColumn(
                "% resolved", min_value=0, max_value=1, format="percent", help="Entries with audio features"
            ),
            "n_exact_duplicates": st.column_config.NumberColumn("Dupes", help="Same track id added again"),
            "n_song_duplicates": st.column_config.NumberColumn(
                "Same-song dupes", help="Extra track ids of a song already in the playlist"
            ),
            "n_local": st.column_config.NumberColumn("Local files"),
        },
    )
    st.caption(
        "Click a column header to sort. Spotify lists both the playlists you own and the ones you follow."
    )

# --------------------------------------------------------------------------------------------- detail

with tab_detail:
    if with_tracks.empty:
        st.info("None of these playlists has synced tracks.")
    else:
        pid = st.selectbox(
            "Playlist",
            with_tracks["playlist_id"].tolist(),
            format_func=lambda p: (
                f"{names.get(p, p)} · {int(with_tracks.set_index('playlist_id').at[p, 'n_tracks'])} tracks"
            ),
        )
        row = ov.set_index("playlist_id").loc[pid]
        exp = _q(DB, "explicit_counts", pid)
        known = exp["explicit"] + exp["clean"]
        c = st.columns(5)
        c[0].metric("Tracks", f"{row['n_tracks']:,}")
        c[1].metric("Length", theme.fmt_duration_ms(row["duration_ms"]))
        c[2].metric("Artists", f"{row['n_artists']:,}")
        c[3].metric(
            "Explicit",
            f"{exp['explicit'] / known:.0%}" if known else "–",
            help=f"{exp['explicit']} explicit, {exp['clean']} clean, {exp['unknown']} unknown (local files)",
        )
        c[4].metric("Resolved to features", f"{(row['pct_resolved'] or 0):.0%}")

        left, right = st.columns(2)
        with left:
            tl = _q(DB, "added_timeline", pid)
            fig = go.Figure(
                go.Bar(
                    x=tl["month"],
                    y=tl["n_added"],
                    marker_color=MAIN,
                    hovertemplate="%{x|%b %Y}: %{y} added<extra></extra>",
                )
            )
            fig.update_layout(title="Tracks added per month", yaxis_title="Tracks added", height=360)
            plot(fig)
            _data(tl)
        with right:
            ry = _q(DB, "release_years", pid)
            fig = go.Figure(
                go.Bar(
                    x=ry["release_year"],
                    y=ry["n_tracks"],
                    marker_color=MAIN,
                    hovertemplate="Released %{x}: %{y} tracks<extra></extra>",
                )
            )
            fig.update_layout(title="Release year", yaxis_title="Tracks", height=360)
            plot(fig)
            _data(ry)

        left, right = st.columns(2)
        with left:
            ta = _q(DB, "top_artists", pid, 15)
            plot(_bar_h(ta, "artist", "Top artists", "tracks"))
            _data(ta, column_config={"share": st.column_config.NumberColumn(format="percent")})
        with right:
            tg = _q(DB, "top_genres", pid, 15)
            source_note = "Spotify artist genres"
            if tg.empty:
                tg = _q(DB, "top_genres", pid, 15, source="features")
                source_note = (
                    "features-dataset genres (run `explore-spotify api enrich artists` for artist genres)"
                )
            if tg.empty:
                st.info("No genres for this playlist yet - run `explore-spotify api enrich artists`.")
            else:
                plot(_bar_h(tg, "genre", "Top genres", "tracks"))
                st.caption(f"From {source_note}; a track counts once per genre of any credited artist.")
                _data(tg, column_config={"share": st.column_config.NumberColumn(format="percent")})

        left, right = st.columns(2)
        with left:
            du = _q(DB, "durations", pid)
            fig = go.Figure(
                go.Histogram(
                    x=du["minutes"],
                    xbins=dict(size=0.5),
                    marker_color=MAIN,
                    marker_line=dict(width=1, color="white"),
                    hovertemplate="%{x} min: %{y} tracks<extra></extra>",
                )
            )
            fig.update_layout(title="Track length", xaxis_title="Minutes", yaxis_title="Tracks", height=360)
            plot(fig)
            _data(du, column_config={"minutes": st.column_config.NumberColumn(format="%.2f")})
        with right:
            prof = _q(DB, "feature_profile", [pid])
            baselines = {"All your playlists": _q(DB, "feature_profile")}
            if row_count("plays") > 0:
                baselines["Your streaming history"] = _q(DB, "history_profile")
            base_name = st.radio("Compare with", list(baselines), horizontal=True)
            base = baselines[base_name]
            if not prof["n_tracks"]:
                st.info("None of this playlist's tracks resolve to audio features.")
            else:
                feats = pl.FEATURES
                fig = go.Figure()
                for label, p, color, dash in (
                    (f"This playlist ({int(prof['n_tracks'])} tracks)", prof, MAIN, "solid"),
                    (f"{base_name} ({int(base['n_tracks'])} tracks)", base, theme.INK_SECONDARY, "dash"),
                ):
                    vals = [float(p[f]) if pd.notna(p[f]) else 0.0 for f in feats]
                    fig.add_trace(
                        go.Scatterpolar(
                            r=[*vals, vals[0]],
                            theta=[*feats, feats[0]],
                            name=label,
                            line=dict(color=color, width=2, dash=dash),
                            fill="toself" if color == MAIN else None,
                            opacity=0.85,
                            hovertemplate="%{theta}: %{r:.2f}<extra>" + label + "</extra>",
                        )
                    )
                fig.update_layout(
                    title="Audio-feature profile",
                    polar=dict(
                        radialaxis=dict(range=[0, 1], tickfont=dict(size=10)), bgcolor="rgba(0,0,0,0)"
                    ),
                    height=460,
                    margin=dict(b=40),
                )
                plot(fig)
                _data(
                    pd.DataFrame(
                        {
                            "feature": feats,
                            "this playlist": [prof[f] for f in feats],
                            base_name: [base[f] for f in feats],
                        }
                    ),
                    column_config={
                        c: st.column_config.NumberColumn(format="%.3f") for c in ("this playlist", base_name)
                    },
                )
                st.caption(
                    "Mean over distinct tracks that resolve to the public audio-features dataset "
                    f"({int(prof['n_tracks'])} of {int(row['n_unique_tracks'])} here)."
                )

        with st.expander("Tracks in this playlist"):
            st.dataframe(_q(DB, "entries", pid), hide_index=True, width="stretch")

# --------------------------------------------------------------------------------------------- duplicates

with tab_dup:
    st.subheader("Within a playlist")
    within = _q(DB, "within_duplicates")
    within = within[within["playlist_id"].isin(scope_ids)]
    if within.empty:
        st.success("No duplicates inside any of these playlists.")
    else:
        st.caption(
            "**same track id** - the same entry added more than once. "
            "**same song, different id** - one song saved under several ids "
            "(album vs. single, remaster, other market)."
        )
        st.dataframe(
            within[["playlist", "kind", "title", "artist", "n_entries", "positions", "versions"]],
            hide_index=True,
            width="stretch",
            column_config={
                "n_entries": st.column_config.NumberColumn("Entries"),
                "positions": st.column_config.ListColumn("Positions (0-based)"),
                "versions": st.column_config.ListColumn("Titles"),
            },
        )
    st.subheader("Across playlists")
    min_pl = st.slider("In at least N playlists", 2, 10, 2, key="dup_min")
    cross = _q(DB, "cross_duplicates", key, min_pl, scope_ids)
    if cross.empty:
        st.info(f"No track is in {min_pl}+ of these playlists.")
    else:
        st.caption(
            f"{len(cross):,} tracks are in {min_pl}+ playlists (matched by {pl.KEY_LABELS[key].lower()})."
        )
        st.dataframe(
            cross[["title", "artist", "n_playlists", "playlists"]],
            hide_index=True,
            width="stretch",
            column_config={
                "n_playlists": st.column_config.NumberColumn("Playlists"),
                "playlists": st.column_config.ListColumn("In"),
            },
        )

# --------------------------------------------------------------------------------------------- overlap


def upset_figure(inter: pd.DataFrame, sizes: pd.DataFrame, ids: list[str]) -> go.Figure:
    labels = [names.get(p, p) for p in ids]
    n = len(inter)
    xs = list(range(n))
    fig = make_subplots(
        rows=2,
        cols=2,
        column_widths=[0.22, 0.78],
        row_heights=[0.62, 0.38],
        specs=[[None, {}], [{}, {}]],
        horizontal_spacing=0.01,
        vertical_spacing=0.02,
    )
    member_names = [" & ".join(names.get(p, p) for p in sig) for sig in inter["members"]]
    hover_names = [
        ("only " if d == 1 else "only in ") + m for m, d in zip(member_names, inter["degree"], strict=True)
    ]
    fig.add_trace(
        go.Bar(
            x=xs,
            y=inter["size"],
            marker_color=MAIN,
            text=inter["size"],
            textposition="outside",
            textfont=dict(size=11, color=theme.INK_SECONDARY),
            customdata=hover_names,
            hovertemplate="%{y} tracks %{customdata}<extra></extra>",
            showlegend=False,
        ),
        row=1,
        col=2,
    )
    # Dot matrix: grey dots everywhere, filled dots + a connecting line for the members of each column.
    grid_x = [x for x in xs for _ in ids]
    grid_y = [lab for _ in xs for lab in labels]
    fig.add_trace(
        go.Scatter(
            x=grid_x,
            y=grid_y,
            mode="markers",
            marker=dict(size=11, color=theme.GRID),
            hoverinfo="skip",
            showlegend=False,
        ),
        row=2,
        col=2,
    )
    line_x, line_y, dot_x, dot_y, dot_text = [], [], [], [], []
    for x, sig, hover in zip(xs, inter["members"], hover_names, strict=True):
        ys = [names.get(p, p) for p in sig]
        dot_x += [x] * len(ys)
        dot_y += ys
        dot_text += [hover] * len(ys)
        if len(ys) > 1:
            line_x += [x, x, None]
            line_y += [ys[0], ys[-1], None]
    fig.add_trace(
        go.Scatter(
            x=line_x,
            y=line_y,
            mode="lines",
            line=dict(color=theme.INK, width=2),
            hoverinfo="skip",
            showlegend=False,
        ),
        row=2,
        col=2,
    )
    fig.add_trace(
        go.Scatter(
            x=dot_x,
            y=dot_y,
            mode="markers",
            marker=dict(size=11, color=theme.INK),
            customdata=dot_text,
            hovertemplate="%{customdata}<extra></extra>",
            showlegend=False,
        ),
        row=2,
        col=2,
    )
    fig.add_trace(
        go.Bar(
            x=sizes["size"],
            y=labels,
            orientation="h",
            marker_color=theme.OTHER_COLOR,
            hovertemplate="<b>%{y}</b><br>%{x} tracks<extra></extra>",
            showlegend=False,
        ),
        row=2,
        col=1,
    )
    fig.update_xaxes(showticklabels=False, showgrid=False, range=[-0.6, n - 0.4], row=2, col=2)
    fig.update_xaxes(showticklabels=False, range=[-0.6, n - 0.4], row=1, col=2)
    fig.update_xaxes(autorange="reversed", title="Set size", row=2, col=1)
    fig.update_yaxes(title="Tracks in exactly this combination", row=1, col=2)
    fig.update_yaxes(
        categoryorder="array", categoryarray=labels[::-1], showgrid=False, showticklabels=False, row=2, col=2
    )
    fig.update_yaxes(categoryorder="array", categoryarray=labels[::-1], showgrid=False, row=2, col=1)
    fig.update_layout(
        title="Overlap between playlists (UpSet: exclusive intersections, largest first)",
        height=420 + 34 * len(ids),
        bargap=0.35,
    )
    return fig


with tab_overlap:
    if len(with_tracks) < 2:
        st.info("Need at least two playlists with tracks to compare.")
    else:
        options = with_tracks["playlist_id"].tolist()
        default = (
            with_tracks.sort_values(["is_mine", "n_tracks"], ascending=False)["playlist_id"].head(4).tolist()
        )
        c1, c2 = st.columns([3, 1])
        chosen = c1.multiselect(
            "Playlists to compare (2–6)",
            options,
            default=default,
            max_selections=pl.UPSET_MAX_SETS,
            format_func=lambda p: names.get(p, p),
        )
        max_bars = c2.slider("Max intersections", 5, 40, 20)
        if len(chosen) < 2:
            st.info("Pick at least two playlists.")
        else:
            members = _q(DB, "membership", chosen, key)
            inter, sizes, items = pl.upset(members, chosen)
            shown = inter.head(max_bars)
            plot(upset_figure(shown, sizes, chosen))
            if len(inter) > len(shown):
                st.caption(f"Showing the {len(shown)} largest of {len(inter)} non-empty intersections.")
            st.caption(
                "Each column counts tracks that are in exactly the playlists marked with a dark dot "
                "and in none of the others; the bars on the left are playlist sizes "
                f"(distinct tracks, matched by {pl.KEY_LABELS[key].lower()})."
            )
            items_view = items.assign(
                playlists=items["members"].map(lambda sig: [names.get(p, p) for p in sig]),
                n_playlists=items["members"].map(len),
            ).sort_values(["n_playlists", "title"], ascending=[False, True])
            _data(
                items_view[["title", "artist", "n_playlists", "playlists"]],
                column_config={"playlists": st.column_config.ListColumn("In")},
            )

        st.divider()
        max_n = len(with_tracks)
        top_n = st.slider("Heatmap: largest N playlists", 2, max(2, min(max_n, 150)), min(max_n, 40))
        hm_ids = with_tracks.sort_values("n_tracks", ascending=False)["playlist_id"].head(top_n).tolist()
        pairs = _q(DB, "pair_overlap", key, scope_ids)
        mat = pl.jaccard_matrix(pairs, hm_ids)
        shared = (
            pairs.pivot_table(index="a", columns="b", values="shared", aggfunc="first")
            .reindex(index=mat.index, columns=mat.columns)
            .fillna(0)
        )
        hm_labels = [names.get(p, p) for p in mat.index]
        z = mat.to_numpy().copy()
        np.fill_diagonal(z, np.nan)  # self-similarity is always 1 and would dominate the eye
        fig = go.Figure(
            go.Heatmap(
                z=z,
                hoverongaps=False,
                x=hm_labels,
                y=hm_labels,
                customdata=shared.to_numpy(),
                colorscale=theme.SEQUENTIAL_SCALE,
                zmin=0,
                zmax=1,
                xgap=1,
                ygap=1,
                colorbar=dict(title="Jaccard", thickness=12),
                hovertemplate="<b>%{y}</b> × <b>%{x}</b><br>Jaccard %{z:.2f}<br>"
                "%{customdata:.0f} shared<extra></extra>",
            )
        )
        side = max(420, min(1100, 18 * len(hm_ids) + 220))
        fig.update_layout(title="Pairwise similarity (Jaccard = shared / union)", height=side)
        fig.update_xaxes(showgrid=False, tickangle=-45, showticklabels=len(hm_ids) <= 60)
        fig.update_yaxes(showgrid=False, autorange="reversed", showticklabels=len(hm_ids) <= 60)
        plot(fig)
        st.caption(
            "Rows and columns are ordered by hierarchical clustering so similar playlists sit together."
        )
        long = pairs[pairs["a"].isin(hm_ids) & pairs["b"].isin(hm_ids) & (pairs["a"] < pairs["b"])]
        _data(
            long.assign(playlist_a=long["a"].map(names), playlist_b=long["b"].map(names))[
                ["playlist_a", "playlist_b", "shared", "size_a", "size_b", "jaccard"]
            ].sort_values("jaccard", ascending=False),
            column_config={"jaccard": st.column_config.NumberColumn(format="%.3f")},
        )

# --------------------------------------------------------------------------------------------- doctor

with tab_doc:
    c1, c2, c3 = st.columns(3)
    min_spread = c1.slider("Track in at least N playlists", 2, 10, 3, key="doc_spread")
    threshold = c2.slider("Playlist contained in another by ≥", 0.5, 1.0, 0.8, 0.05, format="%.2f")
    stale_years = c3.slider("Stale after (years without additions)", 1, 5, 2)
    doc = _q(DB, "doctor", me, key, min_spread, threshold, float(stale_years))
    scoped = {
        "exact_dupes": doc["exact_dupes"][doc["exact_dupes"]["playlist_id"].isin(scope_ids)],
        "song_dupes": doc["song_dupes"][doc["song_dupes"]["playlist_id"].isin(scope_ids)],
        "spread": doc["spread"],
        "contained": doc["contained"][doc["contained"]["a"].isin(scope_ids)],
        "unreadable": doc["unreadable"][doc["unreadable"]["playlist_id"].isin(scope_ids)],
        "stale": doc["stale"][doc["stale"]["playlist_id"].isin(scope_ids)],
    }
    checks = [
        (
            "exact_dupes",
            "Remove repeated tracks",
            "Repeated tracks",
            "The same track id is in the playlist more than once (playlists you own or collaborate on).",
            ["playlist", "title", "artist", "n_entries", "positions"],
        ),
        (
            "song_dupes",
            "Keep one version of a song",
            "Same-song versions",
            "One song is saved under several track ids (e.g. single + album version, or a remaster).",
            ["playlist", "title", "artist", "versions", "positions"],
        ),
        (
            "spread",
            f"Tracks in {min_spread}+ playlists",
            "Widespread tracks",
            "Candidates for a dedicated playlist - or for pruning from some of them.",
            ["title", "artist", "n_playlists", "playlists"],
        ),
        (
            "contained",
            f"Playlists ≥{threshold:.0%} contained in another",
            "Contained playlists",
            "Consider merging or deleting the smaller one.",
            ["playlist", "contained_in", "a_in_b", "shared", "size_a", "size_b", "identical", "mine"],
        ),
        (
            "unreadable",
            "Playlists that could not be read",
            "Unreadable",
            "Spotify reports tracks but none were synced (fetch failed or all tracks unavailable). "
            "Try `explore-spotify api sync playlists --force`.",
            ["name", "owner_name", "tracks_total"],
        ),
        (
            "stale",
            f"Your playlists untouched for {stale_years}+ years",
            "Stale playlists",
            "Nothing added for a long time - refresh, archive or delete them.",
            ["name", "n_tracks", "last_added"],
        ),
    ]
    mcols = st.columns(len(checks))
    for col, (k, title, short, _, _) in zip(mcols, checks, strict=True):
        col.metric(short, len(scoped[k]), help=title)
    for k, title, _, help_text, cols in checks:
        df = scoped[k]
        icon = "✅" if df.empty else "⚠️"
        with st.expander(
            f"{icon} {title} · {len(df)}", expanded=not df.empty and k in ("exact_dupes", "contained")
        ):
            st.caption(help_text)
            if df.empty:
                st.write("Nothing to fix.")
            else:
                st.dataframe(
                    df[cols],
                    hide_index=True,
                    width="stretch",
                    column_config={
                        "a_in_b": st.column_config.ProgressColumn(
                            "Contained", min_value=0, max_value=1, format="percent"
                        ),
                        "positions": st.column_config.ListColumn("Positions (0-based)"),
                        "versions": st.column_config.ListColumn("Titles"),
                        "playlists": st.column_config.ListColumn("In"),
                        "last_added": st.column_config.DatetimeColumn("Last added", format="YYYY-MM-DD"),
                    },
                )
