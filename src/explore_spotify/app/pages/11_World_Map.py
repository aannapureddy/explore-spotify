"""Page 11: World Map - the #1 song and top artist by country, week by week."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from explore_spotify.analytics import worldmap as wm
from explore_spotify.app.common import page_setup, plot, query_df, require_data
from explore_spotify.viz.theme import fmt_int

page_setup(
    "World Map",
    "The #1 song and top artist in every country, week by week (Spotify Top 200, 2017–2021).",
    icon="🗺️",
)
require_data(["worldmap_weekly"], hint="explore-spotify ingest charts")

weeks = query_df(wm.WEEKS_SQL)
weeks["week"] = pd.to_datetime(weeks["week"]).dt.date
week_list = list(weeks["week"])
iso_of = dict(zip(weeks["week"], weeks["iso_week"], strict=True))


def week_label(w) -> str:
    return f"{iso_of.get(w, '')} · {w:%d %b %Y}"


# ----------------------------------------------------------------------------------------- controls
with st.sidebar:
    st.header("Map")
    metric = st.radio(
        "Colour by", list(wm.METRICS), format_func=lambda k: wm.METRICS[k].label, key="wm_metric"
    )
    mode = st.radio("Mode", ["Single week", "Animated"], horizontal=True, key="wm_mode")
    n_named = wm.DEFAULT_NAMED
    if wm.METRICS[metric].kind == "categorical":
        n_named = st.slider("Named #1s (rest = Other)", 1, wm.MAX_NAMED, wm.DEFAULT_NAMED, key="wm_named")
        if n_named > wm.DEFAULT_NAMED:
            st.caption(
                f"More than {wm.DEFAULT_NAMED} hues are hard to tell apart on a map: "
                "use hover and the legend as the secondary encoding."
            )
    scope_label = st.selectbox("Zoom", list(wm.SCOPES), key="wm_scope")
    small = st.checkbox(
        "Markers for small countries", value=True, help="Luxembourg, Singapore, Hong Kong, ... at centroids"
    )

metric_def = wm.METRICS[metric]
scope = wm.SCOPES[scope_label]

# ------------------------------------------------------------------------------------------------ map
selected_iso3 = None
if mode == "Single week":
    week = st.select_slider(
        "ISO week", options=week_list, value=wm.default_week(weeks), format_func=week_label, key="wm_week"
    )
    df = query_df(wm.WEEK_MAP_SQL, [week])
    glob = query_df(wm.GLOBAL_WEEK_SQL, [week])
    if df.empty:
        st.warning("No mappable countries charted this week.")
        st.stop()

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Countries charted", f"{len(df)}")
    top_tracks = wm.rank_categories(wm.add_labels(df), "track", 1)
    if not top_tracks.empty:
        c2.metric(
            "Most widespread #1",
            top_tracks["name"].iloc[0],
            f"#1 in {top_tracks['countries'].iloc[0]} countries",
            delta_color="off",
        )
    if not glob.empty:
        g = glob.iloc[0]
        c3.metric(
            "Global #1",
            f"{g.top_track_name} – {g.top_track_artist}",
            f"{fmt_int(g.top_track_streams)} streams",
            delta_color="off",
        )
        c4.metric(
            "Global top artist",
            g.top_artist_name,
            f"{fmt_int(g.top_artist_streams)} streams",
            delta_color="off",
        )

    fig = wm.map_figure(
        df,
        metric,
        n_named=n_named,
        small_markers=small,
        scope=scope,
        title=f"{metric_def.label} by country · {week_label(week)}",
    )
    event = st.plotly_chart(fig, width="stretch", on_select="rerun", selection_mode="points", key="wm_map")
    try:  # click-through: a clicked country drives the details panel below
        points = event.selection.points if event else []
        selected_iso3 = next(
            (
                p.get("location") or p.get("customdata")
                for p in points
                if p.get("location") or p.get("customdata")
            ),
            None,
        )
    except AttributeError:
        selected_iso3 = None
    st.caption(
        "Hover for details; click a country to open it below. #1 = most streams summed over the ISO week "
        "(can differ from the daily #1). Small countries are drawn as dots at their centroid."
    )
    with st.expander("Data"):
        cols = [
            "country_name", "region", "days", "top_track_name", "top_track_artist", "top_track_streams",
            "top_track_share", "top_artist_name", "top_artist_streams", "top_artist_share",
            "total_streams", "streams_per_day", "local_share",
        ]  # fmt: skip
        st.dataframe(df[cols], hide_index=True, width="stretch")
else:
    years = sorted({w.year for w in week_list})
    a, b = st.columns([3, 2])
    y0, y1 = a.select_slider(
        "Years", options=years, value=(max(years[0], years[-1] - 1), years[-1]), key="wm_years"
    )
    step = b.radio(
        "Frame every",
        [1, 4, 13],
        index=1,
        horizontal=True,
        format_func=lambda s: {1: "week", 4: "4 weeks", 13: "quarter"}[s],
        key="wm_step",
    )
    window = [w for w in week_list if y0 <= w.year <= y1]
    frames = wm.subsample_weeks(window, step)
    df = query_df(wm.RANGE_MAP_SQL, [window[0], window[-1]])
    df["week"] = pd.to_datetime(df["week"]).dt.date
    df = df[df["week"].isin(frames)]
    fig = wm.animated_map_figure(
        df,
        metric,
        n_named=n_named,
        small_markers=small,
        scope=scope,
        title=f"{metric_def.label} by country · {y0}–{y1}, {len(frames)} frames",
    )
    plot(fig)
    st.caption(
        "Press ▶ Play or drag the slider. Colours are fixed for the whole animation: the most widespread "
        "#1s across all frames are named, the rest are grey."
    )
    with st.expander("Data"):
        st.dataframe(
            df[["iso_week", "country_name", "top_track_name", "top_track_artist", "top_artist_name"]
               + ([metric_def.column] if metric_def.kind == "sequential" else [])],
            hide_index=True,
            width="stretch",
        )  # fmt: skip
    week = frames[-1]

# ------------------------------------------------------------------------------------ country details
countries = query_df(wm.COUNTRIES_SQL)
names = dict(zip(countries["country"], countries["country_name"], strict=True))
iso3_to_iso2 = dict(zip(df["iso3"], df["country"], strict=False))
options = list(countries["country"])
if selected_iso3 in iso3_to_iso2:
    st.session_state["wm_country"] = iso3_to_iso2[selected_iso3]
elif st.session_state.get("wm_country") not in options:
    st.session_state["wm_country"] = "us" if "us" in options else options[0]

st.subheader("Country details")
country = st.selectbox("Country", options, format_func=lambda c: names.get(c, c), key="wm_country")
left, right = st.columns(2)
with left:
    top = query_df(wm.COUNTRY_WEEK_TOP_SQL, [country, week, week, 10])
    st.markdown(f"**Top 10 tracks in {names.get(country, country)} · {week_label(week)}**")
    if top.empty:
        st.info("This country has no Top 200 chart for this week.")
    else:
        st.dataframe(top, hide_index=True, width="stretch")
with right:
    runs_all = query_df(wm.RUNS_SQL, [week_list[0], week_list[-1]])
    mine = runs_all[runs_all["country"] == country].sort_values(["weeks", "start_week"], ascending=False)
    st.markdown(f"**Longest #1 runs in {names.get(country, country)}**")
    st.dataframe(
        mine[["track_name", "artist_name", "weeks", "start_week", "end_week"]].head(10),
        hide_index=True,
        width="stretch",
    )

# --------------------------------------------------------------------------------------- timeline
st.subheader("#1 timeline")
default_countries = [c for c in options if c != "global"][:7]
picked = st.multiselect(
    "Countries",
    options,
    default=(["global"] if "global" in options else []) + default_countries,
    format_func=lambda c: names.get(c, c),
    key="wm_timeline_countries",
)
t0, t1 = st.select_slider(
    "Period",
    options=week_list,
    value=(week_list[max(0, len(week_list) - 105)], week_list[-1]),
    format_func=week_label,
    key="wm_timeline_period",
)
runs = query_df(wm.RUNS_SQL, [t0, t1])
runs = runs[runs["country"].isin(picked)]
if runs.empty:
    st.info("Pick at least one country with data in this period.")
else:
    order = [names.get(c, c) for c in picked if c in set(runs["country"])]
    fig = wm.timeline_figure(
        runs,
        order,
        n_named=wm.MAX_NAMED,
        title=f"Weekly #1 track · {week_label(t0)} → {week_label(t1)}",
        start=t0,
        end=t1,
    )
    fig.update_xaxes(range=[pd.Timestamp(t0), pd.Timestamp(t1) + pd.Timedelta(days=7)])
    plot(fig)
    with st.expander("Data"):
        st.dataframe(
            runs[["country_name", "track_name", "artist_name", "start_week", "end_week", "weeks", "streams"]],
            hide_index=True,
            width="stretch",
        )

st.subheader("Longest-running #1s")
per_country = st.radio("Runs per country", [1, 3], horizontal=True, key="wm_runs_per_country")
longest = query_df(wm.LONGEST_RUNS_SQL, [per_country])
st.dataframe(
    longest,
    hide_index=True,
    width="stretch",
    column_config={
        "country_name": "Country",
        "track_name": "Track",
        "artist_name": "Artist",
        "weeks": st.column_config.ProgressColumn(
            "Weeks at #1",
            format="%d",
            min_value=0,
            max_value=int(longest["weeks"].max()) if not longest.empty else 1,
        ),
        "streams": st.column_config.NumberColumn("Streams while #1", format="compact"),
    },
)
st.caption(
    "A run is consecutive ISO weeks with the same #1 (by weekly Top 200 streams); a missing chart week "
    "ends a run. Local-only hits share = streams from tracks not on that week's Global Top 200 "
    "(a proxy: the source has no language field)."
)
