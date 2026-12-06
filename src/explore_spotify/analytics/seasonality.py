"""Seasonality (page 15): calendar heatmaps, holiday resurgence, day-of-week and year-over-year effects.

Data comes from the marts in ``sql/marts/15_seasonality__*.sql``:

* ``seasonality_daily``           per (country, day): total Top 200 streams and #tracks.
* ``seasonality_track_year``      per (track, year): peak month, peak / median-other-month streams.
* ``seasonality_december_tracks`` per (country, year, track): December streams.

"Total streams" is the sum of the Top 200 only - a proxy for platform listening, not the real total.

The SQL is exposed as module constants / builders so the Streamlit page can run it through the cached
``query_df``; the ``con``-taking wrappers are for tests and scripts. Everything else is pure pandas /
Plotly so it can be unit-tested without Streamlit.
"""

from __future__ import annotations

import calendar
from dataclasses import astuple, dataclass

import duckdb
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from explore_spotify.viz import theme

HOLIDAY_MONTH = 12
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHS = list(calendar.month_abbr)[1:]
MISSING_COLOR = "#d9d9d9"
REF_YEAR = 2000  # leap year, so 29 Feb survives day-of-year alignment
PROXY_NOTE = (
    "Total streams = sum of the day's Top 200 streams: a proxy for platform listening (the long tail "
    "below #200 is not in the data)."
)


@dataclass(frozen=True)
class Thresholds:
    """When a track-year counts as a seasonal peak, and how many such years make a seasonal track.

    * ``min_share``  the peak month holds at least this share of the track's streams that year
    * ``min_ratio``  peak month >= ratio x the median of the other 11 months (zero-filled), AND
                     >= ratio x the streams two months before the peak (it is a (re-)entry, not the
                     tail of an earlier release)
    * ``min_peak``   peak-month streams pooled over all country charts (filters tiny one-country blips)
    * ``min_years``  distinct years with a peak in the same month
    """

    min_share: float = 0.5
    min_ratio: float = 5.0
    min_peak: int = 1_000_000
    min_years: int = 2

    @property
    def params(self) -> list:
        return list(astuple(self))


DEFAULT_THRESHOLDS = Thresholds()

# ----------------------------------------------------------------------------------------------- SQL

COUNTRIES_SQL = """
SELECT country, any_value(country_name) AS country_name, count(*) AS days,
       min(chart_date) AS first_day, max(chart_date) AS last_day, sum(total_streams) AS total_streams
FROM seasonality_daily
GROUP BY country
ORDER BY (country = 'global') DESC, total_streams DESC
"""

DAILY_SQL = """
SELECT chart_date, year, month, day_of_year, iso_dow, total_streams, n_tracks
FROM seasonality_daily WHERE country = ? ORDER BY chart_date
"""

# $1 min_share, $2 min_ratio, $3 min_peak, $4 min_years
_SEASONAL_CTE = """
seasonal_years AS (
    SELECT * FROM seasonality_track_year
    WHERE peak_share >= $1 AND peak_ratio >= $2 AND pre_peak_streams * $2 <= peak_streams
      AND peak_streams >= $3
),
seasonal AS (
    SELECT track_id, peak_month,
           count(*)                       AS years,
           list(year ORDER BY year)       AS year_list,
           sum(peak_streams)              AS peak_streams,
           avg(peak_share)                AS avg_peak_share,
           median(peak_ratio)             AS median_peak_ratio,
           max(peak_countries)            AS max_countries,
           min(best_position)             AS best_position
    FROM seasonal_years
    GROUP BY track_id, peak_month
    HAVING count(*) >= $4
)
"""

SEASONAL_TRACKS_SQL = f"""
WITH {_SEASONAL_CTE}
SELECT s.track_id, coalesce(t.name, s.track_id) AS track_name, t.primary_artist_name AS artist_name,
       s.peak_month, s.peak_month = {HOLIDAY_MONTH} AS is_holiday, s.years, s.year_list,
       s.peak_streams, s.avg_peak_share, s.median_peak_ratio, s.max_countries, s.best_position
FROM seasonal s LEFT JOIN tracks t ON t.track_id = s.track_id
ORDER BY s.peak_streams DESC, s.track_id
"""

CHRISTMAS_INDEX_SQL = f"""
WITH {_SEASONAL_CTE},
holiday AS (SELECT DISTINCT track_id FROM seasonal WHERE peak_month = {HOLIDAY_MONTH}),
dec AS (
    SELECT country, any_value(country_name) AS country_name, any_value(iso3) AS iso3, year,
           count(*) AS dec_days, sum(total_streams) AS dec_streams
    FROM seasonality_daily WHERE month = 12
    GROUP BY country, year
),
h AS (
    SELECT d.country, d.year, sum(d.streams) AS holiday_streams, count(*) AS holiday_tracks,
           arg_max(d.track_id, d.streams) AS top_track_id
    FROM seasonality_december_tracks d JOIN holiday USING (track_id)
    GROUP BY d.country, d.year
)
SELECT dec.country, dec.country_name, dec.iso3, dec.year, dec.dec_days, dec.dec_streams,
       coalesce(h.holiday_streams, 0)                      AS holiday_streams,
       coalesce(h.holiday_tracks, 0)                       AS holiday_tracks,
       coalesce(h.holiday_streams, 0) / dec.dec_streams    AS christmas_index,
       t.name                                              AS top_holiday_track,
       t.primary_artist_name                               AS top_holiday_artist
FROM dec
LEFT JOIN h ON h.country = dec.country AND h.year = dec.year
LEFT JOIN tracks t ON t.track_id = h.top_track_id
ORDER BY dec.year, dec.country
"""

# $5 country, $6 top N tracks: average December streams per chart day of the top holiday tracks.
HOLIDAY_DECEMBER_SQL = f"""
WITH {_SEASONAL_CTE},
holiday AS (
    SELECT track_id, peak_streams FROM seasonal WHERE peak_month = {HOLIDAY_MONTH}
),
days AS (
    SELECT year, count(*) AS dec_days FROM seasonality_daily
    WHERE month = 12 AND country = $5 GROUP BY year
),
top AS (
    SELECT h.track_id FROM holiday h
    JOIN seasonality_december_tracks d ON d.track_id = h.track_id AND d.country = $5
    GROUP BY h.track_id ORDER BY sum(d.streams) DESC, h.track_id LIMIT $6
)
SELECT d.track_id, coalesce(t.name, d.track_id) AS track_name, t.primary_artist_name AS artist_name,
       d.year, d.streams, d.days, days.dec_days, d.streams / days.dec_days AS streams_per_day,
       d.best_position
FROM seasonality_december_tracks d
JOIN top USING (track_id)
JOIN days ON days.year = d.year
LEFT JOIN tracks t ON t.track_id = d.track_id
WHERE d.country = $5
ORDER BY d.track_id, d.year
"""

TRACK_DAILY_SQL = """
SELECT chart_date, position, streams
FROM chart_entries
WHERE chart = 'top200' AND track_id = ? AND country = ? AND streams IS NOT NULL
ORDER BY chart_date
"""

# Day-of-week effect: only complete ISO weeks (7 chart days) within the selected years.
DOW_SQL = """
WITH d AS (SELECT * FROM seasonality_daily WHERE year BETWEEN ? AND ?),
w AS (
    SELECT country, week, avg(total_streams) AS week_mean
    FROM d GROUP BY country, week HAVING count(*) = 7
)
SELECT d.country, any_value(d.country_name) AS country_name, d.iso_dow,
       avg(d.total_streams / w.week_mean - 1) AS rel_to_week, count(*) AS weeks
FROM d JOIN w ON w.country = d.country AND w.week = d.week
GROUP BY d.country, d.iso_dow
"""


def seasonal_sql(thresholds: Thresholds = DEFAULT_THRESHOLDS) -> tuple[str, list]:
    return SEASONAL_TRACKS_SQL, thresholds.params


def christmas_sql(thresholds: Thresholds = DEFAULT_THRESHOLDS) -> tuple[str, list]:
    return CHRISTMAS_INDEX_SQL, thresholds.params


def holiday_december_sql(
    country: str, top_n: int = 15, thresholds: Thresholds = DEFAULT_THRESHOLDS
) -> tuple[str, list]:
    return HOLIDAY_DECEMBER_SQL, [*thresholds.params, country, int(top_n)]


# ------------------------------------------------------------------------- con wrappers (tests, scripts)


def daily(con: duckdb.DuckDBPyConnection, country: str) -> pd.DataFrame:
    return con.execute(DAILY_SQL, [country]).df()


def seasonal_tracks(
    con: duckdb.DuckDBPyConnection, thresholds: Thresholds = DEFAULT_THRESHOLDS
) -> pd.DataFrame:
    return con.execute(*seasonal_sql(thresholds)).df()


def christmas_index(
    con: duckdb.DuckDBPyConnection, thresholds: Thresholds = DEFAULT_THRESHOLDS
) -> pd.DataFrame:
    return con.execute(*christmas_sql(thresholds)).df()


def dow_effect(con: duckdb.DuckDBPyConnection, year_from: int = 1900, year_to: int = 2100) -> pd.DataFrame:
    return con.execute(DOW_SQL, [year_from, year_to]).df()


def track_daily(con: duckdb.DuckDBPyConnection, track_id: str, country: str) -> pd.DataFrame:
    return con.execute(TRACK_DAILY_SQL, [track_id, country]).df()


# --------------------------------------------------------------------------------------- pure helpers


def track_label(row) -> str:
    name, artist = row["track_name"], row.get("artist_name")
    return f"{name} – {artist}" if isinstance(artist, str) and artist else str(name)


def year_colors(years) -> dict[int, str]:
    """Stable colour per year (oldest first) so a year keeps its colour across charts and filters."""
    return {int(y): c for y, c in theme.color_map(sorted({int(y) for y in years})).items()}


def complete_daily(df: pd.DataFrame, value: str = "total_streams") -> pd.Series:
    """Daily series indexed by date over the full span, missing days as NaN."""
    if df.empty:
        return pd.Series(dtype=float)
    s = df.assign(chart_date=pd.to_datetime(df["chart_date"])).set_index("chart_date")[value].astype(float)
    return s.reindex(pd.date_range(s.index.min(), s.index.max(), freq="D"))


def calendar_grid(df: pd.DataFrame, year: int) -> dict[str, np.ndarray]:
    """GitHub-style grid for one year: 7 rows (Mon..Sun) x up to 54 week columns.

    Returns ``z`` (streams, NaN = missing or outside the year), ``in_year`` (1 for days of the year, NaN
    elsewhere) and ``text`` (hover). Column 0 is the week containing 1 January.
    """
    dates = pd.date_range(f"{year}-01-01", f"{year}-12-31", freq="D")
    offset = dates[0].day_of_week
    cols = (np.arange(len(dates)) + offset) // 7
    rows = dates.day_of_week.to_numpy()
    n_cols = int(cols.max()) + 1
    z = np.full((7, n_cols), np.nan)
    in_year = np.full((7, n_cols), np.nan)
    text = np.full((7, n_cols), "", dtype=object)
    values = {}
    if not df.empty:
        d = df.assign(chart_date=pd.to_datetime(df["chart_date"]))
        d = d[d["chart_date"].dt.year == year]
        values = {
            ts: (s, n) for ts, s, n in zip(d["chart_date"], d["total_streams"], d["n_tracks"], strict=True)
        }
    for ts, r, c in zip(dates, rows, cols, strict=True):
        in_year[r, c] = 1
        label = f"{ts:%a %d %b %Y}"
        if ts in values:
            s, n = values[ts]
            z[r, c] = float(s)
            text[r, c] = f"{label}<br>{theme.fmt_int(s)} streams<br>{int(n)} tracks charted"
        else:
            text[r, c] = f"{label}<br>no chart data"
    return {"z": z, "in_year": in_year, "text": text}


def month_ticks(year: int) -> tuple[list[int], list[str]]:
    """Week-column of the first day of each month (for calendar x-axis ticks)."""
    offset = pd.Timestamp(f"{year}-01-01").day_of_week
    vals = [(pd.Timestamp(year, m, 1).day_of_year - 1 + offset) // 7 for m in range(1, 13)]
    return vals, MONTHS


def calendar_figure(df: pd.DataFrame, years: list[int] | None = None, title: str = "") -> go.Figure:
    """One GitHub-style calendar row per year, shared sequential colour scale, grey = no data."""
    if years is None:
        years = sorted(pd.to_datetime(df["chart_date"]).dt.year.unique().tolist()) if not df.empty else []
    years = [int(y) for y in years]
    fig = make_subplots(rows=max(len(years), 1), cols=1, vertical_spacing=0.035)
    zmin = float(df["total_streams"].min()) if not df.empty else 0
    zmax = float(df["total_streams"].max()) if not df.empty else 1
    for i, year in enumerate(years, start=1):
        g = calendar_grid(df, year)
        fig.add_trace(
            go.Heatmap(
                z=g["in_year"],
                colorscale=[[0, MISSING_COLOR], [1, MISSING_COLOR]],
                showscale=False,
                hoverinfo="skip",
                xgap=2,
                ygap=2,
                name="no data",
            ),
            row=i,
            col=1,
        )
        fig.add_trace(
            go.Heatmap(
                z=g["z"],
                text=g["text"],
                hovertemplate="%{text}<extra></extra>",
                hoverongaps=True,
                coloraxis="coloraxis",
                xgap=2,
                ygap=2,
                name=str(year),
            ),
            row=i,
            col=1,
        )
        tickvals, ticktext = month_ticks(year)
        fig.update_xaxes(
            tickvals=tickvals, ticktext=ticktext, range=[-0.5, 53.5], showgrid=False, row=i, col=1
        )
        fig.update_yaxes(
            tickvals=[0, 2, 4, 6],
            ticktext=["Mon", "Wed", "Fri", "Sun"],
            title=dict(text=f"<b>{year}</b>", standoff=4),
            autorange="reversed",
            showgrid=False,
            row=i,
            col=1,
        )
    fig.update_layout(
        title=title,
        coloraxis=dict(
            colorscale=theme.SEQUENTIAL_SCALE,
            cmin=zmin,
            cmax=zmax,
            colorbar=dict(title="Streams", thickness=12),
        ),
        height=100 + 140 * max(len(years), 1),
    )
    return fig


def align_to_season(df: pd.DataFrame, peak_month: int, date_col: str = "chart_date") -> pd.DataFrame:
    """Assign each day to the season whose ``peak_month`` is nearest and add ``ref_date``.

    ``season`` is the year of that peak month; ``ref_date`` maps the day onto reference year 2000
    (2001 for days after a December peak, 1999 before a January one) so seasons overlay by day of year.
    E.g. with a December peak, 2019-12-24 and 2020-01-03 both belong to season 2019.
    """
    out = df.copy()
    dates = pd.to_datetime(out[date_col])
    diff = dates.dt.month - peak_month  # in -11..11; nearest occurrence of the peak month
    shift = np.where(diff > 6, 1, np.where(diff < -5, -1, 0))  # +1: belongs to next year's season
    season = dates.dt.year + shift
    out["season"] = season.astype(int)
    years_back = (season - REF_YEAR).astype(int)
    out["ref_date"] = [d - pd.DateOffset(years=int(n)) for d, n in zip(dates, years_back, strict=True)]
    return out


def season_curves(df: pd.DataFrame, peak_month: int, value: str = "streams") -> pd.DataFrame:
    """Daily ``value`` per season on the reference calendar, with NaN rows for off-chart days so lines
    break instead of bridging gaps. Columns: season, ref_date, chart_date, value."""
    if df.empty:
        return pd.DataFrame(columns=["season", "ref_date", "chart_date", value])
    d = df.assign(chart_date=pd.to_datetime(df["chart_date"]))
    full = pd.DataFrame({"chart_date": pd.date_range(d["chart_date"].min(), d["chart_date"].max())})
    full = full.merge(d[["chart_date", value]], on="chart_date", how="left")
    full = align_to_season(full, peak_month)
    return full[["season", "ref_date", "chart_date", value]].sort_values(["season", "ref_date"])


def season_window(peak_month: int, before: int = 1, after: int = 1) -> tuple[pd.Timestamp, pd.Timestamp]:
    """Reference-calendar window from ``before`` months before the peak month to ``after`` months after."""
    start = pd.Timestamp(REF_YEAR, peak_month, 1) - pd.DateOffset(months=before)
    end = pd.Timestamp(REF_YEAR, peak_month, 1) + pd.DateOffset(months=after + 1) - pd.Timedelta(days=1)
    return start, end


def season_curves_figure(
    curves: pd.DataFrame, peak_month: int, value: str = "streams", title: str = "", colors=None
) -> go.Figure:
    """One line per season over the reference calendar (position axis inverted, #1 on top)."""
    colors = colors or year_colors(curves["season"].unique() if not curves.empty else [])
    fig = go.Figure()
    label = "Position" if value == "position" else "Streams"
    for season, g in curves.groupby("season", sort=True):
        if g[value].notna().sum() == 0:
            continue
        fig.add_trace(
            go.Scatter(
                x=g["ref_date"],
                y=g[value],
                mode="lines",
                name=str(season),
                line=dict(color=colors.get(int(season), theme.OTHER_COLOR)),
                customdata=g["chart_date"].dt.strftime("%a %d %b %Y"),
                hovertemplate=f"%{{customdata}}<br>{label}: %{{y:,.0f}}<extra>{season}</extra>",
            )
        )
    start, end = season_window(peak_month)
    fig.update_layout(title=title, hovermode="x unified", yaxis_title=label, xaxis_title=None)
    fig.update_xaxes(tickformat="%d %b", range=[start, end])
    if value == "position":
        theme.invert_rank_axis(fig, max_rank=200)
    return fig


def yoy_frame(df: pd.DataFrame, years: list[int], window: int = 7) -> pd.DataFrame:
    """Daily total streams, ``window``-day rolling mean (centred, needs >= half the days), by year on
    the reference calendar (day-of-year overlay). Columns: year, ref_date, chart_date, streams, rolling."""
    s = complete_daily(df)
    if s.empty:
        return pd.DataFrame(columns=["year", "ref_date", "chart_date", "streams", "rolling"])
    roll = s.rolling(window, center=True, min_periods=max(1, window // 2 + 1)).mean()
    out = pd.DataFrame({"chart_date": s.index, "streams": s.to_numpy(), "rolling": roll.to_numpy()})
    out = out[out["chart_date"].dt.year.isin([int(y) for y in years])]
    out["year"] = out["chart_date"].dt.year.astype(int)
    out["ref_date"] = [
        d - pd.DateOffset(years=int(y) - REF_YEAR)
        for d, y in zip(out["chart_date"], out["year"], strict=True)
    ]
    return out.reset_index(drop=True)


def yoy_figure(frame: pd.DataFrame, title: str = "", colors=None) -> go.Figure:
    colors = colors or year_colors(frame["year"].unique() if not frame.empty else [])
    fig = go.Figure()
    for year, g in frame.groupby("year", sort=True):
        fig.add_trace(
            go.Scatter(
                x=g["ref_date"],
                y=g["rolling"],
                mode="lines",
                name=str(year),
                line=dict(color=colors.get(int(year), theme.OTHER_COLOR)),
                customdata=np.stack([g["chart_date"].dt.strftime("%a %d %b %Y"), g["streams"]], axis=-1),
                hovertemplate=(
                    "%{customdata[0]}<br>7-day mean: %{y:,.0f}<br>That day: %{customdata[1]:,.0f}"
                    f"<extra>{year}</extra>"
                ),
            )
        )
    fig.update_layout(title=title, yaxis_title="Top 200 streams per day", hovermode="x unified")
    fig.update_xaxes(tickformat="%b", dtick="M1", range=[f"{REF_YEAR}-01-01", f"{REF_YEAR}-12-31"])
    return fig


def monthly_profile(df: pd.DataFrame, trend_days: int = 365) -> pd.DataFrame:
    """Light seasonal decomposition: daily streams / centred ``trend_days`` rolling mean - 1, averaged by
    calendar month. Columns: month, month_name, seasonal (fraction above/below trend), days."""
    s = complete_daily(df)
    cols = ["month", "month_name", "seasonal", "days"]
    if s.empty:
        return pd.DataFrame(columns=cols)
    trend = s.rolling(trend_days, center=True, min_periods=int(trend_days * 0.8)).mean()
    ratio = (s / trend - 1).dropna()
    if ratio.empty:
        return pd.DataFrame(columns=cols)
    g = ratio.groupby(ratio.index.month).agg(["mean", "size"]).reset_index()
    g.columns = ["month", "seasonal", "days"]
    g["month_name"] = [MONTHS[m - 1] for m in g["month"]]
    return g[cols]


def monthly_profile_figure(profile: pd.DataFrame, title: str = "") -> go.Figure:
    lo, hi = theme.DIVERGING[1], theme.DIVERGING[-2]
    fig = go.Figure(
        go.Bar(
            x=profile["month_name"],
            y=profile["seasonal"],
            marker_color=[hi if v >= 0 else lo for v in profile["seasonal"]],
            customdata=profile["days"],
            hovertemplate="%{x}: %{y:+.1%} vs trend<br>%{customdata} days<extra></extra>",
            showlegend=False,
        )
    )
    fig.update_layout(title=title, yaxis_tickformat="+.0%", yaxis_title="vs 12-month trend")
    return fig


def dow_matrix(dow: pd.DataFrame, sort_by: int = 7) -> pd.DataFrame:
    """Countries x weekday matrix of ``rel_to_week``, rows sorted by weekday ``sort_by`` (lowest first)."""
    if dow.empty:
        return pd.DataFrame(columns=WEEKDAYS)
    m = dow.pivot_table(index="country_name", columns="iso_dow", values="rel_to_week", aggfunc="first")
    m = m.reindex(columns=range(1, 8))
    m = m.sort_values(sort_by, ascending=True)
    m.columns = WEEKDAYS
    return m


def dow_figure(matrix: pd.DataFrame, title: str = "") -> go.Figure:
    lim = float(np.nanmax(np.abs(matrix.to_numpy()))) if matrix.size else 0.1
    lim = lim if np.isfinite(lim) and lim > 0 else 0.1
    fig = go.Figure(
        go.Heatmap(
            z=matrix.to_numpy(),
            x=list(matrix.columns),
            y=list(matrix.index),
            colorscale=theme.DIVERGING_SCALE,
            zmid=0,
            zmin=-lim,
            zmax=lim,
            xgap=1,
            ygap=1,
            colorbar=dict(title="vs week", tickformat="+.0%", thickness=12),
            hovertemplate="%{y} · %{x}: %{z:+.1%} vs weekly mean<extra></extra>",
        )
    )
    fig.update_layout(title=title, height=140 + 18 * max(len(matrix), 1))
    fig.update_yaxes(autorange="reversed", showgrid=False, dtick=1)
    fig.update_xaxes(side="top", showgrid=False)
    return fig


def christmas_map_figure(df: pd.DataFrame, title: str = "") -> go.Figure:
    d = df[df["iso3"].notna()]
    text = [
        f"{r.country_name}<br>Christmas index: {r.christmas_index:.1%}<br>"
        f"{r.holiday_tracks} holiday tracks · {r.dec_days} December days"
        + (
            f"<br>Top: {r.top_holiday_track} – {r.top_holiday_artist}"
            if isinstance(r.top_holiday_track, str)
            else ""
        )
        for r in d.itertuples()
    ]
    fig = go.Figure(
        go.Choropleth(
            locations=d["iso3"],
            z=d["christmas_index"],
            text=text,
            hovertemplate="%{text}<extra></extra>",
            colorscale=theme.SEQUENTIAL_SCALE,
            zmin=0,
            marker_line_color="white",
            marker_line_width=0.5,
            colorbar=dict(title="Holiday share", tickformat=".0%", thickness=12),
        )
    )
    fig.update_geos(
        projection_type="natural earth",
        projection_rotation_lon=0,
        lonaxis_range=[-180, 180],
        lataxis_range=[-58, 85],
        showland=True,
        landcolor="#f2f2f2",  # countries without a chart
        showcountries=True,
        countrycolor="#ffffff",
        countrywidth=0.5,
        showocean=False,
        showlakes=False,
    )
    fig.update_layout(title=title, height=540)
    return fig


def holiday_heatmap_figure(df: pd.DataFrame, title: str = "") -> go.Figure:
    """Top holiday tracks x year: average December streams per chart day (SEQUENTIAL)."""
    if df.empty:
        return go.Figure().update_layout(title=title)
    d = df.assign(label=[track_label(r) for _, r in df.iterrows()])
    order = d.groupby("label")["streams"].sum().sort_values(ascending=False).index.tolist()
    m = d.pivot_table(index="label", columns="year", values="streams_per_day", aggfunc="sum").reindex(order)
    fig = go.Figure(
        go.Heatmap(
            z=m.to_numpy(),
            x=[str(c) for c in m.columns],
            y=list(m.index),
            colorscale=theme.SEQUENTIAL_SCALE,
            xgap=2,
            ygap=2,
            colorbar=dict(title="Streams/day", thickness=12),
            hovertemplate="%{y}<br>December %{x}: %{z:,.0f} streams per chart day<extra></extra>",
        )
    )
    fig.update_layout(title=title, height=140 + 26 * len(m))
    fig.update_yaxes(autorange="reversed", showgrid=False)
    fig.update_xaxes(showgrid=False, type="category")
    return fig


def peak_month_figure(seasonal: pd.DataFrame, title: str = "") -> go.Figure:
    counts = seasonal.groupby("peak_month").size().reindex(range(1, 13), fill_value=0)
    fig = go.Figure(
        go.Bar(
            x=MONTHS,
            y=counts.to_numpy(),
            marker_color=theme.CATEGORICAL[0],
            hovertemplate="%{x}: %{y} seasonal tracks<extra></extra>",
            showlegend=False,
        )
    )
    fig.update_layout(title=title, yaxis_title="Tracks")
    return fig
