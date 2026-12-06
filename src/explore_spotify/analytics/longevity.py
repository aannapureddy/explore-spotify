"""Longevity & Dominance (page 14): how long hits last and how concentrated each market is.

Data comes from the ``sql/marts/14_longevity__*.sql`` marts:

* ``longevity_runs`` - consecutive-day runs on a country's daily Top 200 (gaps-and-islands; up to
  :data:`MAX_MISSING_DAYS` days without any chart are bridged; ``censored_left`` / ``censored_right``
  flag runs touching a data boundary).
* ``longevity_artists`` - per (scope, artist) distinct charting titles -> one-hit wonders.
* ``longevity_artist_month`` / ``longevity_concentration`` - artist stream shares, top-10 share, Gini.

The survival analysis is a hand-rolled Kaplan-Meier estimator (no lifelines dependency) that works on
*aggregated* counts (one row per group x duration with the number of events and censored runs), so the
page only ever pulls a few thousand rows out of the 1.2M-run mart. Query builders return ``(sql,
params)`` so the page can run them through the cached ``query_df``; everything else is pure pandas /
numpy / Plotly and unit-testable without Streamlit.
"""

from __future__ import annotations

from collections.abc import Sequence

import duckdb
import numpy as np
import pandas as pd
import plotly.graph_objects as go

from explore_spotify.viz import theme

MAX_MISSING_DAYS = 2  # must match the "gap > 1 + 2" in 14_longevity__runs.sql
MAX_GROUPS = 3  # survival comparisons: at most 3 hues
MAX_COUNTRIES = 8  # Gini-over-time lines
ALL = "all"  # one-hit-wonder scope: any Top 200 chart anywhere

DEBUT_TIERS = ["Top 10", "11–50", "51–200"]
GROUPINGS = {"tier": "Debut position", "region": "Region", "year": "Debut year"}
_GROUP_EXPR = {
    "tier": (
        "CASE WHEN r.debut_position <= 10 THEN 'Top 10' "
        "WHEN r.debut_position <= 50 THEN '11–50' ELSE '51–200' END"
    ),
    "region": "c.region",
    "year": "CAST(year(r.start_date) AS VARCHAR)",
    "bucket": "CAST((r.debut_position - 1) // 10 * 10 + 1 AS VARCHAR)",  # 1, 11, 21, ... 191
    "none": "'All runs'",
}
UNITS = {"day": 1, "week": 7}
CONCENTRATION_METRICS = {
    "gini": "Gini coefficient of artist streams",
    "top10_share": "Top-10 artists' share of streams",
    "hhi": "Herfindahl index (HHI)",
}

# ----------------------------------------------------------------------------------------------- SQL

COUNTRIES_SQL = """
SELECT r.country, coalesce(c.name, r.country) AS country_name, coalesce(c.region, '?') AS region,
       count(*) AS runs, sum(r.streams) AS streams
FROM longevity_runs r LEFT JOIN countries c ON c.iso2 = r.country
GROUP BY ALL ORDER BY streams DESC
"""

OPTIONS_SQL = """
SELECT 'region' AS kind, coalesce(c.region, '?') AS value, count(*) AS runs
FROM longevity_runs r LEFT JOIN countries c ON c.iso2 = r.country GROUP BY ALL
UNION ALL
SELECT 'year', CAST(year(start_date) AS VARCHAR), count(*) FROM longevity_runs GROUP BY ALL
"""

MONTHS_SQL = "SELECT DISTINCT month FROM longevity_concentration ORDER BY month"


def _run_filter(
    country: str | None, first_run_only: bool, include_left_censored: bool
) -> tuple[list[str], list]:
    where, params = [], []
    if country:
        where.append("r.country = ?")
        params.append(country)
    if first_run_only:
        where.append("r.run_no = 1")
    if not include_left_censored:
        where.append("NOT r.censored_left")
    return where, params


def survival_counts_query(
    group_by: str = "tier",
    *,
    country: str | None = None,
    groups: Sequence[str] | None = None,
    first_run_only: bool = False,
    include_left_censored: bool = False,
    unit: str = "day",
) -> tuple[str, list]:
    """SQL + params for aggregated survival input: ``group, t, events, censored`` (one row per duration).

    ``t`` is the run length (``span_days``, or whole weeks rounded up); an *event* is a run that ended
    inside the observation window, *censored* runs were still on the chart when the data stopped.
    """
    if group_by not in _GROUP_EXPR:
        raise ValueError(f"group_by must be one of {list(_GROUP_EXPR)}")
    if unit not in UNITS:
        raise ValueError(f"unit must be one of {list(UNITS)}")
    expr = _GROUP_EXPR[group_by]
    where, params = _run_filter(country, first_run_only, include_left_censored)
    if groups:
        where.append(f"list_contains(?, {expr})")
        params.append(list(groups))
    t_expr = "r.span_days" if unit == "day" else f"CAST(ceil(r.span_days / {UNITS[unit]}) AS INTEGER)"
    sql = f"""
    SELECT grp AS "group", t, events, censored FROM (
        SELECT {expr} AS grp, {t_expr} AS t,
               count(*) FILTER (WHERE NOT r.censored_right) AS events,
               count(*) FILTER (WHERE r.censored_right)     AS censored
        FROM longevity_runs r LEFT JOIN countries c ON c.iso2 = r.country
        {"WHERE " + " AND ".join(where) if where else ""}
        GROUP BY ALL
    ) ORDER BY "group", t
    """
    return sql, params


def scatter_points_query(
    country: str | None,
    *,
    first_run_only: bool = False,
    include_left_censored: bool = False,
    limit: int = 4000,
) -> tuple[str, list]:
    """A deterministic sample (by hash) of runs for the debut-position vs lifespan scatter."""
    where, params = _run_filter(country, first_run_only, include_left_censored)
    sql = f"""
    SELECT r.country, r.track_id, t.name AS track_name, t.primary_artist_name AS artist_name,
           r.start_date, r.end_date, r.debut_position, r.peak_position, r.span_days, r.censored_right
    FROM longevity_runs r LEFT JOIN tracks t USING (track_id)
    {"WHERE " + " AND ".join(where) if where else ""}
    ORDER BY hash(r.country, r.track_id, r.start_date)
    LIMIT {int(limit)}
    """
    return sql, params


def run_stats_query(
    country: str | None, *, first_run_only: bool = False, include_left_censored: bool = False
) -> tuple[str, list]:
    """Headline counts + Spearman-style rank correlation (debut position vs run length)."""
    where, params = _run_filter(country, first_run_only, include_left_censored)
    sql = f"""
    SELECT count(*) AS runs,
           count(*) FILTER (WHERE r.censored_right) AS censored,
           count(DISTINCT r.track_id) AS tracks,
           corr(rank_pos, rank_len) AS spearman
    FROM (
        SELECT r.*, rank() OVER (ORDER BY r.debut_position) AS rank_pos,
               rank() OVER (ORDER BY r.span_days) AS rank_len
        FROM longevity_runs r
        {"WHERE " + " AND ".join(where) if where else ""}
    ) r
    """
    return sql, params


def one_hit_wonders_query(scope: str = ALL, *, include_featured: bool = False, limit: int = 500):
    """Artists with exactly one charting title in ``scope`` (a country code or ``ALL``)."""
    lead = "" if include_featured else "AND lead_titles = 1"
    sql = f"""
    SELECT artist_name, top_track_name AS hit, top_track_artist AS hit_lead_artist,
           lead_titles = 1 AS is_lead, peak_position, longest_run_days, chart_days, countries,
           streams, first_date, artist_id, top_track_id
    FROM longevity_artists
    WHERE scope = ? AND titles = 1 {lead}
    ORDER BY streams DESC, artist_id
    LIMIT {int(limit)}
    """
    return sql, [scope]


def one_hit_counts_query(*, include_featured: bool = False) -> tuple[str, list]:
    """Per country: one-hit wonders, charting artists and their ratio."""
    lead = "" if include_featured else "AND lead_titles = 1"
    denom = "" if include_featured else "WHERE lead_titles >= 1"
    sql = f"""
    SELECT a.scope AS country, coalesce(c.name, a.scope) AS country_name, coalesce(c.region, '?') AS region,
           count(*) FILTER (WHERE titles = 1 {lead}) AS one_hit_wonders,
           count(*) AS artists,
           count(*) FILTER (WHERE titles = 1 {lead}) / count(*) AS share
    FROM (SELECT * FROM longevity_artists {denom}) a
    LEFT JOIN countries c ON c.iso2 = a.scope
    WHERE a.scope <> '{ALL}'
    GROUP BY ALL
    ORDER BY one_hit_wonders DESC, country
    """
    return sql, []


def concentration_query(countries: Sequence[str]) -> tuple[str, list]:
    sql = """
    SELECT l.country, coalesce(c.name, l.country) AS country_name, l.month, l.days, l.total_streams,
           l.artists, l.top10_share, l.gini, l.hhi
    FROM longevity_concentration l LEFT JOIN countries c ON c.iso2 = l.country
    WHERE list_contains(?, l.country)
    ORDER BY l.country, l.month
    """
    return sql, [list(countries)]


def lorenz_input_query(countries: Sequence[str], month) -> tuple[str, list]:
    sql = """
    SELECT m.country, m.artist_id, coalesce(a.name, m.artist_id) AS artist_name, m.streams
    FROM longevity_artist_month m LEFT JOIN artists a USING (artist_id)
    WHERE list_contains(?, m.country) AND m.month = CAST(? AS DATE) AND m.streams > 0
    ORDER BY m.country, m.streams
    """
    return sql, [list(countries), month]


def _df(con: duckdb.DuckDBPyConnection, q: tuple[str, list]) -> pd.DataFrame:
    sql, params = q
    return con.execute(sql, params or None).df()


def survival_counts(con: duckdb.DuckDBPyConnection, group_by: str = "tier", **kw) -> pd.DataFrame:
    return _df(con, survival_counts_query(group_by, **kw))


def one_hit_wonders(con: duckdb.DuckDBPyConnection, scope: str = ALL, **kw) -> pd.DataFrame:
    return _df(con, one_hit_wonders_query(scope, **kw))


def one_hit_counts(con: duckdb.DuckDBPyConnection, **kw) -> pd.DataFrame:
    return _df(con, one_hit_counts_query(**kw))


def concentration(con: duckdb.DuckDBPyConnection, countries: Sequence[str]) -> pd.DataFrame:
    return _df(con, concentration_query(countries))


def lorenz_input(con: duckdb.DuckDBPyConnection, countries: Sequence[str], month) -> pd.DataFrame:
    return _df(con, lorenz_input_query(countries, month))


# ------------------------------------------------------------------------------------- Kaplan-Meier


def counts_from_samples(durations, observed) -> pd.DataFrame:
    """Turn per-subject ``durations`` and ``observed`` (True = event, False = right-censored) into
    the aggregated ``t, events, censored`` frame :func:`kaplan_meier` takes."""
    df = pd.DataFrame({"t": np.asarray(durations), "obs": np.asarray(observed, dtype=bool)})
    out = df.groupby("t")["obs"].agg(events="sum", n="count").reset_index()
    out["censored"] = out["n"] - out["events"]
    return out[["t", "events", "censored"]]


def kaplan_meier(counts: pd.DataFrame, z: float = 1.96) -> pd.DataFrame:
    """Kaplan-Meier survival estimate with right-censoring.

    ``counts`` has one row per distinct duration ``t`` with ``events`` (runs that ended after ``t``
    units) and ``censored`` (runs still alive when observation stopped). Subjects censored at ``t``
    are counted as at risk at ``t`` (standard convention). Returns ``t, at_risk, events, censored,
    survival, ci_low, ci_high`` where ``survival`` = S(t) = P(run length > t) and the 95% band uses
    Greenwood's variance on the log(-log) scale.
    """
    cols = ["t", "at_risk", "events", "censored", "survival", "ci_low", "ci_high"]
    if counts.empty:
        return pd.DataFrame(columns=cols)
    c = (
        counts.groupby("t", as_index=False)[["events", "censored"]]
        .sum()
        .sort_values("t")
        .reset_index(drop=True)
    )
    d = c["events"].to_numpy(dtype=float)
    removed = d + c["censored"].to_numpy(dtype=float)
    n = removed.sum() - np.concatenate([[0.0], np.cumsum(removed)[:-1]])
    with np.errstate(divide="ignore", invalid="ignore"):
        s = np.cumprod(1.0 - d / n)
        gw = np.cumsum(np.where(n > d, d / (n * (n - d)), np.inf))
        log_s = np.log(s)
        se = np.sqrt(gw) / np.abs(log_s)
        low = s ** np.exp(z * se)
        high = s ** np.exp(-z * se)
    low = np.where(s >= 1, 1.0, np.where(s <= 0, 0.0, low))
    high = np.where(s >= 1, 1.0, np.where(s <= 0, 0.0, high))
    c["at_risk"] = n.astype(int)
    c["survival"] = s
    c["ci_low"] = np.nan_to_num(low, nan=0.0)
    c["ci_high"] = np.nan_to_num(high, nan=1.0)
    return c[cols]


def kaplan_meier_by_group(counts: pd.DataFrame, z: float = 1.96) -> pd.DataFrame:
    """:func:`kaplan_meier` per ``group`` (input as from :func:`survival_counts`)."""
    parts = [kaplan_meier(g, z).assign(group=k) for k, g in counts.groupby("group", sort=False)]
    if not parts:
        return pd.DataFrame(columns=["group", "t", "at_risk", "events", "censored", "survival"])
    return pd.concat(parts, ignore_index=True)


def median_survival(curve: pd.DataFrame) -> float | None:
    """Smallest t with S(t) <= 0.5; ``None`` if the curve never gets there ("not reached")."""
    hit = curve.loc[curve["survival"] <= 0.5, "t"]
    return None if hit.empty else float(hit.iloc[0])


def survival_at(curve: pd.DataFrame, t: float) -> float:
    """S(t) read off the step function (1.0 before the first event time)."""
    before = curve.loc[curve["t"] <= t, "survival"]
    return 1.0 if before.empty else float(before.iloc[-1])


def survival_summary(curves: pd.DataFrame, at: Sequence[int] = (7, 30, 90, 365)) -> pd.DataFrame:
    rows = []
    for g, c in curves.groupby("group", sort=False):
        row = {
            "group": g,
            "runs": int(c["events"].sum() + c["censored"].sum()),
            "censored": int(c["censored"].sum()),
            "median": median_survival(c),
        }
        row |= {f"S({t})": survival_at(c, t) for t in at}
        rows.append(row)
    return pd.DataFrame(rows)


def group_colors(all_groups: Sequence[str]) -> dict[str, str]:
    """Stable colour per group value (tiers, regions or years in a fixed order)."""
    return theme.color_map(list(all_groups))


def _fmt_median(m: float | None, unit: str) -> str:
    return "not reached" if m is None else f"{m:,.0f} {unit}{'' if m == 1 else 's'}"


def step_xy(t, y) -> tuple[np.ndarray, np.ndarray]:
    """Explicit right-continuous step coordinates: y[i-1] holds until t[i], then drops to y[i]."""
    t, y = np.asarray(t, dtype=float), np.asarray(y, dtype=float)
    if len(t) == 0:
        return t, y
    xs = np.repeat(t, 2)[1:]
    ys = np.repeat(y, 2)[:-1]
    return xs, ys


def survival_figure(
    curves: pd.DataFrame,
    colors: dict[str, str],
    *,
    unit: str = "day",
    log_x: bool = False,
    show_ci: bool = True,
    title: str = "",
) -> go.Figure:
    fig = go.Figure()
    for g, c in curves.groupby("group", sort=False):
        color = colors.get(g, theme.OTHER_COLOR)
        t0 = 1 if log_x else 0
        t = np.concatenate([[t0], c["t"].to_numpy(dtype=float)])
        s = np.concatenate([[1.0], c["survival"].to_numpy()])
        med = median_survival(c)
        if show_ci:
            lo = np.concatenate([[1.0], c["ci_low"].to_numpy()])
            hi = np.concatenate([[1.0], c["ci_high"].to_numpy()])
            sx, shi = step_xy(t, hi)
            _, slo = step_xy(t, lo)
            fig.add_trace(
                go.Scatter(
                    x=np.concatenate([sx, sx[::-1]]),
                    y=np.concatenate([shi, slo[::-1]]),
                    fill="toself",
                    fillcolor=color,
                    opacity=0.15,
                    line=dict(width=0),
                    hoverinfo="skip",
                    showlegend=False,
                    legendgroup=str(g),
                )
            )
        at_risk = np.concatenate([[c["at_risk"].iloc[0]], c["at_risk"].to_numpy()])
        fig.add_trace(
            go.Scatter(
                x=t,
                y=s,
                mode="lines",
                name=f"{g} · median {_fmt_median(med, unit)}",
                legendgroup=str(g),
                line=dict(color=color, width=2, shape="hv"),
                customdata=at_risk,
                hovertemplate=(
                    f"<b>{g}</b><br>%{{x:,.0f}} {unit}s: %{{y:.1%}} still charting"
                    "<br>at risk: %{customdata:,}<extra></extra>"
                ),
            )
        )
        if med is not None:
            fig.add_trace(
                go.Scatter(
                    x=[med],
                    y=[0.5],
                    mode="markers",
                    marker=dict(color=color, size=9, symbol="diamond", line=dict(width=1, color="white")),
                    hovertemplate=f"<b>{g}</b><br>median survival {_fmt_median(med, unit)}<extra></extra>",
                    showlegend=False,
                    legendgroup=str(g),
                )
            )
    fig.add_hline(y=0.5, line=dict(color=theme.AXIS, width=1, dash="dot"))
    fig.update_layout(title=title, hovermode="closest")
    fig.update_xaxes(title=f"Run length ({unit}s on the Top 200)", type="log" if log_x else "linear")
    fig.update_yaxes(title="Share of runs still charting", tickformat=".0%", range=[0, 1.02])
    return fig


# ------------------------------------------------------------------------------------- scatter


def median_by_debut(counts: pd.DataFrame) -> pd.DataFrame:
    """KM median run length per 10-position debut bucket (input: ``survival_counts(group_by='bucket')``)."""
    curves = kaplan_meier_by_group(counts)
    rows = [
        {"bucket": int(g), "median": median_survival(c), "runs": int(c["events"].sum() + c["censored"].sum())}
        for g, c in curves.groupby("group", sort=False)
    ]
    out = pd.DataFrame(rows, columns=["bucket", "median", "runs"])
    out["debut_mid"] = out["bucket"] + 4.5
    return out.sort_values("bucket").reset_index(drop=True)


def scatter_figure(
    points: pd.DataFrame, medians: pd.DataFrame | None = None, *, title: str = ""
) -> go.Figure:
    fig = go.Figure()
    styles = [(False, "Ended", theme.CATEGORICAL[0]), (True, "Still charting at data end", theme.OTHER_COLOR)]
    for censored, name, color in styles:
        p = points[points["censored_right"] == censored]
        if p.empty:
            continue
        fig.add_trace(
            go.Scattergl(
                x=p["debut_position"],
                y=p["span_days"],
                mode="markers",
                name=name,
                marker=dict(color=color, size=5, opacity=0.35),
                customdata=np.stack(
                    [
                        p["track_name"].fillna(p["track_id"]).astype(str),
                        p["artist_name"].fillna("").astype(str),
                        pd.to_datetime(p["start_date"]).dt.strftime("%Y-%m-%d"),
                        p["peak_position"],
                    ],
                    axis=-1,
                ),
                hovertemplate=(
                    "<b>%{customdata[0]}</b> – %{customdata[1]}<br>debut #%{x} on %{customdata[2]}, "
                    "peak #%{customdata[3]}<br>%{y:,} days on chart<extra></extra>"
                ),
            )
        )
    if medians is not None and not medians.dropna(subset=["median"]).empty:
        m = medians.dropna(subset=["median"])
        fig.add_trace(
            go.Scatter(
                x=m["debut_mid"],
                y=m["median"],
                mode="lines+markers",
                name="Median run length (Kaplan-Meier, per 10 positions)",
                line=dict(color=theme.CATEGORICAL[1], width=2),
                marker=dict(size=6),
                customdata=np.stack([m["bucket"], m["bucket"] + 9, m["runs"]], axis=-1),
                hovertemplate=(
                    "debut #%{customdata[0]}–%{customdata[1]}<br>median %{y:,.0f} days"
                    "<br>%{customdata[2]:,} runs<extra></extra>"
                ),
            )
        )
    fig.update_layout(title=title)
    fig.update_xaxes(title="Debut position", range=[0, 201])
    fig.update_yaxes(title="Run length (days, log scale)", type="log")
    return fig


# ------------------------------------------------------------------------------- one-hit wonders


def one_hit_bar_figure(counts: pd.DataFrame, *, top: int = 30, title: str = "") -> go.Figure:
    d = counts.sort_values("one_hit_wonders", ascending=False).head(top).iloc[::-1]
    fig = go.Figure(
        go.Bar(
            x=d["one_hit_wonders"],
            y=d["country_name"],
            orientation="h",
            marker_color=theme.CATEGORICAL[0],
            customdata=np.stack([d["artists"], d["share"]], axis=-1),
            hovertemplate=(
                "<b>%{y}</b><br>%{x:,} one-hit wonders<br>of %{customdata[0]:,} charting artists "
                "(%{customdata[1]:.0%})<extra></extra>"
            ),
        )
    )
    fig.update_layout(title=title, height=max(320, 18 * len(d) + 80))
    fig.update_xaxes(title="Artists with exactly one charting title")
    return fig


# --------------------------------------------------------------------------------- concentration


def gini(values) -> float:
    """Gini coefficient of non-negative values (sorted-rank formula; same as the SQL mart)."""
    x = np.sort(np.asarray(values, dtype=float))
    x = x[x > 0]
    n = len(x)
    if n == 0:
        return float("nan")
    i = np.arange(1, n + 1)
    return float(2.0 * (i * x).sum() / (n * x.sum()) - (n + 1.0) / n)


def lorenz_curve(values) -> pd.DataFrame:
    """Lorenz curve points: cumulative share of artists (poorest first) vs cumulative share of streams."""
    x = np.sort(np.asarray(values, dtype=float))
    x = x[x > 0]
    n = len(x)
    if n == 0:
        return pd.DataFrame({"artist_share": [0.0], "stream_share": [0.0]})
    return pd.DataFrame(
        {
            "artist_share": np.concatenate([[0.0], np.arange(1, n + 1) / n]),
            "stream_share": np.concatenate([[0.0], np.cumsum(x) / x.sum()]),
        }
    )


def lorenz_figure(
    streams: pd.DataFrame,
    countries: Sequence[str],
    names: dict[str, str],
    colors: dict[str, str],
    *,
    title="",
) -> go.Figure:
    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=[0, 1],
            y=[0, 1],
            mode="lines",
            name="Perfect equality",
            line=dict(color=theme.AXIS, width=1, dash="dash"),
            hoverinfo="skip",
        )
    )
    for c in countries:
        v = streams.loc[streams["country"] == c, "streams"]
        if v.empty:
            continue
        lc = lorenz_curve(v)
        fig.add_trace(
            go.Scatter(
                x=lc["artist_share"],
                y=lc["stream_share"],
                mode="lines",
                name=f"{names.get(c, c)} · Gini {gini(v):.2f}",
                line=dict(color=colors.get(c, theme.OTHER_COLOR), width=2),
                hovertemplate=(
                    f"<b>{names.get(c, c)}</b><br>bottom %{{x:.0%}} of artists earn "
                    "%{y:.1%} of streams<extra></extra>"
                ),
            )
        )
    fig.update_layout(title=title)
    fig.update_xaxes(title="Cumulative share of charting artists (smallest first)", tickformat=".0%")
    fig.update_yaxes(title="Cumulative share of Top 200 streams", tickformat=".0%", range=[0, 1])
    return fig


def concentration_figure(
    df: pd.DataFrame,
    metric: str,
    countries: Sequence[str],
    names: dict[str, str],
    colors: dict[str, str],
    *,
    title: str = "",
) -> go.Figure:
    if metric not in CONCENTRATION_METRICS:
        raise ValueError(f"metric must be one of {list(CONCENTRATION_METRICS)}")
    fmt = ".0%" if metric == "top10_share" else ".2f"
    fig = go.Figure()
    for c in countries:
        d = df[df["country"] == c]
        if d.empty:
            continue
        fig.add_trace(
            go.Scatter(
                x=d["month"],
                y=d[metric],
                mode="lines",
                name=names.get(c, c),
                line=dict(color=colors.get(c, theme.OTHER_COLOR), width=2),
                customdata=np.stack([d["artists"], d["days"]], axis=-1),
                hovertemplate=(
                    f"<b>{names.get(c, c)}</b> %{{x|%b %Y}}<br>{CONCENTRATION_METRICS[metric]}: "
                    f"%{{y:{fmt}}}<br>%{{customdata[0]:,}} charting artists, "
                    "%{customdata[1]} chart days<extra></extra>"
                ),
            )
        )
    fig.update_layout(title=title, hovermode="x unified")
    fig.update_yaxes(title=CONCENTRATION_METRICS[metric], tickformat=fmt)
    return fig
