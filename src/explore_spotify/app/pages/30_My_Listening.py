"""My Listening: overview of your Spotify streaming history (private).

KPIs, a GitHub-style calendar, an hour x weekday clock, listening sessions and top artists over time.
Analytics live in ``explore_spotify.analytics.mylistening``; data in the private ``mylistening_plays`` mart.
"""

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from explore_spotify.analytics import mylistening as ml
from explore_spotify.app.common import page_setup, plot, query_df, require_data
from explore_spotify.viz import theme

page_setup(
    "My Listening",
    "Your Extended Streaming History: when, how much and whom you listen to. Private - never exported.",
    icon="🎧",
)
require_data(["plays"], hint="explore-spotify ingest history PATH/TO/my_spotify_data.zip")

# --- controls (one row) -------------------------------------------------------------------------------

top_country = query_df(*ml.top_country_query())
detected_tz = ml.guess_timezone(top_country["conn_country"].iloc[0] if len(top_country) else None)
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
        help=(
            f"Applied before bucketing by day / hour. Default guessed from the country you streamed from "
            f"most ({top_country['conn_country'].iloc[0] if len(top_country) else 'unknown'})."
        ),
    )
years = [int(y) for y in query_df(*ml.years_query(tz, include_podcasts))["year"]]
if not years:
    st.info("No plays match this filter - try including podcasts.", icon="ℹ️")
    st.stop()
with c3:
    year_choice = st.selectbox("Year", ["All", *reversed(years)])
year = None if year_choice == "All" else int(year_choice)
period = "all time" if year is None else str(year)

# --- KPIs ---------------------------------------------------------------------------------------------

k = query_df(*ml.kpis_query(tz, include_podcasts, year)).iloc[0]
cols = st.columns(5)
cols[0].metric("Hours listened", f"{k['hours']:,.0f}" if k["hours"] >= 10 else f"{k['hours']:,.1f}")
cols[1].metric("Streams", theme.fmt_int(k["streams"]), help="Plays of at least 30 s (Spotify's convention).")
cols[2].metric("Unique tracks", theme.fmt_int(k["unique_tracks"]))
cols[3].metric("Unique artists", theme.fmt_int(k["unique_artists"]))
cols[4].metric("Active days", theme.fmt_int(k["active_days"]))
st.caption(
    f"{period.capitalize()} · {'music + podcasts' if include_podcasts else 'music only'} · {tz}. "
    f"A *stream* is a play of ≥ 30 s; hours and minutes count every play ({theme.fmt_int(k['plays'])} plays)."
)
with st.expander("By year"):
    by_year = query_df(*ml.kpis_by_year_query(tz, include_podcasts))
    st.dataframe(
        by_year.drop(columns=["minutes"]),
        hide_index=True,
        column_config={
            "year": st.column_config.NumberColumn(format="%d"),
            "hours": st.column_config.NumberColumn(format="%.1f"),
        },
    )

# --- calendar -----------------------------------------------------------------------------------------

st.subheader("Listening calendar")
daily = query_df(*ml.daily_query(tz, include_podcasts, year))
cal_years = years if year is None else [year]
grids = {y: ml.calendar_grid(daily[pd.to_datetime(daily["day"]).dt.year == y], y) for y in cal_years}
active = daily["minutes"]
zmax = float(active.quantile(0.98)) if len(active) else 1.0
zmax = max(zmax, 1.0)
# Days without listening get a neutral grey; any listening starts on the sequential ramp.
cal_scale = [[0.0, theme.GRID], [1e-6, theme.SEQUENTIAL[0]]] + [
    [max(p, 1e-6), c] for p, c in theme.SEQUENTIAL_SCALE[1:]
]

fig = make_subplots(
    rows=len(cal_years),
    cols=1,
    subplot_titles=[str(y) for y in cal_years],
    vertical_spacing=0.25 / len(cal_years),
)
for i, y in enumerate(cal_years, start=1):
    g = grids[y]
    z = g.pivot(index="weekday", columns="week", values="minutes").reindex(range(7))
    dates = (
        g.assign(day=g["day"].astype(str))
        .pivot(index="weekday", columns="week", values="day")
        .reindex(range(7))
    )
    streams = g.pivot(index="weekday", columns="week", values="streams").reindex(range(7))
    custom = [[[dates.iat[r, c], streams.iat[r, c]] for c in range(z.shape[1])] for r in range(7)]
    fig.add_trace(
        go.Heatmap(
            z=z.to_numpy(),
            x=list(z.columns),
            y=ml.WEEKDAYS,
            customdata=custom,
            colorscale=cal_scale,
            zmin=0,
            zmax=zmax,
            xgap=2,
            ygap=2,
            showscale=i == 1,
            colorbar=dict(title="min", thickness=10, len=min(1.0, 1.6 / len(cal_years)), y=1, yanchor="top"),
            hovertemplate="%{customdata[0]}<br>%{z:,.0f} min · %{customdata[1]} streams<extra></extra>",
        ),
        row=i,
        col=1,
    )
    first = g.groupby(g["day"].map(lambda d: d.month))["week"].min()
    fig.update_xaxes(
        tickvals=list(first.to_numpy()),
        ticktext=[pd.Timestamp(2001, m, 1).strftime("%b") for m in first.index],
        showgrid=False,
        row=i,
        col=1,
    )
    fig.update_yaxes(autorange="reversed", showgrid=False, tickvals=["Mon", "Wed", "Fri"], row=i, col=1)
fig.update_layout(
    title=f"Minutes per day ({period}, {tz})",
    height=120 + 170 * len(cal_years),
)
plot(fig)
st.caption("Colour saturates at the 98th percentile of active days; hover shows exact minutes.")
with st.expander("Data"):
    st.dataframe(
        daily, hide_index=True, column_config={"minutes": st.column_config.NumberColumn(format="%.1f")}
    )

# --- hour x weekday -----------------------------------------------------------------------------------

st.subheader("Listening clock")
hw = query_df(*ml.hour_weekday_query(tz, include_podcasts, year))
z = hw.pivot(index="weekday", columns="hour", values="minutes").reindex(range(7))
s = hw.pivot(index="weekday", columns="hour", values="streams").reindex(range(7))
fig = go.Figure(
    go.Heatmap(
        z=z.to_numpy(),
        x=[f"{h:02d}:00" for h in z.columns],
        y=ml.WEEKDAYS,
        customdata=s.to_numpy(),
        colorscale=theme.SEQUENTIAL_SCALE,
        zmin=0,
        xgap=2,
        ygap=2,
        colorbar=dict(title="min", thickness=10),
        hovertemplate="%{y} %{x}<br>%{z:,.0f} min · %{customdata} streams<extra></extra>",
    )
)
fig.update_yaxes(autorange="reversed", showgrid=False)
fig.update_xaxes(showgrid=False, tickangle=0, dtick=3)
fig.update_layout(title=f"Minutes by hour of day × weekday (start time in {tz}, {period})", height=340)
plot(fig)
with st.expander("Data"):
    st.dataframe(
        hw.assign(weekday=hw["weekday"].map(dict(enumerate(ml.WEEKDAYS)))),
        hide_index=True,
        column_config={"minutes": st.column_config.NumberColumn(format="%.1f")},
    )

# --- sessions -----------------------------------------------------------------------------------------

st.subheader("Sessions")
sessions = query_df(*ml.sessions_query(tz, include_podcasts, year))
summary = ml.session_summary(sessions)
sc = st.columns(4)
sc[0].metric("Sessions", theme.fmt_int(summary["count"]))
if summary["count"]:
    sc[1].metric("Average session", f"{summary['avg_min']:,.0f} min")
    sc[2].metric("Median session", f"{summary['median_min']:,.0f} min")
    sc[3].metric(
        "Longest session",
        f"{summary['longest_min'] / 60:,.1f} h",
        help=f"Started {summary['longest_start']:%Y-%m-%d %H:%M} ({tz}).",
    )
st.caption(
    f"A new session starts after a gap of more than {ml.SESSION_GAP_MINUTES} min between the end of one "
    "play and the start of the next. Length is wall-clock time from first start to last end."
)
buckets = ml.session_length_buckets(sessions)
fig = go.Figure(
    go.Bar(
        x=buckets["bucket"],
        y=buckets["sessions"],
        customdata=buckets["share"] * 100,
        marker_color=theme.CATEGORICAL[0],
        hovertemplate="%{x}: %{y:,} sessions (%{customdata:.0f}%)<extra></extra>",
    )
)
fig.update_layout(title=f"Session length distribution ({period})", height=320, bargap=0.3)
fig.update_xaxes(title="Session length", showgrid=False)
fig.update_yaxes(title="Sessions")
plot(fig)
with st.expander("Data"):
    st.dataframe(
        sessions.sort_values("length_min", ascending=False),
        hide_index=True,
        column_config={
            "length_min": st.column_config.NumberColumn(format="%.1f"),
            "listened_min": st.column_config.NumberColumn(format="%.1f"),
        },
    )

# --- top artists over time ----------------------------------------------------------------------------

who = "artists & shows" if include_podcasts else "artists"
st.subheader(f"Top {who} over time")
RANK_CAP = 20
ranks = query_df(*ml.monthly_artist_ranks_query(tz, include_podcasts, year))
order = ranks.drop_duplicates("artist").sort_values("overall_rank")["artist"].tolist() if len(ranks) else []
colors = theme.color_map(order)
fig = go.Figure()
for artist in order:
    a = ranks[ranks["artist"] == artist].sort_values("month")
    # Draw a continuous line only through consecutive months within the cap; gaps elsewhere.
    months = pd.date_range(a["month"].min(), a["month"].max(), freq="MS")
    a = a.set_index(pd.to_datetime(a["month"])).reindex(months)
    shown = a["rank"].where(a["rank"] <= RANK_CAP)
    fig.add_trace(
        go.Scatter(
            x=months,
            y=shown,
            name=artist,
            mode="lines+markers",
            line=dict(color=colors[artist], width=2),
            marker=dict(color=colors[artist], size=8),
            connectgaps=False,
            customdata=a[["minutes", "streams"]].to_numpy(),
            hovertemplate=(
                f"<b>{artist}</b><br>%{{x|%b %Y}}: #%{{y}}<br>%{{customdata[0]:,.0f}} min · "
                "%{customdata[1]:,.0f} streams<extra></extra>"
            ),
        )
    )
fig.update_layout(
    title=f"Monthly rank of your all-time top {len(order)} {who} by minutes ({period})",
    height=500,
    hovermode="closest",
    legend=dict(orientation="h", yanchor="top", y=-0.08, xanchor="left", x=0),
)
fig.update_yaxes(title="Rank that month", tickvals=[1, 5, 10, 15, 20])
theme.invert_rank_axis(fig, RANK_CAP)
plot(fig)
st.caption(
    f"Rank among all {who} you played that month. Months ranked below #{RANK_CAP} or with no plays are gaps. "
    "Colours follow all-time rank, so they stay the same when you change the year."
)
with st.expander("Data"):
    st.dataframe(
        ranks, hide_index=True, column_config={"minutes": st.column_config.NumberColumn(format="%.1f")}
    )

t1, t2 = st.columns(2)
fmt = {"minutes": st.column_config.NumberColumn(format="%.0f")}
with t1:
    st.markdown(f"**Top {who}** ({period})")
    st.dataframe(
        query_df(*ml.top_artists_query(tz, include_podcasts, year)), hide_index=True, column_config=fmt
    )
with t2:
    st.markdown(f"**Top {'tracks & episodes' if include_podcasts else 'tracks'}** ({period})")
    st.dataframe(
        query_df(*ml.top_tracks_query(tz, include_podcasts, year)), hide_index=True, column_config=fmt
    )
