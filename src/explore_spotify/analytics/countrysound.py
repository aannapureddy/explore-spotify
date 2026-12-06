"""Sound of a Country (page 21): stream-weighted audio-feature profiles of every country's Top 200.

Reads the public marts ``countrysound_monthly`` and ``countrysound_keymode``
(``sql/marts/21_countrysound__monthly.sql``). Every mean is weighted by streams; when months, countries
or regions are combined, each mean is re-weighted by its stream base (``feat_streams``, or
``tempo_streams`` for tempo) so the result equals the mean over the underlying streams.

Query functions take a DuckDB connection and return pandas DataFrames. Figure builders are pure
(DataFrame in, Plotly figure out) so they are unit-testable without Streamlit. Feature names are only
ever taken from :data:`FEATURES` before being interpolated into SQL.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import duckdb
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from explore_spotify.viz import theme

MIN_COVERAGE = 0.30  # below this share of streams with features a country/month is hidden or flagged
GLOBAL = "global"
GLOBAL_LABEL = "Global chart"
ALL_YEARS = "All years"


@dataclass(frozen=True)
class Feature:
    label: str
    fmt: str  # Plotly / Python format spec for values
    base: str = "feat_streams"  # stream base the mean is weighted by
    unit: str = ""


FEATURES: dict[str, Feature] = {
    "valence": Feature("Valence (positivity)", ".3f"),
    "energy": Feature("Energy", ".3f"),
    "danceability": Feature("Danceability", ".3f"),
    "acousticness": Feature("Acousticness", ".3f"),
    "speechiness": Feature("Speechiness", ".3f"),
    "tempo": Feature("Tempo", ".1f", base="tempo_streams", unit=" BPM"),
    "loudness": Feature("Loudness", ".2f", unit=" dB"),
    "major_share": Feature("Major-mode share", ".1%"),
}
TREND_FEATURES = ["valence", "energy", "danceability", "tempo", "acousticness", "major_share"]

# Pitch classes (0 = C) and the circle of fifths. Minor keys sit on the angle of their relative major
# (A minor with C major), as on a printed circle of fifths.
PITCH = ["C", "C♯/D♭", "D", "E♭", "E", "F", "F♯/G♭", "G", "A♭", "A", "B♭", "B"]
FIFTHS = [0, 7, 2, 9, 4, 11, 6, 1, 8, 3, 10, 5]  # C G D A E B F# Db Ab Eb Bb F
MODE_COLORS = {"Major": theme.CATEGORICAL[0], "Minor": theme.CATEGORICAL[1]}


def flabel(feature: str) -> str:
    return FEATURES[feature].label if feature in FEATURES else feature


def _check(features: Sequence[str]) -> list[str]:
    bad = [f for f in features if f not in FEATURES]
    if bad:
        raise ValueError(f"unknown feature(s): {bad}")
    return list(features)


def _weighted_cols() -> str:
    """SELECT list that re-weights every per-month mean by its stream base."""
    cols = [
        "CAST(sum(total_streams) AS BIGINT) AS total_streams",
        "CAST(sum(feat_streams) AS BIGINT) AS feat_streams",
        "sum(feat_streams) / nullif(sum(total_streams), 0) AS coverage",
        "CAST(count(DISTINCT month) AS INTEGER) AS months",
    ]
    for f, spec in FEATURES.items():
        cols.append(
            f"sum({f} * {spec.base}) / nullif(sum({spec.base}) FILTER (WHERE {f} IS NOT NULL), 0) AS {f}"
        )
    return ",\n       ".join(cols)


def period_bounds(year: int | str) -> tuple[date, date]:
    """[start, end) months of a year, or of the whole dataset for :data:`ALL_YEARS`."""
    if year == ALL_YEARS:
        return date(1900, 1, 1), date(2100, 1, 1)
    y = int(year)
    return date(y, 1, 1), date(y + 1, 1, 1)


# ------------------------------------------------------------------------------------------ queries
YEARS_SQL = "SELECT DISTINCT CAST(year(month) AS INTEGER) AS year FROM countrysound_monthly ORDER BY 1"

COUNTRIES_SQL = """
SELECT country, any_value(country_name) AS country_name, sum(total_streams) AS streams
FROM countrysound_monthly GROUP BY country ORDER BY (country = 'global') DESC, country_name
"""

PERIOD_SQL = f"""
SELECT country, any_value(iso3) AS iso3, any_value(country_name) AS country_name,
       any_value(region) AS region, any_value(lat) AS lat, any_value(lon) AS lon,
       {_weighted_cols()}
FROM countrysound_monthly
WHERE month >= ? AND month < ?
GROUP BY country
ORDER BY country
"""

COUNTRY_MONTHLY_SQL = "SELECT * FROM countrysound_monthly WHERE country = ? ORDER BY month"

REGION_MONTHLY_SQL = f"""
SELECT * FROM (
    SELECT region, month,
           {_weighted_cols()}
    FROM countrysound_monthly
    WHERE country <> 'global'
    GROUP BY region, month
    UNION ALL
    SELECT '{GLOBAL_LABEL}' AS region, month,
           {_weighted_cols()}
    FROM countrysound_monthly
    WHERE country = 'global'
    GROUP BY month
) ORDER BY region, month
"""

KEYMODE_SQL = """
SELECT country, "key", "mode", sum(streams) AS streams
FROM countrysound_keymode
WHERE country IN (?, 'global') AND year >= ? AND year < ?
GROUP BY ALL
"""


def years(con: duckdb.DuckDBPyConnection) -> list[int]:
    return [int(y) for (y,) in con.execute(YEARS_SQL).fetchall()]


def period_profiles(con: duckdb.DuckDBPyConnection, year: int | str = ALL_YEARS) -> pd.DataFrame:
    """One row per country (incl. 'global') with stream-weighted means and coverage over the period."""
    lo, hi = period_bounds(year)
    return flag_coverage(con.execute(PERIOD_SQL, [lo, hi]).df())


def country_monthly(con: duckdb.DuckDBPyConnection, country: str = GLOBAL) -> pd.DataFrame:
    return flag_coverage(con.execute(COUNTRY_MONTHLY_SQL, [country]).df())


def region_monthly(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Monthly stream-weighted means per region (countries pooled) plus the Global chart: ≤ 8 series."""
    return flag_coverage(con.execute(REGION_MONTHLY_SQL).df())


def keymode_shares(
    con: duckdb.DuckDBPyConnection, country: str, year: int | str = ALL_YEARS, name: str | None = None
) -> pd.DataFrame:
    lo, hi = period_bounds(year)
    df = con.execute(KEYMODE_SQL, [country, lo.year, hi.year]).df()
    return keymode_table(df, country, name)


# ----------------------------------------------------------------------------------- pure helpers
def flag_coverage(df: pd.DataFrame, min_coverage: float = MIN_COVERAGE) -> pd.DataFrame:
    """Add ``low_coverage`` (coverage below the threshold, or no features at all)."""
    df = df.copy()
    if "coverage" in df:
        df["low_coverage"] = df["coverage"].fillna(0) < min_coverage
    return df


def mask_low_coverage(df: pd.DataFrame, features: Sequence[str] | None = None) -> pd.DataFrame:
    """Blank the feature values of low-coverage rows (they are hidden from charts, kept in tables)."""
    df = df.copy()
    cols = [f for f in (features or FEATURES) if f in df]
    if "low_coverage" in df:
        df.loc[df["low_coverage"], cols] = np.nan
    return df


def add_vs_global(profiles: pd.DataFrame) -> pd.DataFrame:
    """Add ``<feature>_vs_global`` = country value minus the Global chart's value for the same period."""
    df = profiles.copy()
    glob = df.loc[df["country"] == GLOBAL]
    for f in FEATURES:
        ref = glob[f].iloc[0] if not glob.empty else np.nan
        df[f"{f}_vs_global"] = df[f] - ref
    return df


def rolling(df: pd.DataFrame, features: Sequence[str], window: int, by: str | None = None) -> pd.DataFrame:
    """Centred rolling mean (``<feature>_roll``) of monthly values; low-coverage months are skipped."""
    df = mask_low_coverage(df.sort_values([c for c in (by, "month") if c]), features)
    min_periods = max(1, window // 2)
    for f in _check(features):
        if by:
            df[f"{f}_roll"] = df.groupby(by)[f].transform(
                lambda s: s.rolling(window, center=True, min_periods=min_periods).mean()
            )
        else:
            df[f"{f}_roll"] = df[f].rolling(window, center=True, min_periods=min_periods).mean()
    return df


def trend_summary(monthly: pd.DataFrame, features: Sequence[str] = TREND_FEATURES) -> pd.DataFrame:
    """Per feature: first / last full-coverage year means and the linear trend per year (OLS on months)."""
    df = mask_low_coverage(monthly, features)
    df["year"] = pd.to_datetime(df["month"]).dt.year
    rows = []
    for f in _check(features):
        d = df.dropna(subset=[f])
        if d.empty:
            continue
        w = d[FEATURES[f].base].astype(float)
        by_year = (d[f] * w).groupby(d["year"]).sum() / w.groupby(d["year"]).sum()
        t = (pd.to_datetime(d["month"]) - pd.Timestamp("2000-01-01")).dt.days / 365.25
        slope = float(np.polyfit(t, d[f], 1)[0]) if len(d) >= 3 else np.nan
        rows.append(
            dict(
                feature=f,
                label=flabel(f),
                first_year=int(by_year.index[0]),
                first=float(by_year.iloc[0]),
                last_year=int(by_year.index[-1]),
                last=float(by_year.iloc[-1]),
                change=float(by_year.iloc[-1] - by_year.iloc[0]),
                slope_per_year=slope,
            )
        )
    return pd.DataFrame(rows)


def keymode_table(df: pd.DataFrame, country: str, name: str | None = None) -> pd.DataFrame:
    """24 key×mode rows per side (the country, then the Global chart) with stream shares, in
    circle-of-fifths order. ``side`` is the display name (``name`` or the iso2 code)."""
    sides = [country] if country == GLOBAL else [country, GLOBAL]
    grid = pd.MultiIndex.from_product([sides, range(12), [1, 0]], names=["country", "key", "mode"])
    s = df.groupby(["country", "key", "mode"])["streams"].sum().reindex(grid, fill_value=0)
    out = s.reset_index()
    out["streams"] = out["streams"].astype(float)
    totals = out.groupby("country")["streams"].transform("sum")
    out["share"] = (out["streams"] / totals.where(totals > 0)).fillna(0.0)
    out["mode_name"] = np.where(out["mode"] == 1, "Major", "Minor")
    out["key_name"] = [
        PITCH[k] + ("" if m == 1 else "m") for k, m in zip(out["key"], out["mode"], strict=True)
    ]
    # Angle = position on the circle of fifths of the major key (minor: of its relative major, +3 semitones).
    major_of = [(k if m == 1 else (k + 3) % 12) for k, m in zip(out["key"], out["mode"], strict=True)]
    out["fifths_pos"] = [FIFTHS.index(k) for k in major_of]
    out["theta"] = [_fifths_label(FIFTHS[p]) for p in out["fifths_pos"]]
    out["side"] = np.where(out["country"] == GLOBAL, GLOBAL_LABEL, name or country)
    out["side_order"] = (out["country"] == GLOBAL).astype(int)
    out = out.sort_values(["side_order", "fifths_pos", "mode"], ascending=[True, True, False])
    return out.drop(columns="side_order").reset_index(drop=True)


def _fifths_label(major_key: int) -> str:
    return f"{PITCH[major_key]} / {PITCH[(major_key + 9) % 12]}m"


def radar_frame(profiles: pd.DataFrame, country: str, features: Sequence[str]) -> pd.DataFrame:
    """Long frame (side, feature, value, scaled) for a country vs the Global chart.

    ``scaled`` min-max scales each feature over all countries with enough coverage in the period, so
    0 = the lowest country and 1 = the highest; raw values stay available for hover.
    """
    _check(features)
    ok = profiles.loc[~profiles["low_coverage"]] if "low_coverage" in profiles else profiles
    rows = []
    for cc, side in ((country, None), (GLOBAL, GLOBAL_LABEL)):
        r = profiles.loc[profiles["country"] == cc]
        if r.empty:
            continue
        r = r.iloc[0]
        for f in features:
            lo, hi = ok[f].min(), ok[f].max()
            v = r[f]
            scaled = (v - lo) / (hi - lo) if pd.notna(v) and pd.notna(lo) and hi > lo else 0.5
            rows.append(
                dict(
                    side=side or r["country_name"],
                    feature=f,
                    label=flabel(f),
                    value=v,
                    scaled=float(np.clip(scaled, 0, 1)) if pd.notna(v) else np.nan,
                )
            )
    return pd.DataFrame(rows)


def ranking_table(profiles: pd.DataFrame, include_low: bool = False) -> pd.DataFrame:
    """Countries (no global) with each feature and its rank (1 = highest); low coverage only if asked."""
    df = profiles.loc[profiles["country"] != GLOBAL].copy()
    if not include_low:
        df = df.loc[~df["low_coverage"]]
    for f in FEATURES:
        df[f"{f}_rank"] = df[f].rank(ascending=False, method="min").astype("Int64")
    cols = ["country_name", "region", "coverage"]
    for f in FEATURES:
        cols += [f, f"{f}_rank"]
    return df[cols + ["total_streams", "low_coverage"]].sort_values("country_name").reset_index(drop=True)


# ------------------------------------------------------------------------------------------ figures
def map_figure(
    profiles: pd.DataFrame,
    feature: str,
    *,
    vs_global: bool = False,
    show_low: bool = False,
    title: str = "",
) -> go.Figure:
    """Choropleth of one feature. Sequential scale, or diverging around 0 for ``vs_global``.

    Low-coverage countries are drawn grey (hidden) by default; with ``show_low`` they are coloured and
    flagged with an ✕ marker at their centroid (Plotly choropleths cannot hatch).
    """
    _check([feature])
    spec = FEATURES[feature]
    col = f"{feature}_vs_global" if vs_global else feature
    df = profiles.loc[profiles["iso3"].notna()].copy()
    if vs_global and col not in df:
        df = add_vs_global(profiles).loc[lambda d: d["iso3"].notna()]
    shown = df if show_low else df.loc[~df["low_coverage"]]
    hidden = df.loc[df["low_coverage"]] if not show_low else df.iloc[0:0]
    fmt = spec.fmt
    hover = (
        "<b>%{customdata[0]}</b><br>"
        + f"{spec.label}: %{{customdata[1]:{fmt}}}{spec.unit}<br>"
        + f"vs global: %{{customdata[2]:+{fmt}}}{spec.unit}<br>"
        + "coverage: %{customdata[3]:.0%}<extra></extra>"
    )
    vs_col = f"{feature}_vs_global"
    if vs_col not in shown:
        ref = profiles.loc[profiles["country"] == GLOBAL, feature]
        shown = shown.assign(**{vs_col: shown[feature] - (ref.iloc[0] if not ref.empty else np.nan)})
    custom = shown[["country_name", feature, vs_col, "coverage"]].to_numpy()

    fig = go.Figure()
    if vs_global:
        m = float(np.nanmax(np.abs(shown[col]))) if shown[col].notna().any() else 1.0
        scale = dict(colorscale=theme.DIVERGING_SCALE, zmid=0, zmin=-m, zmax=m)
        cb_title = "vs global"
    else:
        scale = dict(colorscale=theme.SEQUENTIAL_SCALE)
        cb_title = spec.label.split(" (")[0]
    fig.add_trace(
        go.Choropleth(
            locations=shown["iso3"],
            z=shown[col],
            customdata=custom,
            hovertemplate=hover,
            marker_line_width=0.4,
            marker_line_color="white",
            colorbar=dict(title=cb_title, thickness=12, len=0.7, tickformat=fmt),
            name=spec.label,
            **scale,
        )
    )
    if not hidden.empty:
        fig.add_trace(
            go.Choropleth(
                locations=hidden["iso3"],
                z=[0] * len(hidden),
                colorscale=[[0, theme.GRID], [1, theme.GRID]],
                showscale=False,
                customdata=hidden[["country_name", "coverage"]].to_numpy(),
                hovertemplate=(
                    "<b>%{customdata[0]}</b><br>hidden: only %{customdata[1]:.0%} of streams have "
                    "features<extra></extra>"
                ),
                marker_line_width=0.4,
                marker_line_color="white",
                name="Low coverage",
            )
        )
    flagged = shown.loc[shown["low_coverage"]] if show_low else shown.iloc[0:0]
    if not flagged.empty and {"lat", "lon"} <= set(flagged.columns):
        fig.add_trace(
            go.Scattergeo(
                lat=flagged["lat"],
                lon=flagged["lon"],
                mode="markers",
                marker=dict(symbol="x-thin", size=9, line=dict(width=2, color=theme.INK)),
                name=f"Coverage < {MIN_COVERAGE:.0%}",
                customdata=flagged[["country_name", "coverage"]].to_numpy(),
                hovertemplate="<b>%{customdata[0]}</b><br>low coverage: %{customdata[1]:.0%}<extra></extra>",
            )
        )
    fig.update_layout(title=title, height=520, showlegend=not flagged.empty)
    fig.update_geos(showcountries=False, showland=True, landcolor="#f6f6f6", lataxis_range=[-58, 85])
    return fig


def trends_figure(monthly: pd.DataFrame, features: Sequence[str], window: int, title: str = "") -> go.Figure:
    """Small multiples, one feature per panel: monthly values (thin, light) + centred rolling mean."""
    features = _check(features)
    df = rolling(monthly, features, window)
    n = len(features) + 1  # + coverage panel
    cols = 2 if n > 1 else 1
    rows = int(np.ceil(n / cols))
    titles = [flabel(f) for f in features] + ["Coverage (share of streams with features)"]
    fig = make_subplots(rows=rows, cols=cols, subplot_titles=titles, shared_xaxes=True, vertical_spacing=0.09)
    raw_color, roll_color = theme.SEQUENTIAL[3], theme.CATEGORICAL[0]
    for i, f in enumerate(features):
        r, c = i // cols + 1, i % cols + 1
        spec = FEATURES[f]
        fig.add_trace(
            go.Scatter(
                x=df["month"],
                y=df[f],
                mode="lines",
                line=dict(width=1, color=raw_color),
                name="Monthly",
                legendgroup="raw",
                showlegend=i == 0,
                hovertemplate=f"%{{x|%b %Y}}<br>{spec.label}: %{{y:{spec.fmt}}}{spec.unit}<extra></extra>",
            ),
            row=r,
            col=c,
        )
        fig.add_trace(
            go.Scatter(
                x=df["month"],
                y=df[f"{f}_roll"],
                mode="lines",
                line=dict(width=2, color=roll_color),
                name=f"{window}-month rolling mean",
                legendgroup="roll",
                showlegend=i == 0,
                hovertemplate=f"%{{x|%b %Y}}<br>rolling: %{{y:{spec.fmt}}}{spec.unit}<extra></extra>",
            ),
            row=r,
            col=c,
        )
        if f == "major_share":
            fig.update_yaxes(tickformat=".0%", row=r, col=c)
    r, c = (n - 1) // cols + 1, (n - 1) % cols + 1
    fig.add_trace(
        go.Scatter(
            x=monthly["month"],
            y=monthly["coverage"],
            mode="lines",
            line=dict(width=2, color=theme.INK_SECONDARY),
            name="Coverage",
            showlegend=False,
            hovertemplate="%{x|%b %Y}<br>coverage: %{y:.0%}<extra></extra>",
        ),
        row=r,
        col=c,
    )
    fig.add_hline(y=MIN_COVERAGE, line=dict(color=theme.STATUS["serious"], width=1, dash="dot"), row=r, col=c)
    fig.update_yaxes(tickformat=".0%", rangemode="tozero", row=r, col=c)
    fig.update_layout(title=title, height=230 * rows + 110, hovermode="x unified")
    return fig


def region_figure(regions: pd.DataFrame, feature: str, window: int, title: str = "") -> go.Figure:
    """One line per region (+ Global chart), rolling mean of a feature; low-coverage months are gaps."""
    _check([feature])
    spec = FEATURES[feature]
    df = rolling(regions, [feature], window, by="region")
    order = (
        regions.groupby("region")["total_streams"].sum().sort_values(ascending=False).index.tolist()
    )  # stable colour order: by total streams, independent of the selected feature
    colors = theme.color_map(order)
    fig = go.Figure()
    for reg in order:
        d = df.loc[df["region"] == reg]
        fig.add_trace(
            go.Scatter(
                x=d["month"],
                y=d[f"{feature}_roll"],
                mode="lines",
                name=reg,
                line=dict(width=2.5 if reg == GLOBAL_LABEL else 2, color=colors[reg],
                          dash="dash" if reg == GLOBAL_LABEL else "solid"),
                customdata=d[["coverage"]].to_numpy(),
                hovertemplate=(
                    f"<b>{reg}</b> · %{{x|%b %Y}}<br>{spec.label}: %{{y:{spec.fmt}}}{spec.unit}"
                    "<br>coverage: %{customdata[0]:.0%}<extra></extra>"
                ),
            )
        )  # fmt: skip
    fig.update_layout(title=title, height=440, yaxis_title=spec.label, hovermode="closest")
    if feature == "major_share":
        fig.update_yaxes(tickformat=".0%")
    return fig


def keymode_figure(keys: pd.DataFrame, title: str = "") -> go.Figure:
    """Circle-of-fifths polar bars: stream share per key, major and minor stacked (two hues), one polar
    per side (selected country | Global chart) on a shared radial range."""
    sides = list(dict.fromkeys(keys["side"]))
    fig = make_subplots(
        rows=1, cols=len(sides), specs=[[{"type": "polar"}] * len(sides)], subplot_titles=sides
    )
    theta_order = [_fifths_label(k) for k in FIFTHS]
    rmax = keys.groupby(["side", "theta"])["share"].sum().max() if not keys.empty else 0.1
    for i, side in enumerate(sides):
        d = keys.loc[keys["side"] == side]
        for mode_name in ("Major", "Minor"):
            m = d.loc[d["mode_name"] == mode_name]
            fig.add_trace(
                go.Barpolar(
                    r=m["share"],
                    theta=m["theta"],
                    name=mode_name,
                    legendgroup=mode_name,
                    showlegend=i == 0,
                    marker=dict(color=MODE_COLORS[mode_name], line=dict(color="white", width=0.5)),
                    customdata=m[["key_name", "streams"]].to_numpy(),
                    hovertemplate=(
                        f"<b>{side}</b><br>%{{customdata[0]}} ({mode_name.lower()}): %{{r:.1%}} of streams"
                        "<extra></extra>"
                    ),
                ),
                row=1,
                col=i + 1,
            )
    polar = dict(
        angularaxis=dict(direction="clockwise", rotation=90, categoryorder="array", categoryarray=theta_order,
                         tickfont=dict(size=10)),
        radialaxis=dict(range=[0, rmax * 1.05], tickformat=".0%", tickfont=dict(size=9), angle=90,
                        gridcolor=theme.GRID),
        bgcolor="rgba(0,0,0,0)",
    )  # fmt: skip
    fig.update_layout(
        title=title,
        barmode="stack",
        height=480,
        **{f"polar{'' if i == 0 else i + 1}": polar for i in range(len(sides))},
    )
    fig.update_annotations(yshift=24)
    return fig


def radar_figure(radar: pd.DataFrame, title: str = "") -> go.Figure:
    """Country vs Global chart on min-max scaled axes (2 hues); hover shows raw values."""
    fig = go.Figure()
    colors = [theme.CATEGORICAL[0], theme.CATEGORICAL[1]]
    for i, side in enumerate(dict.fromkeys(radar["side"])):
        d = radar.loc[radar["side"] == side]
        raw = [
            f"{v:{FEATURES[f].fmt}}{FEATURES[f].unit}" if pd.notna(v) else "–"
            for f, v in zip(d["feature"], d["value"], strict=True)
        ]
        fig.add_trace(
            go.Scatterpolar(
                r=[*d["scaled"], d["scaled"].iloc[0]],
                theta=[*d["label"], d["label"].iloc[0]],
                customdata=[*raw, raw[0]],
                name=side,
                mode="lines+markers",
                line=dict(color=colors[i % 2], width=2),
                marker=dict(size=5),
                fill="toself",
                opacity=0.85,
                hovertemplate=f"<b>{side}</b><br>%{{theta}}: %{{customdata}}<extra></extra>",
            )
        )
    fig.update_layout(
        title=title,
        height=480,
        polar=dict(
            radialaxis=dict(range=[0, 1], showticklabels=False, gridcolor=theme.GRID),
            angularaxis=dict(tickfont=dict(size=11)),
            bgcolor="rgba(0,0,0,0)",
        ),
    )
    return fig


def coverage_figure(profiles: pd.DataFrame, highlight: str | None = None, title: str = "") -> go.Figure:
    """Horizontal bars: share of Top 200 streams with features per country; < 30% bars are grey."""
    df = profiles.sort_values("coverage")
    colors = [
        theme.OTHER_COLOR if low else (theme.CATEGORICAL[1] if c == highlight else theme.CATEGORICAL[0])
        for c, low in zip(df["country"], df["low_coverage"], strict=True)
    ]
    fig = go.Figure(
        go.Bar(
            x=df["coverage"],
            y=df["country_name"],
            orientation="h",
            marker_color=colors,
            customdata=df[["feat_streams", "total_streams"]].to_numpy(),
            hovertemplate=(
                "<b>%{y}</b><br>coverage %{x:.1%}<br>%{customdata[0]:,.0f} of %{customdata[1]:,.0f} streams"
                "<extra></extra>"
            ),
            name="Coverage",
        )
    )
    fig.add_vline(
        x=MIN_COVERAGE,
        line=dict(color=theme.STATUS["serious"], width=1, dash="dot"),
        annotation_text=f"{MIN_COVERAGE:.0%} threshold",
        annotation_position="top",
    )
    fig.update_layout(
        title=title,
        height=max(320, 16 * len(df) + 120),
        xaxis=dict(tickformat=".0%", range=[0, 1], title="Share of Top 200 streams with audio features"),
        yaxis=dict(title=None, tickfont=dict(size=10)),
        showlegend=False,
        bargap=0.25,
    )
    return fig
