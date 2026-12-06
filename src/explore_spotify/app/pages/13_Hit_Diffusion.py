"""Page 13 - Hit Diffusion: how songs spread across countries, and which countries chart hits first."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from explore_spotify.analytics import diffusion as dif
from explore_spotify.app.common import page_setup, plot, query_df, require_data
from explore_spotify.viz.theme import fmt_int

page_setup(
    "Hit Diffusion",
    "How songs travel from country to country on the Spotify Top 200 (2017–2021), and who charts them first.",
    icon="🌍",
)
require_data(["diffusion_tracks"], hint="explore-spotify ingest charts && explore-spotify build")

elig = query_df(dif.ELIGIBILITY_SQL).iloc[0]
with st.expander("How first appearances are counted (censoring)", expanded=False):
    st.markdown(
        f"""
A **first appearance** is the first day a track is on a country's Top 200. It only means *the song arrived*
if we were already watching that chart, so the page ignores appearances we cannot trust:

* **Tracks already charting when the data starts** - anything first seen in the first 14 days of the data
  (from {pd.Timestamp(elig["data_start"]):%Y-%m-%d}) is dropped entirely: it was probably charting before.
  {fmt_int(elig["eligible"])} of {fmt_int(elig["tracks"])} Top 200 tracks remain.
* **Countries whose data starts late** (South Korea 2021, Russia/Ukraine 2020, Egypt, India, Saudi Arabia,
  UAE, Morocco 2019, ...) - first appearances in that country's first 14 days don't count, and neither do
  tracks that first charted anywhere before that country's data began.
* **Holes in the data** - the 14 days after a gap of more than 7 missing days (Luxembourg, Nicaragua and
  Bulgaria have long ones) are treated like a fresh start.

The **origin** is the earliest counted country (ties: most streams there). Many big releases debut in
dozens of countries the same day, so options below let you focus on songs that spread gradually. Charts
are daily, so a one-day lead for New Zealand / Australia is often just the release going live in their
time zone first.
"""
    )
    a, b = st.columns([3, 2])
    a.markdown("**Chart coverage** (latest starts first)")
    a.dataframe(query_df(dif.COVERAGE_SQL), hide_index=True, width="stretch", height=260)
    b.markdown("**(track, country) first appearances**")
    b.dataframe(query_df(dif.CENSOR_SUMMARY_SQL), hide_index=True, width="stretch")

track_tab, leader_tab, travel_tab = st.tabs(["Track journey", "Leading countries", "Traveling hits"])

# ------------------------------------------------------------------------------------ track journey
with track_tab:
    c1, c2 = st.columns([2, 3])
    query = c1.text_input(
        "Search a track",
        key="hd_query",
        placeholder="e.g. dance monkey, jerusalema, supalonely",
        help="Matches title and artists (same search as the Chart Explorer). Empty = most-traveled first.",
    )
    results = query_df(*dif.search_tracks_sql(query, 30))
    if results.empty:
        c2.selectbox("Track", ["No matching tracks"], disabled=True, key="hd_track_none")
        st.info("No observable track matches that search (tracks censored at the data start are excluded).")
    else:
        labels = {r["track_id"]: dif.track_label(r) for _, r in results.iterrows()}
        track_id = c2.selectbox(
            "Track", list(labels), format_func=labels.get, key=f"hd_track_{query}", index=0
        )
        t = results[results["track_id"] == track_id].iloc[0]
        countries = query_df(*dif.track_countries_sql(track_id))
        daily = query_df(*dif.track_daily_sql(track_id))

        k1, k2, k3, k4, k5 = st.columns(5)
        k1.metric(
            "Origin",
            t["origin_country_name"],
            f"{pd.Timestamp(t['origin_date']):%Y-%m-%d}"
            + (f" · tied with {int(t['n_origin_ties']) - 1}" if t["n_origin_ties"] > 1 else ""),
            delta_color="off",
        )
        k2.metric(
            "Countries reached",
            int(t["countries_reached"]),
            f"{int(t['countries_charted'])} incl. censored",
            delta_color="off",
        )
        k3.metric(
            "Days to 50% of them", int(t["days_to_half"]), help="Half of countries_reached, rounded up."
        )
        k4.metric("Days to the last", int(t["days_to_all"]))
        if pd.isna(t["global_first_date"]):
            k5.metric("Global Top 200", "–", "never charted (or censored)", delta_color="off")
        else:
            lead = int(t["origin_lead_days"])
            k5.metric(
                "Global Top 200",
                f"{pd.Timestamp(t['global_first_date']):%Y-%m-%d}",
                f"{lead} days after origin · peak #{int(t['global_peak'])}",
                delta_color="off",
            )
        if t["days_observed"] < 90:
            st.caption(
                f"⚠️ Only {int(t['days_observed'])} days of data after its origin: it may still be spreading."
            )

        arrival = st.radio(
            "Map arrival in",
            ["Top 200", "Top 10"],
            horizontal=True,
            key="hd_arrival",
            help="Top 10: days after the origin's first Top 200 day until it entered each country's top 10.",
        )
        col = "days_after_origin" if arrival == "Top 200" else "top10_days_after_origin"
        plot(
            dif.lag_map_figure(
                countries,
                col,
                title=f"{t['name']}: days after {t['origin_country_name']} until it hit each {arrival}",
            )
        )
        st.caption(
            "Grey = charted there but the date is censored (hover for why) or, for Top 10, never made it."
        )

        curve = dif.spread_curve(countries, daily)
        plot(dif.spread_figure(curve, t["origin_date"], title=f"{t['name']}: spread over time"))
        st.caption(
            "Cumulative lines count only uncensored first appearances; 'charting that day' counts every "
            "country (Global excluded) with the track on its Top 200 that day."
        )
        with st.expander("Data", expanded=False):
            st.dataframe(
                countries.assign(censor_reason=countries["censor_reason"].map(dif.CENSOR_REASONS).fillna("")),
                hide_index=True,
                width="stretch",
                column_config={
                    "streams": st.column_config.NumberColumn("streams", format="compact"),
                    "iso3": None,
                },
            )
            st.markdown("**Spread curve**")
            st.dataframe(curve, hide_index=True, width="stretch")

# ----------------------------------------------------------------------------------- leaders
with leader_tab:
    c1, c2, c3, c4 = st.columns(4)
    g_top = c1.number_input("Global hit: reached Global top", 1, 200, 50, step=10, key="hd_gtop")
    n_min = c2.number_input("… or charted in ≥ N countries", 2, 70, 30, step=5, key="hd_nmin")
    gradual = c3.checkbox(
        "Only gradual spreaders",
        value=True,
        key="hd_gradual",
        help="Keep hits that took ≥ 7 days to reach half their countries. Same-day worldwide debuts make "
        "every country 'first' and carry no leading signal.",
    )
    no_rev = c4.checkbox(
        "Exclude catalogue revivals",
        value=True,
        key="hd_norev",
        help="Drop songs that took more than a year to reach half their countries (old songs resurfacing).",
    )
    hf = dif.HitFilter(
        global_top=int(g_top),
        min_countries=int(n_min),
        min_days_to_half=7 if gradual else 0,
        max_days_to_half=365 if no_rev else None,
    )
    n_hits = int(query_df(*dif.hits_count_sql(hf))["n"].iloc[0])
    lead_df = query_df(*dif.leaders_sql(hf))
    min_hits = max(1, min(20, n_hits // 5))
    ranked = lead_df[lead_df["hits_charted"] >= min_hits].reset_index(drop=True)
    st.caption(
        f"{fmt_int(n_hits)} global hits match. Leader score = share of the global hits a country could "
        f"have seen (data already observed when the hit first charted) that it charted on the origin day. "
        f"Countries that charted fewer than {min_hits} of them are not ranked."
    )
    if ranked.empty:
        st.info("No country charted enough of these hits; loosen the filters.")
    else:
        left, right = st.columns([2, 3])
        with left:
            top_n = 20
            plot(dif.leader_bar_figure(ranked, top_n, title=f"Who charts global hits first (top {top_n})"))
        with right:
            metric = st.radio(
                "Map",
                ["leader_score", "median_lead_days"],
                format_func={"leader_score": "Leader score", "median_lead_days": "Median lead vs Global"}.get,
                horizontal=True,
                key="hd_leader_metric",
            )
            title = (
                "Share of global hits charted on the origin day"
                if metric == "leader_score"
                else "Median days ahead of (+) / behind (−) the Global Top 200"
            )
            plot(dif.leader_map_figure(ranked, metric, title=title))

        order = ranked["country_name"].head(15).tolist()
        dist = query_df(*dif.lead_distribution_sql(hf, ranked["country"].head(15).tolist()))
        plot(
            dif.lead_box_figure(
                dist, order, title="Lead / lag vs the Global Top 200 per hit (top 15 leaders, ±60 days shown)"
            )
        )
        with st.expander("Data", expanded=False):
            st.dataframe(
                ranked,
                hide_index=True,
                width="stretch",
                column_config={
                    "leader_score": st.column_config.NumberColumn("leader_score", format="percent"),
                    "pct_before_global": st.column_config.NumberColumn("pct_before_global", format="percent"),
                    "iso3": None,
                },
            )
            st.markdown("**Per hit (lead vs Global, lag behind origin)**")
            st.dataframe(dist, hide_index=True, width="stretch")

# ----------------------------------------------------------------------------------- traveling hits
with travel_tab:
    origins = query_df(*dif.countries_sql())
    origin_names = dict(zip(origins["origin_country"], origins["name"], strict=True))
    c1, c2, c3 = st.columns([2, 2, 2])
    sort = c1.selectbox("Sort by", list(dif.SORTS), format_func=lambda s: dif.SORTS[s][0], key="hd_sort")
    min_c = c2.slider("Min countries reached", 2, 70, 30, key="hd_travel_min")
    origin = c3.selectbox(
        "Origin country",
        [None, *origins["origin_country"].tolist()],
        format_func=lambda c: "Any" if c is None else origin_names.get(c, c),
        key="hd_origin",
    )
    d1, d2 = st.columns(2)
    no_sim = d1.checkbox("Exclude same-day worldwide debuts (50% on day 0)", value=True, key="hd_nosim")
    no_rev2 = d2.checkbox("Exclude catalogue revivals (> 1 year to 50%)", value=True, key="hd_norev2")
    trav = query_df(
        *dif.traveling_sql(
            sort=sort,
            min_countries=min_c,
            exclude_simultaneous=no_sim,
            exclude_revivals=no_rev2,
            origin=origin,
        )
    )
    if trav.empty:
        st.info("No tracks match these filters.")
    else:
        st.dataframe(
            trav.drop(columns=["track_id"]),
            hide_index=True,
            width="stretch",
            column_config={
                "name": "Track",
                "artists": "Artists",
                "origin_country_name": "Origin",
                "origin_date": st.column_config.DateColumn("Origin date"),
                "countries_reached": st.column_config.ProgressColumn(
                    "Countries", format="%d", min_value=0, max_value=int(trav["countries_reached"].max())
                ),
                "countries_charted": "Incl. censored",
                "n_origin_ties": "Origin-day countries",
                "days_to_half": "Days to 50%",
                "days_to_all": "Days to last",
                "global_peak": "Global peak",
                "origin_lead_days": "Days to Global chart",
                "days_observed": "Days of data after origin",
            },
        )
        st.caption(
            "Countries = uncensored first appearances. Tracks with few 'days of data after origin' "
            "(late 2021) may not have finished spreading. Search a title in the Track journey tab to map it."
        )
