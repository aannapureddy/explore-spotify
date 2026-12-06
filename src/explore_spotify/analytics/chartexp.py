"""Chart Explorer (page 10): search, rank trajectories, weekly bump charts and KPIs over ``chart_entries``.

Every query is available two ways:

* ``*_sql(...) -> (sql, params)`` - what the Streamlit page passes to the cached ``query_df``;
* ``f(con, ...) -> pandas.DataFrame`` - the same query run on a connection (tests, notebooks).

Figure builders (``trajectory_figure``, ``bump_figure``) are pure functions of those frames.

Definitions
-----------
* **Daily trajectory** - the raw daily position. Lines break on days the track was off the chart.
* **Weekly trajectory** - the mean daily position over the days the track was on the chart in that ISO
  week (Monday start); the best daily position is in the hover.
* **Weekly bump chart** - ``chartexp_weekly_top``: tracks ranked by their mean daily position over the
  chart days published that week, counting off-chart days as chart size + 1 (201 / 51).
* **Total streams** - per track, streams on the Global Top 200 if it ever charted there (worldwide,
  so no double counting), otherwise the sum over the country Top 200s it charted in. ``viral50`` has
  no streams.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

import duckdb
import pandas as pd
import plotly.graph_objects as go

from explore_spotify.viz import theme

CHARTS = {"top200": "Top 200", "viral50": "Viral 50"}
CHART_SIZE = {"top200": 200, "viral50": 50}
MAX_SERIES = 8
FUZZY_THRESHOLD = 0.75  # minimum score for a jaro-winkler-only match (score = 0.85 * similarity)

Query = tuple[str, list[Any]]
# Legends go under the plot: up to 8 long series names above it would collide with the title.
_LEGEND_BELOW = dict(orientation="h", yanchor="top", y=-0.08, xanchor="left", x=0)


def _in(values: Sequence[Any]) -> str:
    """``?, ?, ?`` placeholders for an IN list (at least one, so an empty list matches nothing)."""
    return ", ".join("?" for _ in values) if values else "NULL"


def _run(con: duckdb.DuckDBPyConnection, query: Query) -> pd.DataFrame:
    sql, params = query
    return con.execute(sql, params).df()


# ------------------------------------------------------------------------------------------- search

_SCORE = """
    CASE
        WHEN q.q = '' THEN 0.0
        WHEN s.name_key = q.q THEN 1.0
        WHEN starts_with(s.name_key, q.q) THEN 0.95
        WHEN list_bool_and([contains(s.search_key, tok) FOR tok IN q.toks]) THEN 0.9
        ELSE 0.85 * greatest(jaro_winkler_similarity(s.name_key, q.q),
                             jaro_winkler_similarity(coalesce(s.artist_key, ''), q.q))
    END
"""


def search_tracks_sql(query: str, chart: str, limit: int = 25) -> Query:
    """Fuzzy-ish track search on ``chartexp_track_summary``.

    Score tiers: exact title 1.0 > title prefix 0.95 > every query word appears in "title + artists"
    0.9 > Jaro-Winkler similarity to title or primary artist (x 0.85, kept if >= 0.75, catches typos).
    Ties go to the most-streamed (top200) / longest-charting track. An empty query lists the biggest.
    """
    sql = f"""
        WITH q AS (SELECT norm_text(?) AS q, string_split(norm_text(?), ' ') AS toks),
        scored AS (
            SELECT s.*, {_SCORE} AS score, q.q AS q
            FROM chartexp_track_summary s, q
            WHERE s.chart = ?
        )
        SELECT track_id, name, artists, peak_position, global_peak, countries, days_on_chart,
               first_date, last_date, streams_global, streams_countries, round(score, 3) AS score
        FROM scored
        WHERE q = '' OR score >= {FUZZY_THRESHOLD}
        ORDER BY score DESC, coalesce(streams_global, 0) + coalesce(streams_countries, 0) DESC,
                 days_on_chart DESC, track_id
        LIMIT ?
    """
    return sql, [query or "", query or "", chart, int(limit)]


def search_tracks(con: duckdb.DuckDBPyConnection, query: str, chart: str, limit: int = 25) -> pd.DataFrame:
    return _run(con, search_tracks_sql(query, chart, limit))


def search_artists_sql(query: str, chart: str, limit: int = 25) -> Query:
    """Fuzzy-ish artist search on ``chartexp_artist_summary`` (same tiers, on the artist name)."""
    sql = f"""
        WITH q AS (SELECT norm_text(?) AS q, string_split(norm_text(?), ' ') AS toks),
        scored AS (
            SELECT s.*, q.q AS q,
                CASE
                    WHEN q.q = '' THEN 0.0
                    WHEN s.name_key = q.q THEN 1.0
                    WHEN starts_with(s.name_key, q.q) THEN 0.95
                    WHEN list_bool_and([contains(s.name_key, tok) FOR tok IN q.toks]) THEN 0.9
                    ELSE 0.85 * jaro_winkler_similarity(s.name_key, q.q)
                END AS score
            FROM chartexp_artist_summary s, q
            WHERE s.chart = ?
        )
        SELECT artist_id, name, tracks, peak_position, countries, days_on_chart, first_date, last_date,
               streams_global, round(score, 3) AS score
        FROM scored
        WHERE q = '' OR score >= {FUZZY_THRESHOLD}
        ORDER BY score DESC, coalesce(streams_global, 0) DESC, days_on_chart DESC, artist_id
        LIMIT ?
    """
    return sql, [query or "", query or "", chart, int(limit)]


def search_artists(con: duckdb.DuckDBPyConnection, query: str, chart: str, limit: int = 25) -> pd.DataFrame:
    return _run(con, search_artists_sql(query, chart, limit))


def artist_tracks_sql(artist_id: str, chart: str, limit: int = 50) -> Query:
    """Charting tracks credited to an artist, biggest first."""
    sql = """
        SELECT s.track_id, s.name, s.artists, s.peak_position, s.global_peak, s.countries, s.days_on_chart,
               s.first_date, s.last_date, s.streams_global, s.streams_countries
        FROM track_artists ta
        JOIN chartexp_track_summary s ON s.track_id = ta.track_id AND s.chart = ?
        WHERE ta.artist_id = ?
        ORDER BY coalesce(s.streams_global, 0) + coalesce(s.streams_countries, 0) DESC,
                 s.days_on_chart DESC, s.track_id
        LIMIT ?
    """
    return sql, [chart, artist_id, int(limit)]


def artist_tracks(
    con: duckdb.DuckDBPyConnection, artist_id: str, chart: str, limit: int = 50
) -> pd.DataFrame:
    return _run(con, artist_tracks_sql(artist_id, chart, limit))


def track_label(row: pd.Series | dict) -> str:
    """'Title — Artists · peak #3 · 120 days from 2020-03' for pickers.

    The day count and first month tell apart same-titled releases (single vs album track ids).
    """
    artists = row.get("artists") or "?"
    parts = [f"{row['name']} — {artists}"]
    peak, days, first = row.get("peak_position"), row.get("days_on_chart"), row.get("first_date")
    if peak is not None and not pd.isna(peak):
        parts.append(f"peak #{int(peak)}")
    if days is not None and not pd.isna(days):
        since = f" from {pd.Timestamp(first):%Y-%m}" if first is not None and not pd.isna(first) else ""
        parts.append(f"{int(days)} days{since}")
    return " · ".join(parts)


# ------------------------------------------------------------------------------- per-track stats


def kpis_sql(track_ids: Sequence[str], chart: str) -> Query:
    """One row of whole-chart-life KPIs for the selected tracks (all countries combined)."""
    ids = list(track_ids)
    sql = f"""
        WITH e AS (
            SELECT * FROM chart_entries WHERE chart = ? AND track_id IN ({_in(ids)})
        ),
        per_track AS (
            SELECT track_id,
                   coalesce(sum(streams) FILTER (WHERE country = 'global'),
                            sum(streams) FILTER (WHERE country <> 'global')) AS streams
            FROM e GROUP BY track_id
        )
        SELECT min(position)                                            AS peak_position,
               min(position) FILTER (WHERE country = 'global')          AS global_peak,
               count(DISTINCT chart_date)                               AS days_on_chart,
               count(DISTINCT date_trunc('week', chart_date))           AS weeks_on_chart,
               count(DISTINCT country) FILTER (WHERE country <> 'global') AS countries,
               (SELECT CAST(sum(streams) AS BIGINT) FROM per_track)     AS total_streams,
               min(chart_date)                                          AS first_date,
               max(chart_date)                                          AS last_date
        FROM e
    """
    return sql, [chart, *ids]


def kpis(con: duckdb.DuckDBPyConnection, track_ids: Sequence[str], chart: str) -> dict[str, Any]:
    df = _run(con, kpis_sql(track_ids, chart))
    return {k: (None if pd.isna(v) else v) for k, v in df.iloc[0].to_dict().items()}


def track_countries_sql(track_ids: Sequence[str], chart: str) -> Query:
    """Per-country stats for the selected tracks: Global first, then by streams / days on chart."""
    ids = list(track_ids)
    sql = f"""
        SELECT * FROM (
        SELECT ce.country,
               coalesce(c.name, ce.country)       AS country_name,
               min(ce.position)                   AS peak_position,
               count(DISTINCT ce.chart_date)      AS days_on_chart,
               min(ce.chart_date)                 AS first_date,
               max(ce.chart_date)                 AS last_date,
               CAST(sum(ce.streams) AS BIGINT)    AS streams
        FROM chart_entries ce
        LEFT JOIN countries c ON c.iso2 = ce.country
        WHERE ce.chart = ? AND ce.track_id IN ({_in(ids)})
        GROUP BY ALL
        )
        ORDER BY (country = 'global') DESC, streams DESC NULLS LAST, days_on_chart DESC,
                 peak_position, country
    """
    return sql, [chart, *ids]


def track_countries(con: duckdb.DuckDBPyConnection, track_ids: Sequence[str], chart: str) -> pd.DataFrame:
    return _run(con, track_countries_sql(track_ids, chart))


def default_countries(per_country: pd.DataFrame, n_top: int = 3) -> list[str]:
    """Global (when charted) plus the ``n_top`` biggest countries from :func:`track_countries`."""
    if per_country.empty:
        return []
    codes = per_country["country"].tolist()
    out = ["global"] if "global" in codes else []
    out += [c for c in codes if c != "global"][:n_top]
    return out


# ---------------------------------------------------------------------------------- trajectories


def trajectory_sql(track_ids: Sequence[str], countries: Sequence[str], chart: str, freq: str = "D") -> Query:
    """Rank over time for tracks x countries. ``freq`` 'D' = daily, 'W' = ISO-week mean position."""
    ids, ctry = list(track_ids), list(countries)
    if freq == "W":
        select = """
            CAST(date_trunc('week', ce.chart_date) AS DATE) AS date,
            round(avg(ce.position), 1)                      AS position,
            min(ce.position)                                AS best_position,
            count(*)                                        AS days_on,
            CAST(sum(ce.streams) AS BIGINT)                 AS streams
        """
        group = "GROUP BY ALL"
    elif freq == "D":
        select = """
            ce.chart_date AS date, CAST(ce.position AS DOUBLE) AS position, ce.position AS best_position,
            1 AS days_on, ce.streams
        """
        group = ""
    else:
        raise ValueError("freq must be 'D' or 'W'")
    sql = f"""
        SELECT ce.track_id, coalesce(s.name, ce.track_id) AS name, ce.country,
               coalesce(c.name, ce.country) AS country_name, {select}
        FROM chart_entries ce
        LEFT JOIN chartexp_track_summary s ON s.chart = ce.chart AND s.track_id = ce.track_id
        LEFT JOIN countries c ON c.iso2 = ce.country
        WHERE ce.chart = ? AND ce.track_id IN ({_in(ids)}) AND ce.country IN ({_in(ctry)})
        {group}
        ORDER BY ce.track_id, ce.country, date
    """
    return sql, [chart, *ids, *ctry]


def trajectory(
    con: duckdb.DuckDBPyConnection,
    track_ids: Sequence[str],
    countries: Sequence[str],
    chart: str,
    freq: str = "D",
) -> pd.DataFrame:
    return _run(con, trajectory_sql(track_ids, countries, chart, freq))


def series_keys(track_ids: Sequence[str], countries: Sequence[str], max_series: int = MAX_SERIES):
    """Ordered (track_id, country) pairs, tracks outer, capped at ``max_series``. Returns (keys, dropped)."""
    keys = [(t, c) for t in track_ids for c in countries]
    return keys[:max_series], max(0, len(keys) - max_series)


def unique_names(names: dict[str, str]) -> dict[str, str]:
    """Disambiguate identical display names (e.g. single vs album version) with a short id suffix."""
    counts = pd.Series(list(names.values())).value_counts()
    return {k: (f"{v} ({k[:5]})" if counts.get(v, 0) > 1 else v) for k, v in names.items()}


def series_label(name: str, country_name: str, n_tracks: int, n_countries: int) -> str:
    if n_tracks <= 1:
        return country_name
    if n_countries <= 1:
        return name
    return f"{name} · {country_name}"


def _numeric(df: pd.DataFrame, cols: Sequence[str]):
    """Float matrix for Plotly customdata; NULL/NA (e.g. viral50 streams, gap rows) become NaN."""
    return df[list(cols)].apply(pd.to_numeric, errors="coerce").astype("float64").to_numpy()


def add_gaps(df: pd.DataFrame, freq: str, by: Sequence[str], value: str = "position") -> pd.DataFrame:
    """Insert a NaN row after each run so Plotly breaks the line where the track left the chart."""
    if df.empty:
        return df
    step = pd.Timedelta(days=7 if freq == "W" else 1)
    out = df.copy()
    out["date"] = pd.to_datetime(out["date"])
    out = out.sort_values([*by, "date"])
    nxt = out.groupby(list(by), sort=False)["date"].shift(-1)
    breaks = out[(nxt - out["date"]) > step].copy()
    if breaks.empty:
        return out.reset_index(drop=True)
    breaks["date"] = breaks["date"] + step
    for col in breaks.columns:
        if col not in (*by, "date", "name", "country_name", "series"):
            breaks[col] = None
    breaks[value] = float("nan")
    return pd.concat([out, breaks]).sort_values([*by, "date"]).reset_index(drop=True)


def trajectory_figure(
    df: pd.DataFrame,
    track_ids: Sequence[str],
    countries: Sequence[str],
    chart: str,
    freq: str = "D",
    names: dict[str, str] | None = None,
) -> go.Figure:
    """One 2px line per (track, country) series, #1 at the top, colours fixed by selection order."""
    keys, _ = series_keys(track_ids, countries)
    n_tracks = len({t for t, _ in keys})
    n_countries = len({c for _, c in keys})
    if names is None:
        names = dict(zip(df["track_id"], df["name"], strict=False)) if not df.empty else {}
    names = unique_names({t: names.get(t, t) for t in track_ids})
    country_names = dict(zip(df["country"], df["country_name"], strict=False)) if not df.empty else {}
    labels = {
        (t, c): series_label(names.get(t, t), country_names.get(c, c), n_tracks, n_countries) for t, c in keys
    }
    colors = theme.color_map([labels[k] for k in keys], max_series=MAX_SERIES)
    data = add_gaps(df, freq, by=["track_id", "country"]) if not df.empty else df
    unit = "week" if freq == "W" else "day"
    has_streams = chart != "viral50"

    fig = go.Figure()
    for key in keys:
        part = data[(data["track_id"] == key[0]) & (data["country"] == key[1])] if not data.empty else data
        if part.empty:
            continue
        label = labels[key]
        custom = _numeric(part, ["best_position", "days_on", "streams"])
        hover = f"<b>{label}</b><br>%{{x|%Y-%m-%d}}<br>"
        if freq == "W":
            hover += "Mean position #%{y:.1f} (best #%{customdata[0]:.0f}, %{customdata[1]:.0f} days)"
        else:
            hover += "Position #%{y:.0f}"
        if has_streams:
            hover += f"<br>Streams this {unit}: %{{customdata[2]:,.0f}}"
        fig.add_trace(
            go.Scatter(
                x=part["date"],
                y=part["position"],
                mode="lines",
                name=label,
                line=dict(color=colors[label], width=2),
                customdata=custom,
                hovertemplate=hover + "<extra></extra>",
                connectgaps=False,
            )
        )
    worst = float(df["position"].max()) if not df.empty else float(CHART_SIZE.get(chart, 200))
    theme.invert_rank_axis(fig, max_rank=int(min(CHART_SIZE.get(chart, 200), max(10, worst + 2))))
    what = "weekly mean position" if freq == "W" else "daily position"
    fig.update_layout(
        title=f"Rank trajectory — {CHARTS.get(chart, chart)}, {what}",
        yaxis_title="Position",
        xaxis_title=None,
        hovermode="closest",
        showlegend=len(fig.data) >= 2,
        height=480,
        legend=_LEGEND_BELOW,
        margin=dict(b=72),
    )
    return fig


# ------------------------------------------------------------------------------------ bump chart


def weekly_top_sql(country: str, chart: str, start: date, end: date, top_n: int = 10) -> Query:
    """Weekly top ``top_n`` for a country between two dates (weeks whose Monday falls in range)."""
    sql = """
        SELECT w.week, w.weekly_rank, w.track_id, coalesce(s.name, w.track_id) AS name, s.artists,
               w.avg_position, w.best_position, w.days_on, w.week_days, w.streams
        FROM chartexp_weekly_top w
        LEFT JOIN chartexp_track_summary s ON s.chart = w.chart AND s.track_id = w.track_id
        WHERE w.chart = ? AND w.country = ?
          AND w.week BETWEEN CAST(date_trunc('week', CAST(? AS DATE)) AS DATE) AND CAST(? AS DATE)
          AND w.weekly_rank <= ?
        ORDER BY w.week, w.weekly_rank
    """
    return sql, [chart, country, start, end, int(top_n)]


def weekly_top(
    con: duckdb.DuckDBPyConnection, country: str, chart: str, start: date, end: date, top_n: int = 10
) -> pd.DataFrame:
    return _run(con, weekly_top_sql(country, chart, start, end, top_n))


def week_range_sql(chart: str) -> Query:
    """Per country: first and last week available in ``chartexp_weekly_top`` (Global first)."""
    sql = """
        SELECT * FROM (
            SELECT w.country, coalesce(c.name, w.country) AS country_name,
                   min(w.week) AS first_week, max(w.week) AS last_week
            FROM chartexp_weekly_top w
            LEFT JOIN countries c ON c.iso2 = w.country
            WHERE w.chart = ?
            GROUP BY ALL
        )
        ORDER BY (country = 'global') DESC, country_name
    """
    return sql, [chart]


def peak_week_sql(track_ids: Sequence[str], country: str, chart: str) -> Query:
    """The best weekly rank (earliest on ties) of any of the tracks in a country, for a default window."""
    ids = list(track_ids)
    sql = f"""
        SELECT week, weekly_rank, track_id FROM chartexp_weekly_top
        WHERE chart = ? AND country = ? AND track_id IN ({_in(ids)})
        ORDER BY weekly_rank, week LIMIT 1
    """
    return sql, [chart, country, *ids]


def default_window(
    first_week: date, last_week: date, peak_week: date | None = None, weeks: int = 26
) -> tuple[date, date]:
    """``weeks`` weeks centred on ``peak_week`` (else the last ``weeks``), clipped to the data."""
    span = timedelta(weeks=weeks - 1)
    if peak_week is None:
        return max(first_week, last_week - span), last_week
    start = max(first_week, peak_week - timedelta(weeks=weeks // 2))
    end = min(last_week, start + span)
    start = max(first_week, end - span)
    return start, end


def bump_order(df: pd.DataFrame, highlight: Sequence[str] = ()) -> list[str]:
    """Track ids in colour-priority order: highlighted first, then most weeks in the top, best rank."""
    if df.empty:
        return []
    stats = (
        df.groupby("track_id")
        .agg(weeks=("week", "nunique"), best=("weekly_rank", "min"), first=("week", "min"))
        .reset_index()
        .sort_values(["weeks", "best", "first", "track_id"], ascending=[False, True, True, True])
    )
    ids = stats["track_id"].tolist()
    present = [t for t in highlight if t in ids]
    return present + [t for t in ids if t not in present]


def bump_figure(
    df: pd.DataFrame,
    chart: str,
    country_name: str,
    top_n: int = 10,
    highlight: Sequence[str] = (),
    max_labels: int = MAX_SERIES,
) -> go.Figure:
    """Weekly top-N bump chart: one line per track; the 8 most persistent (or highlighted) tracks get
    colours and an end-of-line label, the rest are thin grey lines (hover still names them)."""
    fig = go.Figure()
    order = bump_order(df, highlight)
    colored = order[:MAX_SERIES]
    colors = theme.color_map(order, max_series=MAX_SERIES)
    if not df.empty:
        names = unique_names(dict(zip(df["track_id"], df["name"], strict=False)))
        weeks = pd.Index(sorted(df["week"].unique()))
        other_in_legend = False
        # Grey "other" tracks first so the coloured ones draw on top.
        for tid in [*order[MAX_SERIES:], *colored]:
            part = df[df["track_id"] == tid].set_index("week").reindex(weeks)
            is_colored = tid in colored
            label = names[tid]
            artists = df.loc[df["track_id"] == tid, "artists"].iloc[0] or ""
            custom = _numeric(part, ["best_position", "days_on", "week_days"])
            fig.add_trace(
                go.Scatter(
                    x=part.index,
                    y=part["weekly_rank"],
                    mode="lines+markers",
                    name=label if is_colored else "Other tracks",
                    legendgroup=None if is_colored else "other",
                    showlegend=is_colored or not other_in_legend,
                    line=dict(color=colors[tid], width=2 if is_colored else 1),
                    marker=dict(size=8 if is_colored else 5, color=colors[tid]),
                    opacity=1.0 if is_colored else 0.55,
                    connectgaps=False,
                    customdata=custom,
                    hovertemplate=(
                        f"<b>{label}</b><br>{artists}<br>Week of %{{x|%Y-%m-%d}}: #%{{y}}"
                        "<br>Best day #%{customdata[0]:.0f} · on chart %{customdata[1]:.0f}"
                        "/%{customdata[2]:.0f} days<extra></extra>"
                    ),
                )
            )
            if not is_colored:
                other_in_legend = True
        # Selective direct labels: the coloured tracks, at the end of their last run, in priority order,
        # skipping a label that would sit on the same row as one already placed (a label is ~1/8 of the
        # plot wide). The legend and hover still name every coloured track.
        min_gap = pd.Timedelta(weeks=max(1.0, len(weeks) / 8))
        placed: list[tuple[pd.Timestamp, int]] = []
        for tid in colored[:max_labels]:
            last = df[df["track_id"] == tid].sort_values("week").iloc[-1]
            x, y = pd.Timestamp(last["week"]), int(last["weekly_rank"])
            if any(py == y and abs(px - x) < min_gap for px, py in placed):
                continue
            placed.append((x, y))
            text = names[tid] if len(names[tid]) <= 22 else names[tid][:21] + "…"
            fig.add_annotation(
                x=last["week"],
                y=last["weekly_rank"],
                text=text,
                showarrow=False,
                xanchor="left",
                xshift=8,
                font=dict(size=11, color=theme.INK),
            )
        fig.update_xaxes(range=[weeks.min() - pd.Timedelta(days=4), weeks.max() + pd.Timedelta(days=24)])
    theme.invert_rank_axis(fig, max_rank=top_n)
    fig.update_yaxes(dtick=1, title="Weekly rank")
    fig.update_layout(
        title=f"Weekly top {top_n} — {country_name}, {CHARTS.get(chart, chart)}",
        xaxis_title=None,
        height=560,
        hovermode="closest",
        legend={**_LEGEND_BELOW, "groupclick": "togglegroup"},
        margin=dict(b=72),
    )
    return fig
