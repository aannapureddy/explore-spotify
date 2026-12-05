"""Page 10 - Chart Explorer: search a track or artist, follow its rank across countries, and see the
weekly top 10 of any country as a bump chart."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from explore_spotify.analytics import chartexp
from explore_spotify.app.common import page_setup, plot, query_df, require_data
from explore_spotify.viz.theme import fmt_int

page_setup(
    "Chart Explorer", "Rank trajectories across countries and weekly bump charts, 2017–2021", icon="📈"
)
require_data(["chart_entries", "chartexp_track_summary"], hint="explore-spotify ingest charts")

ss = st.session_state
labels: dict[str, str] = ss.setdefault("ce_labels", {})

# ------------------------------------------------------------------------------------ sidebar
with st.sidebar:
    chart = st.radio(
        "Chart",
        list(chartexp.CHARTS),
        format_func=chartexp.CHARTS.get,
        horizontal=True,
        key="ce_chart",
        help="Viral 50 has positions only (no stream counts).",
    )
    mode = st.radio("Search for", ["Tracks", "Artists"], horizontal=True, key="ce_mode")
    query = st.text_input(
        "Search",
        key="ce_query",
        placeholder="e.g. blinding lights, weeknd, despacito",
        help="Matches title and artists; every word must appear, or a close spelling (Jaro-Winkler).",
    )

    if mode == "Artists":
        artists = query_df(*chartexp.search_artists_sql(query, chart))
        if artists.empty:
            st.caption("No matching artists.")
            results = artists.iloc[0:0]
        else:
            artist_id = st.selectbox(
                "Artist",
                artists["artist_id"].tolist(),
                format_func=dict(zip(artists["artist_id"], artists["name"], strict=True)).get,
                key=f"ce_artist_{chart}_{query}",
            )
            results = query_df(*chartexp.artist_tracks_sql(artist_id, chart))
    else:
        results = query_df(*chartexp.search_tracks_sql(query, chart))

    for _, row in results.iterrows():
        labels[row["track_id"]] = chartexp.track_label(row)
    result_ids = results["track_id"].tolist() if not results.empty else []
    if "ce_tracks" not in ss:
        ss["ce_tracks"] = result_ids[:1]
    current = [t for t in ss["ce_tracks"] if t in labels]
    ss["ce_tracks"] = current
    track_ids: list[str] = st.multiselect(
        f"Tracks (max {chartexp.MAX_SERIES})",
        list(dict.fromkeys(current + result_ids)),
        key="ce_tracks",
        format_func=lambda t: labels.get(t, t),
        max_selections=chartexp.MAX_SERIES,
        help="Pick from the search results; selections stay while you search for more.",
    )

with st.expander(f"Search results ({len(results)})", expanded=False):
    st.dataframe(results, hide_index=True)

# --------------------------------------------------------------------------------------- KPIs
if track_ids:
    k = query_df(*chartexp.kpis_sql(track_ids, chart)).iloc[0]
    if pd.isna(k["peak_position"]):
        st.info(f"The selected track(s) never charted on the {chartexp.CHARTS[chart]}.")
    else:
        what = "selected tracks" if len(track_ids) > 1 else "this track"
        st.caption(
            f"Whole chart life of {what} on the {chartexp.CHARTS[chart]}, all countries: "
            f"{k['first_date']:%Y-%m-%d} → {k['last_date']:%Y-%m-%d}"
        )
        c1, c2, c3, c4, c5 = st.columns(5)
        gp = "" if pd.isna(k["global_peak"]) else f"Global #{int(k['global_peak'])}"
        c1.metric("Peak position", f"#{int(k['peak_position'])}", gp or None, delta_color="off")
        c2.metric("Days on chart", fmt_int(k["days_on_chart"]), help="Distinct dates on any country's chart.")
        c3.metric("Weeks on chart", fmt_int(k["weeks_on_chart"]), help="Distinct ISO weeks with ≥ 1 day.")
        c4.metric("Countries", fmt_int(k["countries"]), help="Countries charted in (Global not counted).")
        c5.metric(
            "Total streams",
            "n/a" if chart == "viral50" or pd.isna(k["total_streams"]) else fmt_int(k["total_streams"]),
            help="Per track: streams while on the Global Top 200 (worldwide, no double counting); "
            "for tracks that never made Global, the sum over country Top 200s. Viral 50 has no streams.",
        )
else:
    st.info("Search in the sidebar and pick one or more tracks to see their chart life.", icon="🔎")

# ------------------------------------------------------------------------------ trajectory
st.subheader("Rank trajectory")
if track_ids:
    per_country = query_df(*chartexp.track_countries_sql(track_ids, chart))
    country_names = dict(zip(per_country["country"], per_country["country_name"], strict=True))
    col_a, col_b = st.columns([4, 1])
    with col_a:
        countries = st.multiselect(
            "Countries",
            per_country["country"].tolist(),
            default=chartexp.default_countries(per_country),
            format_func=lambda c: country_names.get(c, c),
            max_selections=chartexp.MAX_SERIES,
            key=f"ce_countries_{chart}_{'|'.join(track_ids)}",
            help="Defaults to Global plus the countries where the selection streamed most.",
        )
    with col_b:
        freq = st.radio(
            "Resolution",
            ["D", "W"],
            format_func={"D": "Daily", "W": "Weekly"}.get,
            horizontal=True,
            key="ce_freq",
            help="Weekly = mean daily position on the days the track charted in that ISO week.",
        )
    keys, dropped = chartexp.series_keys(track_ids, countries)
    if dropped:
        st.warning(
            f"Showing the first {chartexp.MAX_SERIES} track × country lines ({dropped} more hidden). "
            "Select fewer tracks or countries."
        )
    if countries:
        use_tracks = list(dict.fromkeys(t for t, _ in keys))
        use_countries = list(dict.fromkeys(c for _, c in keys))
        traj = query_df(*chartexp.trajectory_sql(use_tracks, use_countries, chart, freq))
        if dropped:
            wanted = set(keys)
            traj = traj[[k in wanted for k in zip(traj["track_id"], traj["country"], strict=True)]]
        plot(chartexp.trajectory_figure(traj, use_tracks, use_countries, chart, freq))
        st.caption("Gaps = off the chart (or no chart published that day). #1 is at the top.")
        with st.expander("Data"):
            st.dataframe(traj, hide_index=True)
    else:
        st.info("Pick at least one country.")
    with st.expander("By country"):
        st.dataframe(per_country, hide_index=True)
else:
    st.caption("Select a track to plot its rank over time.")

# ------------------------------------------------------------------------------- bump chart
st.subheader("Weekly top 10")
ranges = query_df(*chartexp.week_range_sql(chart))
if ranges.empty:
    st.info("No weekly chart data for this chart type.")
    st.stop()
range_by_country = ranges.set_index("country")
col_c, col_d = st.columns([1, 2])
with col_c:
    country = st.selectbox(
        "Country",
        ranges["country"].tolist(),
        format_func=dict(zip(ranges["country"], ranges["country_name"], strict=True)).get,
        key=f"ce_bump_country_{chart}",
    )
first_week = pd.Timestamp(range_by_country.at[country, "first_week"]).date()
last_week = pd.Timestamp(range_by_country.at[country, "last_week"]).date()
peak_week = None
if track_ids:
    pk = query_df(*chartexp.peak_week_sql(track_ids, country, chart))
    if not pk.empty:
        peak_week = pd.Timestamp(pk.iloc[0]["week"]).date()
default_start, default_end = chartexp.default_window(first_week, last_week, peak_week)
with col_d:
    picked = st.date_input(
        "Weeks",
        value=(default_start, default_end),
        min_value=first_week,
        max_value=last_week,
        key=f"ce_bump_range_{chart}_{country}_{peak_week}",
        help="Defaults to 26 weeks around the selected track's best week here, else the latest 26 weeks.",
    )
start, end = picked if isinstance(picked, tuple | list) and len(picked) == 2 else (default_start, default_end)
weekly = query_df(*chartexp.weekly_top_sql(country, chart, start, end, top_n=10))
if weekly.empty:
    st.info("No weeks in that range.")
else:
    plot(
        chartexp.bump_figure(
            weekly, chart, range_by_country.at[country, "country_name"], top_n=10, highlight=track_ids
        )
    )
    size = chartexp.CHART_SIZE[chart]
    st.caption(
        f"Weekly rank = tracks ordered by their **average daily position** across the ISO week (Mon–Sun), "
        f"counting days off the chart as #{size + 1}. Coloured: your selected tracks, then the tracks with "
        "the most weeks in the top 10; others are grey. Lines break when a track leaves the top 10."
    )
    with st.expander("Data"):
        st.dataframe(weekly, hide_index=True)
