"""World Map (page 11): the #1 song / top artist per country, week by week.

Data comes from the ``worldmap_weekly`` and ``worldmap_no1_runs`` marts
(``sql/marts/11_worldmap__*.sql``). Query functions take a DuckDB connection; the SQL is also exposed as
module constants so the Streamlit page can run it through the cached ``query_df``. Everything else here
is pure pandas / Plotly so it can be unit-tested without Streamlit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import duckdb
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go

from explore_spotify.viz import theme

OTHER = "Other"
MAX_NAMED = 7  # most named categories on the map (+ "Other")
# Default named categories on maps: CONTRIBUTING caps all-pairs forms (maps, scatter) at 3 hues for
# colour-vision safety; up to MAX_NAMED is opt-in, with hover + legend as the secondary encoding.
DEFAULT_NAMED = 3

# Countries too small to see on Plotly's 110m world map (or missing from it entirely). Shown as markers
# at their centroid (countries.lat/lon) on top of the choropleth.
SMALL_COUNTRIES = frozenset(
    {"ad", "bh", "cy", "hk", "li", "lu", "mc", "mo", "mt", "qa", "sg", "sm", "va", "mu", "bb", "tt"}
)

SCOPES = {
    "World": "world",
    "Europe": "europe",
    "Asia": "asia",
    "Africa": "africa",
    "North America": "north america",
    "South America": "south america",
}


@dataclass(frozen=True)
class Metric:
    label: str
    column: str  # value column (sequential) or key column (categorical)
    kind: str  # "categorical" | "sequential"
    is_share: bool = False
    name_column: str | None = None  # categorical: display-name column


METRICS: dict[str, Metric] = {
    "track": Metric("#1 track", "top_track_id", "categorical", name_column="top_track_label"),
    "artist": Metric("Top artist", "top_artist_id", "categorical", name_column="top_artist_name"),
    "streams_per_day": Metric("Top 200 streams per day", "streams_per_day", "sequential"),
    "top_track_share": Metric("#1 track's share of streams", "top_track_share", "sequential", True),
    "top_artist_share": Metric("Top artist's share of streams", "top_artist_share", "sequential", True),
    "local_share": Metric(
        "Local-only hits share (not on Global Top 200)", "local_share", "sequential", is_share=True
    ),
}

# ----------------------------------------------------------------------------------------------- SQL

WEEKS_SQL = """
SELECT week, any_value(iso_week) AS iso_week,
       count(*) FILTER (WHERE iso3 IS NOT NULL)              AS countries,
       count(*) FILTER (WHERE iso3 IS NOT NULL AND days = 7) AS full_countries
FROM worldmap_weekly GROUP BY week ORDER BY week
"""

_MAP_COLUMNS = """
week, iso_week, country, iso3, country_name, region, lat, lon, days, total_streams, streams_per_day,
top_track_id, top_track_name, top_track_artist, top_track_streams, top_track_share, top_track_days_at_1,
top_artist_id, top_artist_name, top_artist_streams, top_artist_share, local_share
"""

WEEK_MAP_SQL = f"""
SELECT {_MAP_COLUMNS} FROM worldmap_weekly
WHERE week = CAST(? AS DATE) AND iso3 IS NOT NULL
ORDER BY country
"""

RANGE_MAP_SQL = f"""
SELECT {_MAP_COLUMNS} FROM worldmap_weekly
WHERE week BETWEEN CAST(? AS DATE) AND CAST(? AS DATE) AND iso3 IS NOT NULL
ORDER BY week, country
"""

GLOBAL_WEEK_SQL = (
    f"SELECT {_MAP_COLUMNS} FROM worldmap_weekly WHERE week = CAST(? AS DATE) AND country = 'global'"
)

COUNTRIES_SQL = """
SELECT country, any_value(country_name) AS country_name, sum(total_streams) AS total_streams
FROM worldmap_weekly GROUP BY country ORDER BY (country = 'global') DESC, total_streams DESC
"""

RUNS_SQL = """
SELECT country, country_name, iso3, track_id, track_name, artist_name, start_week, end_week, weeks, streams
FROM worldmap_no1_runs
WHERE end_week >= CAST(? AS DATE) AND start_week <= CAST(? AS DATE)
ORDER BY country, start_week
"""

LONGEST_RUNS_SQL = """
SELECT country, country_name, track_name, artist_name, weeks, start_week, end_week, streams
FROM worldmap_no1_runs
QUALIFY row_number() OVER (PARTITION BY country ORDER BY weeks DESC, start_week) <= CAST(? AS INTEGER)
ORDER BY weeks DESC, country, start_week
"""

COUNTRY_WEEK_TOP_SQL = """
SELECT e.track_id, coalesce(t.name, e.track_id) AS track_name, t.primary_artist_name AS artist_name,
       sum(e.streams) AS streams, min(e.position) AS best_position, count(*) AS days_on_chart
FROM chart_entries e
LEFT JOIN tracks t ON t.track_id = e.track_id
WHERE e.chart = 'top200' AND e.country = ? AND e.streams IS NOT NULL
  AND e.chart_date BETWEEN CAST(? AS DATE) AND CAST(? AS DATE) + 6
GROUP BY ALL
ORDER BY streams DESC, e.track_id
LIMIT CAST(? AS INTEGER)
"""


# ------------------------------------------------------------------------------------------ queries


def available_weeks(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Every ISO week in the mart with how many mappable countries and chart days it has."""
    return con.execute(WEEKS_SQL).df()


def week_map(con: duckdb.DuckDBPyConnection, week: date | str) -> pd.DataFrame:
    """One row per mappable country (iso3 not NULL) for the given ISO week (any date in it works)."""
    return con.execute(WEEK_MAP_SQL, [week_start(week)]).df()


def range_map(con: duckdb.DuckDBPyConnection, start: date | str, end: date | str) -> pd.DataFrame:
    return con.execute(RANGE_MAP_SQL, [week_start(start), week_start(end)]).df()


def no1_runs(con: duckdb.DuckDBPyConnection, start: date | str, end: date | str) -> pd.DataFrame:
    """#1 runs overlapping ``[start, end]`` (weeks)."""
    return con.execute(RUNS_SQL, [week_start(start), week_start(end)]).df()


def longest_runs(con: duckdb.DuckDBPyConnection, per_country: int = 1) -> pd.DataFrame:
    """The ``per_country`` longest #1 runs of each country, longest first."""
    return con.execute(LONGEST_RUNS_SQL, [per_country]).df()


def country_week_top(con: duckdb.DuckDBPyConnection, country: str, week: date | str, n: int = 10):
    """Top ``n`` tracks by streams summed over one ISO week in one country (straight from chart_entries)."""
    ws = week_start(week)
    return con.execute(COUNTRY_WEEK_TOP_SQL, [country, ws, ws, n]).df()


# --------------------------------------------------------------------------------------- pure helpers


def week_start(d: date | str | pd.Timestamp) -> date:
    """Monday of the ISO week containing ``d``."""
    d = pd.Timestamp(d).date()
    return d - timedelta(days=d.weekday())


def default_week(weeks: pd.DataFrame) -> date | None:
    """Latest week in which >= 90% of the best week's country count charted all 7 days."""
    if weeks.empty:
        return None
    full = weeks[weeks["full_countries"] >= 0.9 * weeks["full_countries"].max()]
    pick = full if not full.empty else weeks
    return pd.Timestamp(pick["week"].max()).date()


def subsample_weeks(weeks: list, step: int) -> list:
    """Every ``step``-th week, always keeping the last one (keeps animation payloads small)."""
    if step <= 1 or len(weeks) <= 2:
        return list(weeks)
    picked = list(weeks[::step])
    if picked[-1] != weeks[-1]:
        picked.append(weeks[-1])
    return picked


def add_labels(df: pd.DataFrame) -> pd.DataFrame:
    """Add ``top_track_label`` ('Track – Artist') and a pre-formatted ``hover`` text column."""
    df = df.copy()
    artist = df["top_track_artist"].fillna("?")
    df["top_track_label"] = df["top_track_name"].fillna("?") + " – " + artist

    def pct(x) -> str:
        return "–" if pd.isna(x) else f"{x:.1%}"

    def num(x) -> str:
        return "–" if pd.isna(x) else theme.fmt_int(x)

    df["hover"] = [
        f"<b>{r.country_name}</b> · {r.iso_week}"
        f"{'' if r.days >= 7 else f' ({r.days} chart days)'}<br>"
        f"#1 track: <b>{r.top_track_name}</b> – {r.top_track_artist}<br>"
        f"&nbsp;&nbsp;{num(r.top_track_streams)} streams ({pct(r.top_track_share)} of Top 200)<br>"
        f"Top artist: <b>{r.top_artist_name}</b> · "
        f"{num(r.top_artist_streams)} ({pct(r.top_artist_share)})<br>"
        f"Top 200 streams: {num(r.total_streams)} ({num(r.streams_per_day)}/day)<br>"
        f"Local-only hits: {pct(r.local_share)}"
        for r in df.itertuples()
    ]
    return df


def rank_categories(df: pd.DataFrame, metric: str, n: int = MAX_NAMED) -> pd.DataFrame:
    """The most widespread #1s: ``[key, name, countries, streams]``, at most ``n`` rows.

    Ranked by the number of country-weeks the entity is #1 in ``df`` (one week -> number of countries),
    ties broken by the streams it earned there.
    """
    m = METRICS[metric]
    if m.kind != "categorical":
        raise ValueError(f"{metric} is not a categorical metric")
    df = add_labels(df) if m.name_column not in df else df
    streams = "top_track_streams" if metric == "track" else "top_artist_streams"
    out = (
        df.dropna(subset=[m.column])
        .groupby(m.column, as_index=False)
        .agg(name=(m.name_column, "first"), countries=(m.column, "size"), streams=(streams, "sum"))
        .rename(columns={m.column: "key"})
        .sort_values(["countries", "streams", "key"], ascending=[False, False, True])
        .head(max(0, min(n, MAX_NAMED)))
        .reset_index(drop=True)
    )
    return out


def assign_categories(df: pd.DataFrame, metric: str, categories: pd.DataFrame) -> pd.DataFrame:
    """Add ``category`` (display name, or "Other") and ``category_code`` (0..k, k = Other)."""
    m = METRICS[metric]
    keys = list(categories["key"])
    names = dict(zip(categories["key"], categories["name"], strict=True))
    df = df.copy()
    code = {k: i for i, k in enumerate(keys)}
    df["category_code"] = df[m.column].map(code).fillna(len(keys)).astype(int)
    df["category"] = df[m.column].map(names).fillna(OTHER)
    return df


def category_colors(categories: pd.DataFrame) -> dict[str, str]:
    """Display name -> colour, in the ranked order (theme.color_map), plus "Other" grey."""
    colors = theme.color_map(list(categories["name"]), max_series=MAX_NAMED)
    colors[OTHER] = theme.OTHER_COLOR
    return colors


def _discrete_scale(colors: list[str]) -> list[list]:
    """A stepped colorscale mapping integer z = 0..len-1 to ``colors`` (use zmin=-0.5, zmax=len-0.5)."""
    k = len(colors)
    if k == 1:
        return [[0, colors[0]], [1, colors[0]]]
    scale = []
    for i, c in enumerate(colors):
        scale += [[i / k, c], [(i + 1) / k, c]]
    return scale


# ------------------------------------------------------------------------------------------- figures


def _geo_layout(fig: go.Figure, scope: str = "world") -> None:
    fig.update_geos(
        scope=scope,
        projection_type="natural earth" if scope == "world" else None,
        showland=True,
        landcolor="#f2f2f2",
        showcountries=True,
        countrycolor="#ffffff",
        countrywidth=0.5,
        showocean=False,
        showlakes=False,
        lataxis_range=[-58, 85] if scope == "world" else None,
    )
    fig.update_layout(margin=dict(l=0, r=0, t=110, b=0), height=600)


def _traces(
    df: pd.DataFrame, metric: str, colors: list[str] | None, zrange: tuple[float, float] | None, small: bool
) -> list:
    """Choropleth trace + small-country marker trace for one frame."""
    m = METRICS[metric]
    if m.kind == "categorical":
        z = df["category_code"]
        marker_color = [colors[i] for i in df["category_code"]]
        choro = go.Choropleth(
            locations=df["iso3"],
            z=z,
            zmin=-0.5,
            zmax=len(colors) - 0.5,
            colorscale=_discrete_scale(colors),
            showscale=False,
            text=df["hover"],
            customdata=df["iso3"],
            hovertemplate="%{text}<extra></extra>",
            marker_line_color="#ffffff",
            marker_line_width=0.5,
            name="",
        )
        marker = dict(color=marker_color)
    else:
        lo, hi = zrange if zrange else (df[m.column].min(), df[m.column].max())
        choro = go.Choropleth(
            locations=df["iso3"],
            z=df[m.column],
            zmin=lo,
            zmax=hi,
            colorscale=theme.SEQUENTIAL_SCALE,
            colorbar=dict(title=dict(text=m.label, side="right"), tickformat=".0%" if m.is_share else "~s"),
            text=df["hover"],
            customdata=df["iso3"],
            hovertemplate="%{text}<extra></extra>",
            marker_line_color="#ffffff",
            marker_line_width=0.5,
            name="",
        )
        marker = dict(color=df[m.column], colorscale=theme.SEQUENTIAL_SCALE, cmin=lo, cmax=hi)
    sm = df[df["country"].isin(SMALL_COUNTRIES)] if small else df.iloc[0:0]
    sel = df.index.isin(sm.index)
    color = marker["color"]
    marker["color"] = [c for c, s in zip(color, sel, strict=True) if s]
    dots = go.Scattergeo(
        lat=sm["lat"],
        lon=sm["lon"],
        text=sm["hover"],
        customdata=sm["iso3"],
        hovertemplate="%{text}<extra></extra>",
        mode="markers",
        marker=dict(size=9, line=dict(color="#ffffff", width=1), **marker),
        showlegend=False,
        name="small countries",
    )
    return [choro, dots]


def _legend_traces(colors: dict[str, str]) -> list[go.Scattergeo]:
    return [
        go.Scattergeo(
            lat=[None],
            lon=[None],
            mode="markers",
            marker=dict(size=11, symbol="square", color=c),
            name=name,
            showlegend=True,
            hoverinfo="skip",
        )
        for name, c in colors.items()
    ]


def _prepare(df: pd.DataFrame, metric: str, n_named: int):
    """Labelled frame, colour list (index = category_code) and name -> colour legend mapping."""
    df = add_labels(df).reset_index(drop=True)
    if METRICS[metric].kind != "categorical":
        return df, None, None
    categories = rank_categories(df, metric, n_named)
    df = assign_categories(df, metric, categories)
    colors = category_colors(categories)
    return df, list(colors.values()), colors


def map_figure(
    df: pd.DataFrame,
    metric: str,
    *,
    n_named: int = DEFAULT_NAMED,
    small_markers: bool = True,
    scope: str = "world",
    title: str | None = None,
) -> go.Figure:
    """Single-week choropleth (``df`` = rows of one week from ``week_map``)."""
    m = METRICS[metric]
    df, color_list, colors = _prepare(df, metric, n_named)
    fig = go.Figure(_traces(df, metric, color_list, None, small_markers))
    if colors:
        fig.add_traces(_legend_traces(colors))
    _geo_layout(fig, scope)
    fig.update_layout(title=title or m.label, showlegend=bool(colors), margin=dict(t=110 if colors else 60))
    return fig


def animated_map_figure(
    df: pd.DataFrame,
    metric: str,
    *,
    n_named: int = DEFAULT_NAMED,
    small_markers: bool = True,
    scope: str = "world",
    title: str | None = None,
    frame_ms: int = 450,
) -> go.Figure:
    """Animated choropleth with one frame per week in ``df`` (subsample first to keep it light).

    Categorical colours are fixed across all frames: the ``n_named`` most widespread #1s over the
    whole window are named, everything else is "Other".
    """
    m = METRICS[metric]
    df, color_list, colors = _prepare(df, metric, n_named)
    zrange = None
    if m.kind == "sequential":
        vals = df[m.column].dropna()
        zrange = (float(vals.min()), float(vals.max())) if not vals.empty else (0.0, 1.0)
    weeks = sorted(df["week"].unique())
    frames = []
    for w in weeks:
        part = df[df["week"] == w]
        label = part["iso_week"].iloc[0]
        frames.append(go.Frame(name=label, data=_traces(part, metric, color_list, zrange, small_markers)))
    first = frames[0].data if frames else _traces(df, metric, color_list, zrange, small_markers)
    fig = go.Figure(data=list(first), frames=frames)
    if colors:
        fig.add_traces(_legend_traces(colors))
    play = dict(frame=dict(duration=frame_ms, redraw=True), transition=dict(duration=0), fromcurrent=True)
    stop = dict(frame=dict(duration=0, redraw=False), mode="immediate", transition=dict(duration=0))
    fig.update_layout(
        updatemenus=[
            dict(
                type="buttons",
                direction="left",
                x=0,
                y=0,
                xanchor="left",
                yanchor="top",
                pad=dict(t=8, r=8),
                showactive=False,
                buttons=[
                    dict(label="▶ Play", method="animate", args=[None, play]),
                    dict(label="❚❚ Pause", method="animate", args=[[None], stop]),
                ],
            )
        ],
        sliders=[
            dict(
                active=0,
                x=0.14,
                len=0.86,
                y=0,
                yanchor="top",
                pad=dict(t=8),
                currentvalue=dict(prefix="Week ", font=dict(size=13)),
                steps=[
                    dict(label=f.name, method="animate", args=[[f.name], {**stop, "frame": {"redraw": True}}])
                    for f in frames
                ],
            )
        ],
    )
    _geo_layout(fig, scope)
    fig.update_layout(
        title=title or m.label,
        showlegend=bool(colors),
        height=660,
        margin=dict(t=110 if colors else 60, b=70),
    )
    return fig


def timeline_figure(
    runs: pd.DataFrame,
    order: list[str],
    n_named: int = MAX_NAMED,
    title: str = "",
    start: date | None = None,
    end: date | None = None,
) -> go.Figure:
    """Gantt strip of #1 runs: one row per country (in ``order`` of country names), coloured by track.

    Runs are clipped to the weeks ``[start, end]`` when given. The ``n_named`` tracks with the most
    weeks at #1 across the shown runs get colours; the rest are grey.
    """
    runs = runs.copy()
    runs["start_week"] = pd.to_datetime(runs["start_week"])
    runs["end_week"] = pd.to_datetime(runs["end_week"])
    if start is not None:
        runs["start_week"] = runs["start_week"].clip(lower=pd.Timestamp(week_start(start)))
    if end is not None:
        runs["end_week"] = runs["end_week"].clip(upper=pd.Timestamp(week_start(end)))
    runs = runs[runs["end_week"] >= runs["start_week"]]
    runs["weeks"] = (runs["end_week"] - runs["start_week"]).dt.days // 7 + 1
    runs["label"] = runs["track_name"].fillna("?") + " – " + runs["artist_name"].fillna("?")
    top = (
        runs.groupby(["track_id", "label"], as_index=False)["weeks"]
        .sum()
        .sort_values(["weeks", "track_id"], ascending=[False, True])
        .head(min(n_named, MAX_NAMED))
    )
    names = dict(zip(top["track_id"], top["label"], strict=True))
    runs["category"] = runs["track_id"].map(names).fillna(OTHER)
    colors = category_colors(top.rename(columns={"label": "name"}))
    runs["start"] = runs["start_week"]
    runs["end"] = runs["end_week"] + pd.Timedelta(days=7)
    runs["period"] = (
        "weeks of " + runs["start"].dt.strftime("%Y-%m-%d") + " → " + runs["end_week"].dt.strftime("%Y-%m-%d")
    )
    fig = px.timeline(
        runs,
        x_start="start",
        x_end="end",
        y="country_name",
        color="category",
        color_discrete_map=colors,
        category_orders={"category": list(colors), "country_name": order},
        hover_name="label",
        hover_data={"weeks": True, "period": True, "category": False, "start": False, "end": False},
        title=title,
    )
    fig.update_traces(marker_line_width=0.5, marker_line_color="#ffffff")
    fig.update_yaxes(title=None)
    fig.update_xaxes(title=None)
    fig.update_layout(height=max(260, 40 * len(order) + 150), legend_title_text="", margin=dict(t=110))
    return fig
