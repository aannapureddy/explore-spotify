"""Hit Diffusion (page 13): how songs spread across countries, and which countries chart hits first.

Data comes from the ``13_diffusion__*`` marts:

* ``diffusion_coverage`` / ``diffusion_censor_windows`` - when each Top 200 chart was observed;
* ``diffusion_first_seen`` - per (track, country) first Top 200 / top-10 date with censoring flags;
* ``diffusion_tracks`` - per observable track: origin country, countries reached, days to 50%.

Censoring (why some "first appearances" are ignored)
----------------------------------------------------
A first appearance only means "the song arrived" if we were already watching that chart. So we drop:

* tracks first seen in the first 14 days of the data (they were probably charting before 2017-01-01);
* per country, first appearances in the 14 days after that country's own data start (kr, ru, ua, eg, in,
  ...) or after a gap of more than 7 missing days (lu, ni, bg have long holes);
* per country, tracks that first charted anywhere before that country's data started.

Every query is available two ways, like ``analytics.chartexp``: ``*_sql(...) -> (sql, params)`` for the
page's cached ``query_df``, and ``f(con, ...) -> DataFrame`` for tests and notebooks. Figure builders are
pure functions of those frames.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import duckdb
import pandas as pd
import plotly.graph_objects as go

from explore_spotify.analytics.chartexp import _SCORE, FUZZY_THRESHOLD
from explore_spotify.analytics.worldmap import SMALL_COUNTRIES
from explore_spotify.viz import theme

Query = tuple[str, list[Any]]

CENSOR_REASONS = {
    "data_start": "first 14 days of this country's data",
    "after_gap": "within 14 days after a gap in this country's data",
    "late_country": "country's data starts after the track first charted elsewhere",
}
CENSORED_COLOR = "#d9d9d9"
# Explicit centre / rotation: Plotly otherwise sometimes centres the world on the Pacific. Land without
# data is near-white with grey borders so a zero (grey midpoint of DIVERGING) still reads as data.
_GEO = dict(
    projection_type="natural earth",
    projection_rotation=dict(lon=0, lat=0),
    center=dict(lon=0, lat=10),
    lonaxis_range=[-180, 180],
    lataxis_range=[-58, 85],
    showland=True,
    landcolor="#fafafa",
    showcountries=True,
    countrycolor=theme.GRID,
    countrywidth=0.5,
)
_DATA_LINE = dict(marker_line_color=theme.AXIS, marker_line_width=0.5)


def _run(con: duckdb.DuckDBPyConnection, query: Query) -> pd.DataFrame:
    sql, params = query
    return con.execute(sql, params).df()


# ------------------------------------------------------------------------------------------- search

_TRACK_COLUMNS = """
d.track_id, d.name, d.artists, d.origin_country, d.origin_country_name, d.origin_date, d.n_origin_ties,
d.countries_reached, d.countries_charted, d.days_to_half, d.days_to_all, d.global_first_date,
d.global_peak, d.origin_lead_days, d.streams_global, d.streams_countries, d.days_observed
"""


def search_tracks_sql(query: str, limit: int = 25) -> Query:
    """Search observable tracks with the Chart Explorer's scoring (``chartexp_track_summary`` keys).

    Exact title > title prefix > all words in "title + artists" > Jaro-Winkler on title / artist.
    Ties (and an empty query) go to the tracks that reached the most countries.
    """
    sql = f"""
        WITH q AS (SELECT norm_text(?) AS q, string_split(norm_text(?), ' ') AS toks),
        scored AS (
            SELECT {_TRACK_COLUMNS}, {_SCORE} AS score, q.q AS q
            FROM diffusion_tracks d
            JOIN chartexp_track_summary s ON s.chart = 'top200' AND s.track_id = d.track_id
            CROSS JOIN q
        )
        SELECT * EXCLUDE (q) FROM scored
        WHERE q = '' OR score >= {FUZZY_THRESHOLD}
        ORDER BY score DESC, countries_reached DESC,
                 coalesce(streams_global, 0) + coalesce(streams_countries, 0) DESC, track_id
        LIMIT ?
    """
    return sql, [query or "", query or "", int(limit)]


def search_tracks(con: duckdb.DuckDBPyConnection, query: str, limit: int = 25) -> pd.DataFrame:
    return _run(con, search_tracks_sql(query, limit))


def track_label(row: pd.Series | dict) -> str:
    """'Title — Artists · from United States 2020-08 · 65 countries' for the picker."""
    origin = row.get("origin_country_name") or row.get("origin_country") or "?"
    when = row.get("origin_date")
    when_s = f" {pd.Timestamp(when):%Y-%m}" if when is not None and not pd.isna(when) else ""
    artists = row.get("artists") or "?"
    return f"{row['name']} — {artists} · from {origin}{when_s} · {row['countries_reached']} countries"


# ---------------------------------------------------------------------------------------- track view


def track_sql(track_id: str) -> Query:
    return f"SELECT {_TRACK_COLUMNS} FROM diffusion_tracks d WHERE d.track_id = ?", [track_id]


def track_countries_sql(track_id: str) -> Query:
    """Every country (and 'global') the track charted in, earliest first; censored rows included."""
    sql = """
        SELECT country, iso3, country_name, region, first_date, days_after_origin, first_top10_date,
               top10_days_after_origin, lead_vs_global_days, peak_position, days_on_chart, streams,
               censored, censor_reason
        FROM diffusion_first_seen
        WHERE track_id = ?
        ORDER BY (country = 'global') DESC, censored, first_date, streams DESC, country
    """
    return sql, [track_id]


def track_countries(con: duckdb.DuckDBPyConnection, track_id: str) -> pd.DataFrame:
    return _run(con, track_countries_sql(track_id))


def track_daily_sql(track_id: str) -> Query:
    """Countries (global excluded) with the track on their Top 200 / top 10, per chart day."""
    sql = """
        SELECT chart_date,
               count(*) FILTER (WHERE country <> 'global')                  AS charting,
               count(*) FILTER (WHERE country <> 'global' AND position <= 10) AS charting_top10
        FROM chart_entries
        WHERE chart = 'top200' AND track_id = ?
        GROUP BY chart_date
        ORDER BY chart_date
    """
    return sql, [track_id]


def track_daily(con: duckdb.DuckDBPyConnection, track_id: str) -> pd.DataFrame:
    return _run(con, track_daily_sql(track_id))


def spread_curve(countries: pd.DataFrame, daily: pd.DataFrame) -> pd.DataFrame:
    """Per date: cumulative countries reached (uncensored first appearances), cumulative countries
    reached in the top 10, and countries charting it that day (all countries, censored or not)."""
    c = countries[(countries["country"] != "global") & ~countries["censored"].astype(bool)]
    first = pd.to_datetime(c["first_date"]).value_counts()
    top10 = pd.to_datetime(c.loc[c["top10_days_after_origin"].notna(), "first_top10_date"]).value_counts()
    dates = pd.to_datetime(daily["chart_date"]) if not daily.empty else pd.Series(dtype="datetime64[ns]")
    idx = pd.DatetimeIndex(sorted(set(dates) | set(first.index) | set(top10.index)), name="date")
    out = pd.DataFrame(index=idx)
    out["reached"] = first.reindex(idx, fill_value=0).cumsum().astype(int)
    out["reached_top10"] = top10.reindex(idx, fill_value=0).cumsum().astype(int)
    d = daily.assign(date=dates).set_index("date") if not daily.empty else pd.DataFrame()
    out["charting"] = (d["charting"].reindex(idx, fill_value=0) if not d.empty else 0).astype(int)
    return out.reset_index()


def lag_map_figure(countries: pd.DataFrame, column: str = "days_after_origin", title: str = "") -> go.Figure:
    """Choropleth of days after the origin country (SEQUENTIAL); censored countries in grey.

    Small countries (Luxembourg, Singapore, Hong Kong, ...) get a centroid marker on the same scale.
    """
    df = countries[countries["iso3"].notna()]
    ok = df[df[column].notna()]
    grey = df[df[column].isna()]
    fig = go.Figure()
    hover = (
        "<b>%{customdata[0]}</b><br>first charted %{customdata[1]}<br>"
        "%{customdata[2]} days after origin<br>peak #%{customdata[3]}<extra></extra>"
    )

    is_top10 = column.startswith("top10")
    date_col = "first_top10_date" if is_top10 else "first_date"

    def custom(frame: pd.DataFrame, when: str) -> list[list[Any]]:
        rows = []
        for _, r in frame.iterrows():
            reason = r["censor_reason"]
            note = CENSOR_REASONS.get(reason, reason) if isinstance(reason, str) else ""
            if not note and is_top10 and pd.isna(r[column]):
                note = (
                    "never reached the top 10" if pd.isna(r["first_top10_date"]) else "top-10 date censored"
                )
            rows.append(
                [
                    r["country_name"],
                    "–" if pd.isna(r[when]) else f"{pd.Timestamp(r[when]):%Y-%m-%d}",
                    "–" if pd.isna(r[column]) else int(r[column]),
                    int(r["peak_position"]),
                    note,
                ]
            )
        return rows

    if not grey.empty:
        fig.add_trace(
            go.Choropleth(
                locations=grey["iso3"],
                z=[0] * len(grey),
                colorscale=[[0, CENSORED_COLOR], [1, CENSORED_COLOR]],
                showscale=False,
                customdata=custom(grey, "first_date"),
                hovertemplate="<b>%{customdata[0]}</b><br>first charted %{customdata[1]}"
                "<br>not counted: %{customdata[4]}<extra></extra>",
                name="Censored / not counted",
                showlegend=True,
                **_DATA_LINE,
            )
        )
    if not ok.empty:
        fig.add_trace(
            go.Choropleth(
                locations=ok["iso3"],
                z=ok[column],
                coloraxis="coloraxis",
                customdata=custom(ok, date_col),
                hovertemplate=hover,
                name="Days after origin",
                **_DATA_LINE,
            )
        )
        small = ok[ok["country"].isin(SMALL_COUNTRIES)]
        if not small.empty:
            fig.add_trace(
                go.Scattergeo(
                    locations=small["iso3"],
                    marker=dict(color=small[column], coloraxis="coloraxis", size=8, line_width=0.5),
                    customdata=custom(small, date_col),
                    hovertemplate=hover,
                    showlegend=False,
                    name="Small countries",
                )
            )
    zmax = max(1, float(ok[column].max())) if not ok.empty else 1
    fig.update_layout(
        title=title,
        coloraxis=dict(
            colorscale=theme.SEQUENTIAL_SCALE, cmin=0, cmax=zmax, colorbar=dict(title="Days", thickness=12)
        ),
        geo=_GEO,
        height=480,
    )
    return fig


def spread_figure(curve: pd.DataFrame, origin_date: Any = None, title: str = "") -> go.Figure:
    fig = go.Figure()
    series = [
        ("reached", "Countries reached (cumulative)", theme.CATEGORICAL[0]),
        ("reached_top10", "Countries reached top 10 (cumulative)", theme.CATEGORICAL[1]),
        ("charting", "Countries charting that day", theme.CATEGORICAL[2]),
    ]
    for col, name, color in series:
        fig.add_trace(
            go.Scatter(
                x=curve["date"],
                y=curve[col],
                name=name,
                mode="lines",
                line=dict(color=color, width=2, shape="hv"),
                hovertemplate=f"%{{x|%Y-%m-%d}}<br>{name}: %{{y}}<extra></extra>",
            )
        )
    if origin_date is not None and not pd.isna(origin_date):
        fig.add_vline(x=pd.Timestamp(origin_date), line_dash="dot", line_color=theme.AXIS)
    fig.update_layout(title=title, xaxis_title=None, yaxis_title="Countries", hovermode="x unified")
    fig.update_yaxes(rangemode="tozero")
    return fig


# ------------------------------------------------------------------------------------------- leaders


@dataclass(frozen=True)
class HitFilter:
    """Which tracks count as "global hits" for the leader analysis."""

    global_top: int = 50  # reached the Global Top N ...
    min_countries: int = 30  # ... or charted (uncensored) in at least this many countries
    min_days_to_half: int = 0  # 7 = only hits that spread gradually (not same-day worldwide debuts)
    max_days_to_half: int | None = None  # 365 = drop catalogue revivals that took years


def _hits_cte(f: HitFilter) -> tuple[str, list[Any]]:
    sql = """
        hits AS (
            SELECT * FROM diffusion_tracks
            WHERE (global_peak <= ? OR countries_reached >= ?)
              AND days_to_half >= ?
              AND (CAST(? AS INTEGER) IS NULL OR days_to_half <= CAST(? AS INTEGER))
        )
    """
    return sql, [f.global_top, f.min_countries, f.min_days_to_half, f.max_days_to_half, f.max_days_to_half]


def leaders_sql(f: HitFilter) -> Query:
    """Per country: how often it charts a global hit first, and its lead time vs the Global Top 200.

    * hits_observable  global hits that first charted after the country's ``observed_from`` date
    * hits_charted     of those, how many it charted (uncensored first appearance)
    * n_first          hits it charted on the origin day (ties count for every tied country)
    * n_sole_first     hits it was the only country to chart on the origin day
    * leader_score     n_first / hits_observable
    * median_lead_days median of (global first date - country first date); > 0 = ahead of Global
    * pct_before_global share of charted hits (with an uncensored global date) it charted before Global
    * median_days_after_origin  median lag behind the origin country
    """
    hits, params = _hits_cte(f)
    sql = f"""
        WITH {hits},
        obs AS (
            SELECT cv.country, count(h.track_id) AS hits_observable
            FROM diffusion_coverage cv
            LEFT JOIN hits h ON h.track_origin_date >= cv.observed_from
            WHERE cv.country <> 'global'
            GROUP BY cv.country
        ),
        r AS (
            SELECT f.*, h.n_origin_ties
            FROM diffusion_first_seen f
            JOIN hits h USING (track_id)
            WHERE f.country <> 'global' AND f.days_after_origin IS NOT NULL
        ),
        agg AS (
            SELECT country,
                   count(*)                                                        AS hits_charted,
                   count(*) FILTER (WHERE days_after_origin = 0)                   AS n_first,
                   count(*) FILTER (WHERE days_after_origin = 0 AND n_origin_ties = 1) AS n_sole_first,
                   median(lead_vs_global_days)                                     AS median_lead_days,
                   quantile_cont(lead_vs_global_days, 0.25)                        AS lead_p25,
                   quantile_cont(lead_vs_global_days, 0.75)                        AS lead_p75,
                   count(*) FILTER (WHERE lead_vs_global_days > 0)
                       / nullif(count(lead_vs_global_days), 0)                     AS pct_before_global,
                   median(days_after_origin)                                       AS median_days_after_origin
            FROM r
            GROUP BY country
        )
        SELECT o.country, c.iso3, coalesce(c.name, o.country) AS country_name, c.region,
               CAST(o.hits_observable AS INTEGER)                  AS hits_observable,
               CAST(coalesce(a.hits_charted, 0) AS INTEGER)        AS hits_charted,
               CAST(coalesce(a.n_first, 0) AS INTEGER)             AS n_first,
               CAST(coalesce(a.n_sole_first, 0) AS INTEGER)        AS n_sole_first,
               coalesce(a.n_first, 0) / nullif(o.hits_observable, 0) AS leader_score,
               a.median_lead_days, a.lead_p25, a.lead_p75, a.pct_before_global, a.median_days_after_origin
        FROM obs o
        LEFT JOIN agg a USING (country)
        LEFT JOIN countries c ON c.iso2 = o.country
        ORDER BY leader_score DESC NULLS LAST, n_sole_first DESC, o.country
    """
    return sql, params


def leaders(con: duckdb.DuckDBPyConnection, f: HitFilter) -> pd.DataFrame:
    return _run(con, leaders_sql(f))


def hits_count_sql(f: HitFilter) -> Query:
    hits, params = _hits_cte(f)
    return f"WITH {hits} SELECT count(*) AS n FROM hits", params


def lead_distribution_sql(f: HitFilter, countries: list[str]) -> Query:
    """Per (country, hit): lead vs Global (days) and lag behind the origin, for the given countries."""
    hits, params = _hits_cte(f)
    marks = ", ".join("?" for _ in countries) or "NULL"
    sql = f"""
        WITH {hits}
        SELECT f.country, f.country_name, f.track_id, h.name, h.artists,
               f.lead_vs_global_days, f.days_after_origin
        FROM diffusion_first_seen f
        JOIN hits h USING (track_id)
        WHERE f.country IN ({marks}) AND f.days_after_origin IS NOT NULL
        ORDER BY f.country, f.lead_vs_global_days
    """
    return sql, [*params, *countries]


def leader_bar_figure(df: pd.DataFrame, top: int = 20, title: str = "") -> go.Figure:
    d = df.head(top).iloc[::-1]
    fig = go.Figure(
        go.Bar(
            x=d["leader_score"],
            y=d["country_name"],
            orientation="h",
            marker_color=theme.CATEGORICAL[0],
            customdata=d[["n_first", "hits_observable", "n_sole_first", "median_lead_days"]].to_numpy(),
            hovertemplate="<b>%{y}</b><br>first on %{customdata[0]} of %{customdata[1]} hits (%{x:.0%})"
            "<br>alone first: %{customdata[2]}"
            "<br>median lead vs Global: %{customdata[3]} days<extra></extra>",
        )
    )
    fig.update_layout(title=title, xaxis_tickformat=".0%", height=max(320, 24 * len(d) + 80))
    return fig


def leader_map_figure(df: pd.DataFrame, metric: str, title: str = "") -> go.Figure:
    """``leader_score`` -> SEQUENTIAL; ``median_lead_days`` -> DIVERGING centred on 0 (ahead vs behind)."""
    d = df[df["iso3"].notna() & df[metric].notna()]
    if metric == "median_lead_days":
        lim = max(1.0, float(d[metric].abs().max())) if not d.empty else 1.0
        axis = dict(colorscale=theme.DIVERGING_SCALE, cmin=-lim, cmax=lim)
        fmt, label = "%{z:.1f} days ahead of Global", "Days ahead"
    else:
        axis = dict(colorscale=theme.SEQUENTIAL_SCALE, cmin=0)
        fmt, label = "%{z:.0%}", "Charted first"
    fig = go.Figure(
        go.Choropleth(
            locations=d["iso3"],
            z=d[metric],
            coloraxis="coloraxis",
            text=d["country_name"],
            customdata=d[["n_first", "hits_charted"]].to_numpy(),
            hovertemplate=f"<b>%{{text}}</b><br>{fmt}<br>first on %{{customdata[0]}} of "
            "%{customdata[1]} hits charted<extra></extra>",
            **_DATA_LINE,
        )
    )
    fig.update_layout(
        title=title,
        coloraxis=dict(**axis, colorbar=dict(title=label, thickness=12)),
        geo=_GEO,
        height=440,
    )
    return fig


def lead_box_figure(dist: pd.DataFrame, order: list[str], clip: int = 60, title: str = "") -> go.Figure:
    """Horizontal box per country of lead vs Global (days), one hue, ordered like the bar chart."""
    fig = go.Figure()
    for name in order[::-1]:
        d = dist[dist["country_name"] == name]
        fig.add_trace(
            go.Box(
                x=d["lead_vs_global_days"],
                name=name,
                orientation="h",
                marker_color=theme.CATEGORICAL[0],
                line_width=1.5,
                boxpoints=False,
                showlegend=False,
                hovertemplate=f"<b>{name}</b><br>%{{x}} days<extra></extra>",
            )
        )
    fig.add_vline(x=0, line_color=theme.AXIS)
    fig.update_layout(
        title=title,
        xaxis=dict(title="Days ahead of the Global Top 200 (< 0 = behind)", range=[-clip, clip]),
        height=max(320, 24 * len(order) + 100),
    )
    return fig


# ------------------------------------------------------------------------------------ traveling hits

SORTS = {
    "most": ("Most countries reached", "countries_reached DESC, days_to_half, origin_date"),
    "fastest": ("Fastest to 50% of countries", "days_to_half, countries_reached DESC, origin_date"),
    "slowest": ("Slowest burn (longest to 50%)", "days_to_half DESC, countries_reached DESC, origin_date"),
}


def traveling_sql(
    sort: str = "most",
    min_countries: int = 30,
    exclude_simultaneous: bool = True,
    exclude_revivals: bool = True,
    origin: str | None = None,
    limit: int = 100,
) -> Query:
    """Top traveling hits. ``exclude_simultaneous`` drops same-day worldwide debuts (50% on day 0);
    ``exclude_revivals`` drops catalogue songs that took over a year to reach half their countries."""
    order = SORTS[sort][1]
    sql = f"""
        SELECT track_id, name, artists, origin_country_name, origin_date, countries_reached,
               countries_charted, n_origin_ties, days_to_half, days_to_all, global_peak, origin_lead_days,
               days_observed
        FROM diffusion_tracks
        WHERE countries_reached >= ?
          AND (NOT ? OR days_to_half > 0)
          AND (NOT ? OR days_to_half <= 365)
          AND (CAST(? AS VARCHAR) IS NULL OR origin_country = ?)
        ORDER BY {order}, track_id
        LIMIT ?
    """
    return sql, [int(min_countries), exclude_simultaneous, exclude_revivals, origin, origin, int(limit)]


def traveling(con: duckdb.DuckDBPyConnection, **kwargs: Any) -> pd.DataFrame:
    return _run(con, traveling_sql(**kwargs))


# ----------------------------------------------------------------------------------------- coverage

COVERAGE_SQL = """
SELECT country, country_name, data_start, observed_from, data_end, chart_days, n_gaps, missing_days
FROM diffusion_coverage
ORDER BY (country = 'global') DESC, data_start DESC, missing_days DESC, country
"""

CENSOR_SUMMARY_SQL = """
SELECT coalesce(censor_reason, 'counted') AS status, count(*) AS track_country_pairs,
       count(DISTINCT track_id) AS tracks
FROM diffusion_first_seen
WHERE country <> 'global'
GROUP BY ALL
ORDER BY track_country_pairs DESC
"""

ELIGIBILITY_SQL = """
SELECT count(DISTINCT track_id)                                AS tracks,
       count(DISTINCT track_id) FILTER (WHERE track_eligible)  AS eligible,
       min(track_origin_date)                                  AS data_start
FROM diffusion_first_seen
"""


def countries_sql() -> Query:
    """Origin countries that have at least one observable track, for the traveling-hits filter."""
    sql = """
        SELECT origin_country, any_value(origin_country_name) AS name, count(*) AS tracks
        FROM diffusion_tracks GROUP BY origin_country ORDER BY tracks DESC
    """
    return sql, []
