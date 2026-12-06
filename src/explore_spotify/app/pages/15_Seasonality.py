"""Page 15: Seasonality - calendar heatmaps, holiday resurgence, day-of-week and year-over-year effects."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from explore_spotify.analytics import seasonality as sz
from explore_spotify.app.common import page_setup, plot, query_df, require_data
from explore_spotify.viz.theme import fmt_int

page_setup(
    "Seasonality",
    "Temporal rhythms in the daily Spotify Top 200 (2017–2021): calendars, Christmas comebacks, "
    "weekday effects and year-over-year curves.",
    icon="🎄",
)
require_data(["seasonality_daily"], hint="explore-spotify ingest charts")

countries = query_df(sz.COUNTRIES_SQL)
country_names = dict(zip(countries["country"], countries["country_name"], strict=True))

# ------------------------------------------------------------------------------------------ sidebar
with st.sidebar:
    st.header("Seasonality")
    country = st.selectbox(
        "Country", countries["country"].tolist(), format_func=country_names.get, key="sz_country"
    )
    with st.expander("Seasonal-track detection"):
        d = sz.DEFAULT_THRESHOLDS
        min_share = st.slider(
            "Peak month share of the year's streams", 0.2, 0.9, d.min_share, 0.05, key="sz_share"
        )
        min_ratio = st.slider(
            "Peak ≥ × median of other months (and of 2 months before)",
            2.0,
            20.0,
            d.min_ratio,
            0.5,
            key="sz_ratio",
        )
        min_peak = st.select_slider(
            "Min. peak-month streams (all countries)",
            options=[10_000, 100_000, 250_000, 500_000, 1_000_000, 5_000_000, 10_000_000],
            value=d.min_peak,
            format_func=fmt_int,
            key="sz_min_peak",
        )
        min_years = st.slider("Min. years with that peak", 2, 5, d.min_years, key="sz_years")
    thresholds = sz.Thresholds(min_share, min_ratio, int(min_peak), int(min_years))

daily = query_df(sz.DAILY_SQL, [country])
daily["chart_date"] = pd.to_datetime(daily["chart_date"])
cname = country_names.get(country, country)
all_years = sorted(daily["year"].unique().tolist())
colors = sz.year_colors(all_years)

if daily.empty:
    st.info(f"No Top 200 days for {cname}.")
    st.stop()

c1, c2, c3, c4 = st.columns(4)
c1.metric("Chart days", f"{len(daily):,}")
span_days = (daily["chart_date"].max() - daily["chart_date"].min()).days + 1
c2.metric("Missing days in span", f"{span_days - len(daily):,}")
c3.metric("Avg Top 200 streams / day", fmt_int(daily["total_streams"].mean()))
best = daily.loc[daily["total_streams"].idxmax()]
c4.metric("Busiest day", f"{best['chart_date']:%d %b %Y}", fmt_int(best["total_streams"]), delta_color="off")
st.caption(sz.PROXY_NOTE)

tab_cal, tab_hol, tab_dow, tab_yoy, tab_other = st.tabs(
    ["Calendar", "Holiday resurgence", "Day of week", "Year over year", "Other seasonal hits"]
)

# ----------------------------------------------------------------------------------------- calendar
with tab_cal:
    plot(sz.calendar_figure(daily, all_years, title=f"Top 200 streams per day · {cname}"))
    st.caption("One row per year, weeks left to right, Monday on top. Grey = no chart data that day.")
    with st.expander("Data"):
        st.dataframe(daily, hide_index=True, width="stretch")

# ---------------------------------------------------------------------------------- holiday resurgence
seasonal = query_df(*sz.seasonal_sql(thresholds))
holiday = seasonal[seasonal["is_holiday"]].reset_index(drop=True)

with tab_hol:
    st.markdown(
        f"**{len(holiday)} holiday tracks** peak in December in ≥ {thresholds.min_years} years "
        f"(≥ {thresholds.min_share:.0%} of the year's streams, ≥ {thresholds.min_ratio:g}× the median "
        "month and the month two months earlier; streams pooled over all country charts)."
    )
    if holiday.empty:
        st.info("No holiday tracks with these thresholds - loosen them in the sidebar.")
    else:
        labels = {r["track_id"]: sz.track_label(r) for _, r in holiday.iterrows()}
        a, b = st.columns([3, 1])
        track_id = a.selectbox(
            "Holiday track", holiday["track_id"].tolist(), format_func=labels.get, key="sz_hol_track"
        )
        metric = b.radio(
            "Show", ["streams", "position"], horizontal=True, format_func=str.title, key="sz_hol_metric"
        )
        td = query_df(sz.TRACK_DAILY_SQL, [track_id, country])
        if td.empty:
            st.info(f"{labels[track_id]} never charted in {cname}.")
        else:
            curves = sz.season_curves(td, sz.HOLIDAY_MONTH, metric)
            plot(
                sz.season_curves_figure(
                    curves,
                    sz.HOLIDAY_MONTH,
                    metric,
                    title=f"{labels[track_id]} · {cname}, each season overlaid (Nov–Jan)",
                    colors=colors,
                )
            )
            st.caption("Each line is one season, aligned on the calendar; gaps = off the Top 200.")
            with st.expander("Data"):
                st.dataframe(curves.dropna(), hide_index=True, width="stretch")

        hd = query_df(*sz.holiday_december_sql(country, 15, thresholds))
        if not hd.empty:
            plot(
                sz.holiday_heatmap_figure(
                    hd, title=f"December streams per chart day, top holiday tracks · {cname}"
                )
            )
            st.caption(
                "Per chart day, so partial Decembers (e.g. 2021, which ends early for most charts) compare."
            )
            with st.expander("Data"):
                st.dataframe(hd, hide_index=True, width="stretch")

    ci = query_df(*sz.christmas_sql(thresholds))
    ci = ci[ci["dec_days"] >= 7]
    if not ci.empty:
        years = sorted(ci["year"].unique().tolist())
        counts = ci[ci["iso3"].notna()].groupby("year").size()
        default_year = max((y for y in years if counts.get(y, 0) >= 0.5 * counts.max()), default=years[-1])
        year = st.select_slider("December of", options=years, value=default_year, key="sz_ci_year")
        cy = ci[ci["year"] == year]
        plot(
            sz.christmas_map_figure(
                cy, title=f"Christmas index: share of December {year} Top 200 streams from holiday tracks"
            )
        )
        g = cy[cy["country"] == "global"]
        if not g.empty:
            st.caption(
                f"Global chart: {g['christmas_index'].iloc[0]:.1%}. Countries with < 7 December days hidden."
            )
        with st.expander("Data"):
            st.dataframe(cy.sort_values("christmas_index", ascending=False), hide_index=True, width="stretch")
        with st.expander("Holiday tracks"):
            st.dataframe(holiday, hide_index=True, width="stretch")

# ----------------------------------------------------------------------------------------- day of week
with tab_dow:
    data_years = list(
        range(
            pd.to_datetime(countries["first_day"]).min().year,
            pd.to_datetime(countries["last_day"]).max().year + 1,
        )
    )
    if len(data_years) > 1:
        y0, y1 = st.select_slider(
            "Years", options=data_years, value=(data_years[0], data_years[-1]), key="sz_dow_years"
        )
    else:
        y0 = y1 = data_years[0]
    dow = query_df(sz.DOW_SQL, [y0, y1])
    matrix = sz.dow_matrix(dow)
    if matrix.empty:
        st.info("No complete weeks in this range.")
    else:
        plot(
            sz.dow_figure(
                matrix,
                title=f"Weekday streams vs the weekly mean, {y0}–{y1} (sorted by Sunday, lowest first)",
            )
        )
        st.caption(
            "Average of (day ÷ mean of its ISO week − 1) over complete weeks. Fridays peak with new "
            "releases almost everywhere; Sundays dip. Red = above the week's mean, blue = below."
        )
        with st.expander("Data"):
            st.dataframe(dow, hide_index=True, width="stretch")

# -------------------------------------------------------------------------------------- year over year
with tab_yoy:
    sel_years = st.multiselect(
        "Years (max 5)", all_years, default=all_years[-5:], max_selections=5, key="sz_yoy_years"
    )
    frame = sz.yoy_frame(daily, sel_years)
    if frame.empty:
        st.info("Pick at least one year.")
    else:
        plot(
            sz.yoy_figure(
                frame, title=f"Top 200 streams per day, 7-day rolling mean · {cname}", colors=colors
            )
        )
        with st.expander("Data"):
            st.dataframe(frame, hide_index=True, width="stretch")
    profile = sz.monthly_profile(daily)
    if not profile.empty:
        plot(
            sz.monthly_profile_figure(
                profile, title=f"Seasonal profile: average month vs the 12-month trend · {cname}"
            )
        )
        st.caption(
            "Light decomposition: each day ÷ centred 365-day rolling mean, averaged per calendar month."
        )
        with st.expander("Data"):
            st.dataframe(profile, hide_index=True, width="stretch")

# ---------------------------------------------------------------------------------- other seasonal hits
with tab_other:
    other = seasonal[~seasonal["is_holiday"]].reset_index(drop=True)
    plot(sz.peak_month_figure(seasonal, title="Seasonal tracks by recurring peak month"))
    st.caption(
        "Tracks whose streams peak in the same calendar month in several years after being off the "
        "charts: Halloween (October), summer songs, football anthems, ... December = holiday tracks."
    )
    if other.empty:
        st.info("No non-December seasonal tracks with these thresholds.")
    else:
        other_labels = {
            r["track_id"]: f"{sz.track_label(r)} ({sz.MONTHS[int(r['peak_month']) - 1]})"
            for _, r in other.iterrows()
        }
        track_id = st.selectbox(
            "Seasonal track", other["track_id"].tolist(), format_func=other_labels.get, key="sz_other_track"
        )
        peak_month = int(other.loc[other["track_id"] == track_id, "peak_month"].iloc[0])
        td = query_df(sz.TRACK_DAILY_SQL, [track_id, country])
        if td.empty:
            st.info(f"Never charted in {cname} - pick another country in the sidebar.")
        else:
            curves = sz.season_curves(td, peak_month, "streams")
            plot(
                sz.season_curves_figure(
                    curves,
                    peak_month,
                    "streams",
                    title=f"{other_labels[track_id]} · {cname}, each year overlaid",
                    colors=colors,
                )
            )
        with st.expander("Data"):
            st.dataframe(other, hide_index=True, width="stretch")
