"""My Habits: behavioural analytics on your Spotify streaming history (private).

Skips, how plays start and end, shuffle vs. intentional listening, streaks, discovery, artist loyalty
(cohort retention) and listening diversity. Analytics live in ``explore_spotify.analytics.myhabits``;
data in the private ``mylistening_plays`` + ``myhabits_plays`` marts.
"""

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from explore_spotify.analytics import myhabits as mh
from explore_spotify.app.common import page_setup, plot, query_df, require_data
from explore_spotify.viz import theme

page_setup(
    "My Habits",
    "Skips, shuffle, streaks, discovery and loyalty in your Extended Streaming History. "
    "Private - never exported.",
    icon="🔁",
)
require_data(["plays"], hint="explore-spotify ingest history PATH/TO/my_spotify_data.zip")

PCT = st.column_config.NumberColumn(format="percent")
MIN1 = st.column_config.NumberColumn(format="%.1f")


def rgba(hex_color: str, alpha: float) -> str:
    h = hex_color.lstrip("#")
    return f"rgba({int(h[0:2], 16)}, {int(h[2:4], 16)}, {int(h[4:6], 16)}, {alpha})"


def data_table(df: pd.DataFrame, **column_config) -> None:
    with st.expander("Data"):
        st.dataframe(df, hide_index=True, column_config=column_config or None)


# --- controls (one row, same as My Listening) --------------------------------------------------------

top_country = query_df(*mh.top_country_query())
detected_tz = mh.guess_timezone(top_country["conn_country"].iloc[0] if len(top_country) else None)
all_zones = query_df("SELECT name FROM pg_timezone_names() WHERE name LIKE '%/%' ORDER BY name")["name"]
zones = ["UTC", *[z for z in all_zones if z != "UTC"]]
if detected_tz not in zones:
    zones.insert(0, detected_tz)

c1, c2, c3 = st.columns([1, 2, 1])
with c1:
    include_podcasts = st.toggle("Include podcasts", value=False, help="Music only by default.")
with c2:
    tz = st.selectbox(
        "Time zone",
        zones,
        index=zones.index(detected_tz),
        help="Applied before bucketing by day / hour. Default guessed from the country you streamed "
        "from most.",
    )
years = [int(y) for y in query_df(*mh.years_query(tz, include_podcasts))["year"]]
if not years:
    st.info("No plays match this filter - try including podcasts.", icon="ℹ️")
    st.stop()
with c3:
    year_choice = st.selectbox("Year", ["All", *reversed(years)])
year = None if year_choice == "All" else int(year_choice)
period = "all time" if year is None else str(year)
args = (tz, include_podcasts, year)
who = "artists & shows" if include_podcasts else "artists"
one = "artist or show" if include_podcasts else "artist"

# --- skips --------------------------------------------------------------------------------------------

st.subheader("Skips")
s = query_df(*mh.skip_summary_query(*args)).iloc[0]
k = st.columns(4)
k[0].metric("Skip rate", f"{s['skip_rate']:.0%}" if s["plays"] else "–")
k[1].metric("Skips", theme.fmt_int(s["skips"]), help=f"Out of {theme.fmt_int(s['plays'])} plays.")
k[2].metric("Ended with ⏭", theme.fmt_int(s["forward_button"]), help="reason_end = fwdbtn")
k[3].metric("Under 30 s", theme.fmt_int(s["under_30s"]), help="Not a stream by Spotify's convention.")
st.caption(f"{mh.SKIP_DEFINITION} The three parts overlap. {period.capitalize()}, {tz}.")

hours = query_df(*mh.skips_by_hour_query(*args))
fig = go.Figure(
    go.Bar(
        x=hours["hour"],
        y=hours["skip_rate"],
        customdata=hours[["plays", "skips"]].to_numpy(),
        marker_color=theme.CATEGORICAL[0],
        hovertemplate="%{x:02d}:00 · skip rate %{y:.1%}<br>%{customdata[1]:,} of %{customdata[0]:,} plays"
        "<extra></extra>",
    )
)
fig.update_layout(title=f"Skip rate by hour of day (start time in {tz}, {period})", height=320, bargap=0.2)
fig.update_xaxes(title="Hour", dtick=3, showgrid=False)
fig.update_yaxes(title="Skip rate", tickformat=".0%", rangemode="tozero")
plot(fig)
data_table(hours, skip_rate=PCT)

left, right = st.columns(2)
with left:
    plat = query_df(*mh.skips_by_platform_query(*args)).drop(columns=["ord"])
    fig = go.Figure(
        go.Bar(
            x=plat["skip_rate"],
            y=plat["platform_family"],
            orientation="h",
            customdata=plat[["plays", "skips"]].to_numpy(),
            marker_color=theme.CATEGORICAL[0],
            hovertemplate="%{y}: %{x:.1%}<br>%{customdata[1]:,} of %{customdata[0]:,} plays<extra></extra>",
        )
    )
    fig.update_layout(title="Skip rate by platform", height=320, bargap=0.3)
    fig.update_xaxes(tickformat=".0%", rangemode="tozero")
    fig.update_yaxes(autorange="reversed", showgrid=False)
    plot(fig)
    st.caption(
        "Raw platform strings grouped into families: desktop = Windows / macOS / Linux apps; "
        "cast & speakers = Chromecast, Sonos, Echo, …; unknown = no platform (account-data rows)."
    )
    data_table(plat, skip_rate=PCT, minutes=MIN1)
with right:
    shuf = query_df(*mh.skips_by_shuffle_query(*args))
    colors = theme.color_map(mh.SHUFFLE_MODES)
    colors["Unknown"] = theme.OTHER_COLOR
    fig = go.Figure(
        go.Bar(
            x=shuf["mode"],
            y=shuf["skip_rate"],
            customdata=shuf[["plays", "skips", "share_of_plays"]].to_numpy(),
            marker_color=[colors[m] for m in shuf["mode"]],
            hovertemplate="%{x}: skip rate %{y:.1%}<br>%{customdata[1]:,} of %{customdata[0]:,} plays "
            "(%{customdata[2]:.0%} of all plays)<extra></extra>",
        )
    )
    fig.update_layout(title="Skip rate: shuffle vs. intentional", height=320, bargap=0.4)
    fig.update_yaxes(tickformat=".0%", rangemode="tozero")
    fig.update_xaxes(showgrid=False)
    plot(fig)
    st.caption("*Unknown*: plays without a shuffle flag (e.g. the basic account-data export).")
    data_table(shuf, skip_rate=PCT, share_of_plays=PCT, picked_share=PCT, minutes=MIN1)

st.markdown(f"**Most and least skipped {who}** ({period})")
a1, a2 = st.columns([2, 1])
with a1:
    min_plays = st.slider(
        "Minimum plays per artist",
        min_value=5,
        max_value=200,
        value=mh.MIN_ARTIST_PLAYS,
        step=5,
        help="Artists with fewer plays are left out so one-off skips don't dominate.",
    )
with a2:
    which = st.radio("Show", ["Most skipped", "Least skipped"], horizontal=True)
artists = query_df(*mh.skips_by_artist_query(*args, min_plays=min_plays))
if artists.empty:
    st.info(f"No {who} with at least {min_plays} plays in {period}.", icon="ℹ️")
else:
    TOP = 15
    shown = artists.head(TOP) if which == "Most skipped" else artists.tail(TOP).iloc[::-1]
    fig = go.Figure(
        go.Bar(
            x=shown["skip_rate"],
            y=shown["artist"],
            orientation="h",
            customdata=shown[["plays", "skips"]].to_numpy(),
            marker_color=theme.CATEGORICAL[0],
            hovertemplate="%{y}: %{x:.1%}<br>%{customdata[1]:,} of %{customdata[0]:,} plays<extra></extra>",
        )
    )
    fig.update_layout(
        title=f"{which} {who} (≥ {min_plays} plays, {period})", height=120 + 26 * len(shown), bargap=0.25
    )
    fig.update_xaxes(tickformat=".0%", rangemode="tozero", title="Skip rate")
    fig.update_yaxes(autorange="reversed", showgrid=False)
    plot(fig)
    data_table(artists, skip_rate=PCT, minutes=MIN1)

# --- reason_start -> reason_end -----------------------------------------------------------------------

st.subheader("How plays start and end")
flows = query_df(*mh.reason_flows_query(*args))
links = mh.sankey_links(flows)
if links.empty:
    st.info("No start / end reasons recorded (the basic account-data export has none).", icon="ℹ️")
else:
    starts = links.groupby("source")["plays"].sum().sort_values(ascending=False).index.tolist()
    ends = links.groupby("target")["plays"].sum().sort_values(ascending=False).index.tolist()
    named = [x for x in starts if x not in ("other", "unknown")]
    start_colors = theme.color_map(named) | {"other": theme.OTHER_COLOR, "unknown": theme.OTHER_COLOR}
    node_labels = [f"{x}" for x in starts] + [f"{x}" for x in ends]
    node_colors = [start_colors[x] for x in starts] + [theme.INK_SECONDARY] * len(ends)
    src = [starts.index(x) for x in links["source"]]
    tgt = [len(starts) + ends.index(x) for x in links["target"]]
    fig = go.Figure(
        go.Sankey(
            arrangement="snap",
            node=dict(
                label=node_labels,
                color=node_colors,
                pad=14,
                thickness=14,
                line=dict(width=0),
                hovertemplate="%{label}: %{value:,} plays<extra></extra>",
            ),
            link=dict(
                source=src,
                target=tgt,
                value=links["plays"].tolist(),
                customdata=links["share"].to_numpy(),
                color=[rgba(start_colors[x], 0.35) for x in links["source"]],
                hovertemplate="%{source.label} → %{target.label}<br>%{value:,} plays "
                "(%{customdata:.1%})<extra></extra>",
            ),
        )
    )
    fig.update_layout(title=f"reason_start → reason_end, top {len(links)} flows ({period})", height=460)
    plot(fig)
    st.caption(
        "Left: why a play started (e.g. *trackdone* = the previous track finished, *clickrow* = you picked "
        "it, *fwdbtn* = you skipped to it). Right: why it ended. Rare reasons are folded into *other*."
    )
    data_table(flows, skip_rate=PCT)

# --- shuffle vs intentional over time -----------------------------------------------------------------

st.subheader("Shuffle vs. intentional listening")
sm = query_df(*mh.shuffle_monthly_query(*args))
series = {"On shuffle": "shuffle_share", "Picked by you (clickrow / playbtn)": "picked_share"}
scol = theme.color_map(list(series))
fig = go.Figure()
for name, col in series.items():
    fig.add_trace(
        go.Scatter(
            x=sm["month"],
            y=sm[col],
            name=name,
            mode="lines+markers" if len(sm) < 3 else "lines",
            line=dict(color=scol[name], width=2),
            customdata=sm[["plays"]].to_numpy(),
            hovertemplate=f"{name}<br>%{{x|%b %Y}}: %{{y:.0%}} of %{{customdata[0]:,}} plays<extra></extra>",
        )
    )
fig.update_layout(title=f"Share of plays per month ({period})", height=360, hovermode="x unified")
fig.update_yaxes(tickformat=".0%", range=[0, 1])
plot(fig)
st.caption("Shuffle share counts only plays that carry a shuffle flag.")
data_table(sm, shuffle_share=PCT, picked_share=PCT, skip_rate_shuffle=PCT, skip_rate_no_shuffle=PCT)

# --- streaks ------------------------------------------------------------------------------------------

st.subheader("Streaks")
streaks = query_df(*mh.streaks_query(*args))
ss = mh.streak_summary(streaks)
k = st.columns(3)
k[0].metric(
    "Longest streak",
    f"{ss['longest']} days",
    help=f"{ss['longest_start']} → {ss['longest_end']}" if ss["longest"] else None,
)
k[1].metric(
    "Current streak" if year is None else f"Last streak touching {year}",
    f"{ss['latest']} days",
    help=f"{ss['latest_start']} → {ss['latest_end']} (as of your last play)" if ss["latest"] else None,
)
k[2].metric("Listening days", theme.fmt_int(ss["listening_days"]), help="In the streaks shown.")
st.caption(
    "A listening day has at least one stream (≥ 30 s) in your time zone. Streaks are computed over your "
    "whole history; a year shows every streak that overlaps it, at full length. The *current* streak is the "
    "one ending on your last listening day."
)
data_table(streaks.head(50))

ast = query_df(*mh.artist_streaks_query(*args))
if not ast.empty:
    fig = go.Figure(
        go.Bar(
            x=ast["days"],
            y=ast["artist"],
            orientation="h",
            customdata=ast[["start_day", "end_day"]].astype(str).to_numpy(),
            marker_color=theme.CATEGORICAL[0],
            hovertemplate="%{y}: %{x} days in a row<br>%{customdata[0]} → %{customdata[1]}<extra></extra>",
        )
    )
    fig.update_layout(
        title=f"Longest daily streak per {one}, top {len(ast)} ({period})",
        height=120 + 28 * len(ast),
        bargap=0.25,
    )
    fig.update_xaxes(title="Consecutive days with a stream", rangemode="tozero")
    fig.update_yaxes(autorange="reversed", showgrid=False)
    plot(fig)
    data_table(ast)

# --- discovery ----------------------------------------------------------------------------------------

st.subheader("Discovery")
disc = query_df(*mh.discovery_monthly_query(*args))
if not disc.empty:
    first = disc["is_first_month"].astype(bool)
    fig = go.Figure(
        go.Bar(
            x=disc["month"],
            y=disc["new_artists"],
            customdata=disc[["new_tracks"]].to_numpy(),
            marker_color=[theme.OTHER_COLOR if f else theme.CATEGORICAL[0] for f in first],
            hovertemplate="%{x|%b %Y}: %{y:,} new " + who + " · %{customdata[0]:,} new tracks<extra></extra>",
        )
    )
    fig.update_layout(title=f"New {who} per month (first ever stream, {period})", height=340, bargap=0.15)
    fig.update_yaxes(title=f"New {who}")
    plot(fig)
    note = (
        " The first month of your history (grey) counts everything you already knew." if first.any() else ""
    )
    st.caption(f"A first listen is the first stream (≥ 30 s) ever, across all years.{note}")
    with st.expander("Data"):
        st.dataframe(disc, hide_index=True)
        st.markdown(f"**{who.capitalize()} by first listen** (newest first)")
        st.dataframe(query_df(*mh.first_listens_query(*args)), hide_index=True)

redis = query_df(*mh.rediscovered_query(*args))
st.markdown(
    f"**Rediscovered songs** - streamed again after more than {mh.REDISCOVERY_GAP_DAYS} days ({period})"
)
if redis.empty:
    st.info(
        f"No song came back after a gap of more than {mh.REDISCOVERY_GAP_DAYS} days in {period}.", icon="ℹ️"
    )
else:
    fig = go.Figure(
        go.Scattergl(
            x=redis["rediscovered_on"],
            y=redis["gap_days"] / 365.25,
            mode="markers",
            marker=dict(color=theme.CATEGORICAL[0], size=6, opacity=0.6),
            customdata=redis[["track", "artist", "last_before", "streams_next_days"]].astype(str).to_numpy(),
            hovertemplate="<b>%{customdata[0]}</b> · %{customdata[1]}<br>back on %{x|%Y-%m-%d} after "
            "%{y:.1f} years (last %{customdata[2]})<br>%{customdata[3]} streams in the next "
            f"{mh.REDISCOVERY_FOLLOWUP_DAYS} days<extra></extra>",
        )
    )
    fig.update_layout(title=f"{len(redis):,} rediscoveries: when, and after how long ({period})", height=360)
    fig.update_yaxes(title="Gap (years)", rangemode="tozero")
    plot(fig)
    k = st.columns(2)
    k[0].metric("Rediscoveries", theme.fmt_int(len(redis)))
    k[1].metric(
        "Stuck around",
        f"{(redis['streams_next_days'] > 1).mean():.0%}",
        help=f"Share played again within {mh.REDISCOVERY_FOLLOWUP_DAYS} days of the rediscovery.",
    )
    data_table(redis, gap_days=MIN1)

# --- loyalty: cohort retention ------------------------------------------------------------------------

st.subheader("Loyalty: do new artists stick?")
coh = query_df(*mh.cohort_retention_query(*args))
if coh.empty:
    st.info(f"No {who} were first streamed in {period}.", icon="ℹ️")
else:
    curve = mh.retention_curve(coh)
    k = st.columns(3)
    for col, n in zip(k, (1, 6, 12), strict=True):
        row = curve[curve["months_since"] == n]
        col.metric(
            f"Still played after {n} month{'s' if n > 1 else ''}",
            f"{row['retention'].iloc[0]:.0%}" if len(row) else "–",
            help="Cohort-size-weighted average over cohorts observed that long.",
        )
    z = coh.pivot(index="cohort", columns="months_since", values="retention")
    active = coh.pivot(index="cohort", columns="months_since", values="active")
    sizes = coh.drop_duplicates("cohort").set_index("cohort")["cohort_size"].reindex(z.index)
    labels = [pd.Timestamp(c).strftime("%Y-%m") for c in z.index]
    custom = [[[active.iat[r, c], sizes.iat[r]] for c in range(z.shape[1])] for r in range(z.shape[0])]
    fig = go.Figure(
        go.Heatmap(
            z=z.to_numpy(),
            x=list(z.columns),
            y=labels,
            customdata=custom,
            colorscale=theme.SEQUENTIAL_SCALE,
            zmin=0,
            zmax=max(0.05, float(coh.loc[coh["months_since"] > 0, "retention"].max() or 0)),
            xgap=1,
            ygap=1,
            colorbar=dict(title="retained", tickformat=".0%", thickness=10),
            hovertemplate="Cohort %{y}, +%{x} months: %{z:.0%}<br>%{customdata[0]} of %{customdata[1]} "
            "artists streamed<extra></extra>",
        )
    )
    fig.update_layout(
        title=f"Artist cohort retention (cohort = month of first stream, {period})",
        height=min(900, 160 + 14 * len(labels)),
    )
    fig.update_xaxes(title="Months since first listen", showgrid=False, dtick=3)
    # Category axis: one equal-height row per cohort, even when months without new artists are absent.
    fig.update_yaxes(type="category", autorange="reversed", showgrid=False, title="Cohort")
    plot(fig)
    st.caption(
        "Each row is the set of artists you first streamed that month; a cell is the share of them you "
        "streamed again N months later. Month 0 is always 100% (excluded from the colour range). Blank: "
        "not observed yet."
    )
    data_table(coh, retention=PCT)

# --- diversity ----------------------------------------------------------------------------------------

st.subheader("Diversity")
div = query_df(*mh.diversity_monthly_query(*args))
if not div.empty:
    measure = st.radio(
        "Measure",
        ["Effective number of artists", "Shannon entropy"],
        horizontal=True,
        help="Effective number = exp(entropy): how many equally-played artists would give the same entropy.",
    )
    col = "effective_artists" if measure.startswith("Effective") else "entropy"
    fig = go.Figure(
        go.Scatter(
            x=div["month"],
            y=div[col],
            mode="lines+markers" if len(div) < 3 else "lines",
            line=dict(color=theme.CATEGORICAL[0], width=2),
            customdata=div[["entropy", "effective_artists", "artists", "streams"]].to_numpy(),
            hovertemplate="%{x|%b %Y}<br>H = %{customdata[0]:.2f} nats · effective %{customdata[1]:,.1f}"
            "<br>%{customdata[2]:,} distinct · %{customdata[3]:,} streams<extra></extra>",
        )
    )
    fig.update_layout(title=f"{measure} per month (streams over {who}, {period})", height=360)
    fig.update_yaxes(title="nats" if col == "entropy" else f"Effective {who}", rangemode="tozero")
    plot(fig)
    st.caption(
        "Shannon entropy H = −Σ p·ln p of the share of each month's streams by artist. Higher = more evenly "
        "spread listening; it falls when a few artists dominate."
    )
    data_table(div, entropy=st.column_config.NumberColumn(format="%.3f"), effective_artists=MIN1)
