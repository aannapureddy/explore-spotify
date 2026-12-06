"""Page 21: Sound of a Country - what each country's Top 200 sounds like, by geography and over time."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from explore_spotify.analytics import countrysound as cs
from explore_spotify.app.common import page_setup, plot, query_df, require_data

page_setup(
    "Sound of a Country",
    "Stream-weighted audio features of every country's Spotify Top 200 (2017–2021): moods by geography "
    "and over time.",
    icon="🌍",
)
require_data(
    ["countrysound_monthly"],
    hint="explore-spotify ingest charts\nexplore-spotify ingest tracks\nexplore-spotify build",
)

MIN_COV = cs.MIN_COVERAGE
ALL = cs.ALL_YEARS


def profiles_for(year) -> pd.DataFrame:
    lo, hi = cs.period_bounds(year)
    return cs.add_vs_global(cs.flag_coverage(query_df(cs.PERIOD_SQL, [lo, hi])))


def monthly_for(country: str) -> pd.DataFrame:
    return cs.flag_coverage(query_df(cs.COUNTRY_MONTHLY_SQL, [country]))


def fmt_value(feature: str, v) -> str:
    spec = cs.FEATURES[feature]
    return "–" if pd.isna(v) else f"{v:{spec.fmt}}{spec.unit}"


years = [int(y) for y in query_df(cs.YEARS_SQL)["year"]]
countries = query_df(cs.COUNTRIES_SQL)
names = dict(zip(countries["country"], countries["country_name"], strict=True))
options = list(countries["country"])

# ----------------------------------------------------------------------------------------- controls
with st.sidebar:
    st.header("Sound of a Country")
    feature = st.selectbox("Feature", list(cs.FEATURES), format_func=cs.flabel, key="cs_feature")
    year = st.selectbox("Year", [ALL, *reversed(years)], key="cs_year")
    default_country = "us" if "us" in options else options[0]
    country = st.selectbox(
        "Country",
        options,
        index=options.index(default_country),
        format_func=lambda c: names.get(c, c),
        key="cs_country",
    )
    show_low = st.toggle(
        f"Show countries with coverage < {MIN_COV:.0%}",
        value=False,
        key="cs_show_low",
        help="Coverage = share of Top 200 streams whose track has audio features. Below the threshold "
        "the average describes a small, possibly unrepresentative slice of the chart.",
    )
    window = st.slider("Rolling mean (months)", 1, 12, 6, key="cs_window")

spec = cs.FEATURES[feature]
cname = names.get(country, country)
period = "2017–2021" if year == ALL else str(year)
prof = profiles_for(year)
row = prof.loc[prof["country"] == country]
glob = prof.loc[prof["country"] == cs.GLOBAL]

# ---------------------------------------------------------------------------------------------- KPIs
k1, k2, k3, k4 = st.columns(4)
if not row.empty:
    r = row.iloc[0]
    k1.metric(f"{cs.flabel(feature)} · {cname}", fmt_value(feature, r[feature]))
    if not glob.empty and country != cs.GLOBAL:
        k2.metric(
            "vs Global chart",
            f"{r[f'{feature}_vs_global']:+{spec.fmt}}{spec.unit}" if pd.notna(r[feature]) else "–",
            f"global {fmt_value(feature, glob.iloc[0][feature])}",
            delta_color="off",
        )
    k3.metric(f"Coverage · {cname}", f"{r['coverage']:.0%}", f"{period}", delta_color="off")
    if r["low_coverage"]:
        st.warning(
            f"Only {r['coverage']:.0%} of {cname}'s Top 200 streams in {period} have audio features "
            f"(< {MIN_COV:.0%}): treat its averages with caution.",
            icon="⚠️",
        )
else:
    st.info(f"{cname} has no Top 200 chart in {period}.")
mapped = prof.loc[prof["iso3"].notna()]
k4.metric(
    "Countries with enough coverage",
    f"{int((~mapped['low_coverage']).sum())} / {len(mapped)}",
    f"overall {mapped['feat_streams'].sum() / max(mapped['total_streams'].sum(), 1):.0%} of streams",
    delta_color="off",
)

tab_map, tab_trend, tab_key, tab_fp, tab_cov = st.tabs(
    ["Map", "Trends", "Key & mode", "Fingerprint", "Coverage"]
)

# ----------------------------------------------------------------------------------------------- map
with tab_map:
    vs = st.radio(
        "Colour by",
        ["Value", "vs global"],
        horizontal=True,
        key="cs_map_mode",
        help="'vs global' = country minus the Global Top 200 for the same period (diverging, centred at 0).",
    )
    vs_global = vs == "vs global"
    fig = cs.map_figure(
        prof,
        feature,
        vs_global=vs_global,
        show_low=show_low,
        title=f"{cs.flabel(feature)}{' vs global' if vs_global else ''} of the Top 200 · {period}",
    )
    plot(fig)
    st.caption(
        "Stream-weighted mean over the tracks that have audio features. "
        + (
            f"✕ marks countries whose coverage is below {MIN_COV:.0%}."
            if show_low
            else f"Grey = no chart or coverage below {MIN_COV:.0%} (toggle in the sidebar to show them)."
        )
    )
    with st.expander("Data"):
        cols = ["country_name", "region", feature, f"{feature}_vs_global", "coverage", "low_coverage"]
        st.dataframe(
            prof[cols + ["total_streams"]].sort_values(feature, ascending=False),
            hide_index=True,
            width="stretch",
        )

# -------------------------------------------------------------------------------------------- trends
with tab_trend:
    st.markdown("#### Are hits getting sadder? Faster?")
    gm = monthly_for(cs.GLOBAL)
    if gm.empty:
        st.info("No Global Top 200 chart loaded.")
    else:
        summary = cs.trend_summary(gm)
        cols = st.columns(min(4, max(1, len(summary))))
        for i, s in enumerate(summary.head(4).itertuples()):
            f = cs.FEATURES[s.feature]
            cols[i].metric(
                f"{s.label} {s.first_year}→{s.last_year}",
                fmt_value(s.feature, s.last),
                f"{s.change:+{f.fmt}}{f.unit} vs {s.first_year}",
                delta_color="off",
            )
        fig = cs.trends_figure(
            gm,
            cs.TREND_FEATURES,
            window,
            title=f"Global Top 200 · monthly means and {window}-month rolling mean",
        )
        plot(fig)
        st.caption(
            f"One feature per panel (no shared axis). Months with coverage below {MIN_COV:.0%} are left out "
            "of the lines; the last panel shows coverage itself."
        )
        with st.expander("Data"):
            st.dataframe(summary, hide_index=True, width="stretch")
            st.dataframe(
                gm.drop(columns=["iso3", "lat", "lon"], errors="ignore"), hide_index=True, width="stretch"
            )

    reg = cs.flag_coverage(query_df(cs.REGION_MONTHLY_SQL))
    if not reg.empty:
        fig = cs.region_figure(
            reg, feature, window, title=f"{cs.flabel(feature)} by region · {window}-month rolling mean"
        )
        plot(fig)
        st.caption(
            "Countries pooled per region, weighted by streams (big markets dominate). Dashed = Global chart. "
            f"Gaps = months with coverage below {MIN_COV:.0%}."
        )
        with st.expander("Data"):
            st.dataframe(
                reg[["region", "month", feature, "coverage", "total_streams"]],
                hide_index=True,
                width="stretch",
            )

    if country != cs.GLOBAL:
        cm = monthly_for(country)
        if not cm.empty:
            fig = cs.trends_figure(cm, [feature], window, title=f"{cname} · {cs.flabel(feature)} by month")
            plot(fig)
            if cm["low_coverage"].any():
                st.caption(
                    f"⚠️ {int(cm['low_coverage'].sum())} of {len(cm)} months in {cname} have coverage below "
                    f"{MIN_COV:.0%} and are hidden from the lines."
                )
            with st.expander("Data"):
                st.dataframe(
                    cm[["month", feature, "coverage", "low_coverage", "total_streams"]],
                    hide_index=True,
                    width="stretch",
                )

# ------------------------------------------------------------------------------------------ key/mode
with tab_key:
    lo, hi = cs.period_bounds(year)
    keys = cs.keymode_table(query_df(cs.KEYMODE_SQL, [country, lo.year, hi.year]), country, cname)
    if keys["streams"].sum() == 0:
        st.info(f"No streams with key information for {cname} in {period}.")
    else:
        fig = cs.keymode_figure(
            keys, title=f"Stream share by key on the circle of fifths · {cname} vs global · {period}"
        )
        plot(fig)
        major = keys.loc[keys["mode"] == 1].groupby("side")["share"].sum()
        st.caption(
            "Each spoke is a major key with its relative minor (C / Am share a key signature); bars stack "
            "major and minor. Major share: " + ", ".join(f"{s} {v:.0%}" for s, v in major.items()) + "."
        )
        if not row.empty and row.iloc[0]["low_coverage"]:
            st.warning(
                f"{cname}: coverage {row.iloc[0]['coverage']:.0%} in {period} (< {MIN_COV:.0%}).", icon="⚠️"
            )
        with st.expander("Data"):
            st.dataframe(
                keys[["side", "key_name", "mode_name", "streams", "share"]], hide_index=True, width="stretch"
            )

# --------------------------------------------------------------------------------------- fingerprint
with tab_fp:
    radar = cs.radar_frame(prof, country, list(cs.FEATURES))
    if radar.empty:
        st.info(f"{cname} has no data in {period}.")
    else:
        fig = cs.radar_figure(radar, title=f"Fingerprint · {cname} vs Global chart · {period}")
        plot(fig)
        st.caption(
            "Each axis is scaled to the range across countries with enough coverage in this period "
            "(centre = lowest country, rim = highest). Hover for the raw values."
        )
        with st.expander("Data"):
            st.dataframe(radar, hide_index=True, width="stretch")

    st.markdown(f"#### Countries ranked · {period}")
    rank = cs.ranking_table(prof, include_low=show_low)
    sort_by = st.selectbox("Rank by", list(cs.FEATURES), format_func=cs.flabel, key="cs_rank_by")
    rank = rank.sort_values(f"{sort_by}_rank")
    column_config = {
        "country_name": "Country",
        "region": "Region",
        "coverage": st.column_config.ProgressColumn("Coverage", format="percent", min_value=0, max_value=1),
        "total_streams": st.column_config.NumberColumn("Streams", format="compact"),
        "low_coverage": st.column_config.CheckboxColumn(f"< {MIN_COV:.0%}"),
    }
    for f, s in cs.FEATURES.items():
        column_config[f] = st.column_config.NumberColumn(
            s.label, format="percent" if f == "major_share" else ("%.1f" if f == "tempo" else "%.3f")
        )
        column_config[f"{f}_rank"] = st.column_config.NumberColumn("#", format="%d")
    st.dataframe(rank, hide_index=True, width="stretch", column_config=column_config)
    st.caption(
        "Rank 1 = highest. "
        + (f"Countries with coverage below {MIN_COV:.0%} are included and flagged." if show_low else
           f"Countries with coverage below {MIN_COV:.0%} are left out (toggle in the sidebar).")
    )  # fmt: skip

# ------------------------------------------------------------------------------------------ coverage
with tab_cov:
    fig = cs.coverage_figure(
        prof.loc[prof["country"] != cs.GLOBAL] if country != cs.GLOBAL else prof,
        highlight=country,
        title=f"Audio-feature coverage of Top 200 streams by country · {period}",
    )
    plot(fig)
    st.caption(
        "Coverage = share of Top 200 streams whose track resolves to an audio-features row (exact id or "
        f"name match, see track_features_resolved). Grey bars are below {MIN_COV:.0%}: hidden from the map "
        "and ranking by default. Local-language markets tend to have lower coverage because the features "
        "dataset is mostly international releases."
    )
    with st.expander("Data"):
        st.dataframe(
            prof[["country_name", "coverage", "feat_streams", "total_streams", "months", "low_coverage"]]
            .sort_values("coverage"),
            hide_index=True,
            width="stretch",
        )  # fmt: skip
