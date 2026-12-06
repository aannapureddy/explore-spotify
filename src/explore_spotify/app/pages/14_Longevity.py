"""Page 14: Longevity & Dominance - how long hits last and how concentrated each market is."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from explore_spotify.analytics import longevity as lg
from explore_spotify.app.common import page_setup, plot, query_df, require_data
from explore_spotify.viz import theme
from explore_spotify.viz.theme import fmt_int

page_setup(
    "Longevity & Dominance",
    "How long do hits last on the daily Top 200, who are the one-hit wonders, and how concentrated is "
    "each market? (Spotify Charts 2017–2021)",
    icon="⏳",
)
require_data(["longevity_runs"], hint="explore-spotify ingest charts")

countries = query_df(lg.COUNTRIES_SQL)
names = dict(zip(countries["country"], countries["country_name"], strict=True))
country_options = list(countries["country"])  # biggest markets first
options = query_df(lg.OPTIONS_SQL)

# ----------------------------------------------------------------------------------------- controls
with st.sidebar:
    st.header("Runs")
    scope_options = [None, *country_options]
    country = st.selectbox(
        "Country",
        scope_options,
        index=scope_options.index("global") if "global" in scope_options else 0,
        format_func=lambda c: "All countries" if c is None else names.get(c, c),
        key="lg_country",
    )
    first_only = st.checkbox(
        "First run only",
        value=False,
        help="Ignore re-entries: only each track's first run in a country.",
        key="lg_first",
    )
    include_left = st.checkbox(
        "Include runs already charting when the data starts",
        value=False,
        help="Their real debut (and length) is unknown, so they are left out by default.",
        key="lg_left",
    )
    st.caption(
        f"A **run** is consecutive days on a country's Top 200. Days with no chart at all (scrape gaps, up "
        f"to {lg.MAX_MISSING_DAYS} in a row) are bridged; a longer outage ends the run as *censored*. "
        "Runs still charting when the data stops are right-censored and handled by Kaplan–Meier."
    )

run_kw = dict(first_run_only=first_only, include_left_censored=include_left)
scope_label = "all countries" if country is None else names.get(country, country)

# --------------------------------------------------------------------------------------------- KPIs
overall = lg.kaplan_meier(query_df(*lg.survival_counts_query("none", country=country, **run_kw)))
stats = query_df(*lg.run_stats_query(country, **run_kw))
ohw_scope = country or lg.ALL
ohw_count = query_df(
    "SELECT count(*) AS n FROM longevity_artists WHERE scope = ? AND titles = 1 AND lead_titles = 1",
    [ohw_scope],
)
k1, k2, k3, k4 = st.columns(4)
runs_n = int(stats["runs"].iloc[0]) if not stats.empty else 0
k1.metric("Runs analysed", fmt_int(runs_n), f"{fmt_int(stats['tracks'].iloc[0])} tracks", delta_color="off")
med = lg.median_survival(overall) if not overall.empty else None
k2.metric("Median run", "–" if med is None else f"{med:,.0f} days", help="Kaplan–Meier median")
k3.metric("Still charting after 30 days", "–" if overall.empty else f"{lg.survival_at(overall, 30):.0%}")
k4.metric("One-hit wonders", fmt_int(int(ohw_count["n"].iloc[0])), f"in {scope_label}", delta_color="off")

# ----------------------------------------------------------------------------------------- survival
st.subheader("How long do runs last?")
a, b, c, d = st.columns([2, 3, 1.3, 1])
group_by = a.radio(
    "Compare by", list(lg.GROUPINGS), format_func=lg.GROUPINGS.get, horizontal=True, key="lg_group"
)
if group_by == "tier":
    all_groups = lg.DEBUT_TIERS
    groups = all_groups
    b.caption("Debut position tiers: Top 10 · 11–50 · 51–200.")
else:
    all_groups = (
        options[options["kind"] == group_by].sort_values("runs", ascending=False)["value"].tolist()
        if group_by == "region"
        else sorted(options.loc[options["kind"] == "year", "value"].tolist())
    )
    if group_by == "region":
        default = [g for g in all_groups if g != "Global"][: lg.MAX_GROUPS]
    else:
        default = list(dict.fromkeys([all_groups[0], all_groups[len(all_groups) // 2], all_groups[-1]]))
    groups = b.multiselect(
        f"{lg.GROUPINGS[group_by]}s (max {lg.MAX_GROUPS})",
        all_groups,
        default=default,
        max_selections=lg.MAX_GROUPS,
        key=f"lg_groups_{group_by}",
    )
unit = c.radio("Unit", list(lg.UNITS), horizontal=True, format_func=lambda u: f"{u}s", key="lg_unit")
log_x = d.checkbox("Log time axis", value=True, key="lg_logx")

surv_country = None if group_by == "region" else country
if not groups:
    st.info("Pick at least one group to compare.")
else:
    counts = query_df(
        *lg.survival_counts_query(group_by, country=surv_country, groups=groups, unit=unit, **run_kw)
    )
    curves = lg.kaplan_meier_by_group(counts)
    order = [g for g in all_groups if g in set(curves["group"])]
    curves = pd.concat([curves[curves["group"] == g] for g in order]) if order else curves
    if curves.empty:
        st.info("No runs match these filters.")
    else:
        where = "all countries" if surv_country is None else names.get(surv_country, surv_country)
        fig = lg.survival_figure(
            curves,
            lg.group_colors(all_groups),
            unit=unit,
            log_x=log_x,
            title=f"Kaplan–Meier survival of Top 200 runs by {lg.GROUPINGS[group_by].lower()} · {where}",
        )
        plot(fig)
        st.caption(
            "Each curve is the share of runs still on the chart after *t* "
            f"{unit}s; shaded = 95% confidence band (Greenwood, log-log). ◆ marks the median. Runs still "
            "charting when the data ends are right-censored, not counted as drop-outs."
            + (" Region comparison always uses all countries in each region." if group_by == "region" else "")
        )
        summary = lg.survival_summary(curves, at=(7, 30, 90, 365) if unit == "day" else (1, 4, 13, 52))
        with st.expander("Data"):
            st.dataframe(summary, hide_index=True, width="stretch")
            st.dataframe(curves, hide_index=True, width="stretch")

# ------------------------------------------------------------------------------------------- scatter
st.subheader("Does a high debut mean a long life?")
points = query_df(*lg.scatter_points_query(country, limit=4000, **run_kw))
if points.empty:
    st.info("No runs match these filters.")
else:
    medians = lg.median_by_debut(query_df(*lg.survival_counts_query("bucket", country=country, **run_kw)))
    rho = stats["spearman"].iloc[0]
    fig = lg.scatter_figure(
        points,
        medians,
        title=(
            f"Debut position vs run length · {scope_label} ({fmt_int(len(points))} of {fmt_int(runs_n)} runs)"
        ),
    )
    plot(fig)
    st.caption(
        "A deterministic sample of up to 4,000 runs (hover for the track). The orange line is the "
        "Kaplan–Meier median run length per 10 debut positions, using every run, not just the sample."
        + ("" if pd.isna(rho) else f" Spearman rank correlation (debut position vs run length): {rho:.2f}.")
    )
    with st.expander("Data"):
        st.dataframe(medians, hide_index=True, width="stretch")
        st.dataframe(points, hide_index=True, width="stretch")

# ----------------------------------------------------------------------------------- one-hit wonders
st.subheader("One-hit wonders")
e, f = st.columns([2, 2])
ohw_options = [lg.ALL, *country_options]
scope = e.selectbox(
    "Where",
    ohw_options,
    index=ohw_options.index(ohw_scope),
    format_func=lambda s: "Any chart (all countries)" if s == lg.ALL else names.get(s, s),
    key="lg_ohw_scope",
)
include_featured = f.checkbox(
    "Include featured-only artists",
    value=False,
    help="Artists whose only charting title credits them as a guest, not the lead.",
    key="lg_featured",
)
ohw = query_df(*lg.one_hit_wonders_query(scope, include_featured=include_featured, limit=500))
st.caption(
    "Artists with exactly **one** distinct charting title (titles are normalised, so the same song under "
    "different market ids counts once). Every credited artist counts, so a featured guest who also has a "
    "hit of their own is not a one-hit wonder."
)
st.dataframe(
    ohw.drop(columns=["artist_id", "top_track_id"]),
    hide_index=True,
    width="stretch",
    column_config={
        "artist_name": "Artist",
        "hit": "The hit",
        "hit_lead_artist": "Hit's lead artist",
        "is_lead": st.column_config.CheckboxColumn("Lead credit"),
        "peak_position": "Peak",
        "longest_run_days": st.column_config.NumberColumn("Longest run (days)"),
        "chart_days": "Days on chart",
        "countries": "Countries",
        "streams": st.column_config.NumberColumn("Streams", format="compact"),
        "first_date": st.column_config.DateColumn("First charted"),
    },
)
ohw_counts = query_df(*lg.one_hit_counts_query(include_featured=include_featured))
if not ohw_counts.empty:
    plot(
        lg.one_hit_bar_figure(
            ohw_counts, top=30, title="One-hit wonders by country (top 30; hover for share of artists)"
        )
    )
    with st.expander("Data"):
        st.dataframe(ohw_counts, hide_index=True, width="stretch")

# ------------------------------------------------------------------------------------- concentration
st.subheader("How concentrated is each market?")
conc_countries = [
    c
    for c in country_options
    if c in set(query_df("SELECT DISTINCT country FROM longevity_concentration")["country"])
]
g1, g2 = st.columns([3, 2])
picked = g1.multiselect(
    f"Countries (max {lg.MAX_COUNTRIES})",
    conc_countries,
    default=conc_countries[:5],
    max_selections=lg.MAX_COUNTRIES,
    format_func=lambda c: names.get(c, c),
    key="lg_conc_countries",
)
metric = g2.radio(
    "Measure",
    list(lg.CONCENTRATION_METRICS),
    format_func=lg.CONCENTRATION_METRICS.get,
    key="lg_metric",
)
if not picked:
    st.info("Pick at least one country.")
else:
    colors = theme.color_map(picked)
    conc = query_df(*lg.concentration_query(picked))
    plot(
        lg.concentration_figure(
            conc, metric, picked, names, colors, title=f"{lg.CONCENTRATION_METRICS[metric]} by month"
        )
    )
    st.caption(
        "Streams are credited to each track's lead artist and measured among artists who made the Top 200 "
        "that month (a truncated distribution): 0 = every charting artist gets the same streams, → 1 = one "
        "artist takes them all. Top-10 share = the month's 10 biggest artists' share of Top 200 streams."
    )
    with st.expander("Data"):
        st.dataframe(conc, hide_index=True, width="stretch")

    months = pd.to_datetime(query_df(lg.MONTHS_SQL)["month"]).dt.date.tolist()
    month = st.select_slider(
        "Lorenz curve month",
        options=months,
        value=months[-2] if len(months) > 1 else months[-1],
        format_func=lambda m: f"{m:%b %Y}",
        key="lg_month",
    )
    streams = query_df(*lg.lorenz_input_query(picked, month))
    if streams.empty:
        st.info("None of the selected countries charted that month.")
    else:
        plot(
            lg.lorenz_figure(
                streams, picked, names, colors, title=f"Lorenz curve of artist streams · {month:%B %Y}"
            )
        )
        st.caption(
            "The further a curve bows below the dashed diagonal, the more streams go to a few artists. "
            "Gini = twice the area between the diagonal and the curve."
        )
        with st.expander("Data"):
            top = streams.sort_values("streams", ascending=False).groupby("country").head(10)
            st.dataframe(top, hide_index=True, width="stretch")
