"""Year in Review (page 33): a Wrapped-style summary of one year of your streaming history (private).

Reads the private ``mylistening_plays`` mart (page 30) for everything, and ``plays_enriched`` (issue #10)
for the optional genre / audio-feature cards. Time zones, year bucketing and the stream definition are
the same as page 30 - the queries reuse ``analytics.mylistening`` where it already has them:

* ``tz`` is an IANA zone; plays are bucketed by when they *started*, in that zone.
* Music only (``content_type = 'track'``); a **stream** is a play of >= 30 s; minutes sum every play.
* "Top" means most minutes listened (ties: name), as on page 30.
* A **skip** is a play shorter than 30 s or one Spotify flagged ``skipped``.
* An artist is **discovered** in the year of your first-ever stream of them (across all years).

API: ``queries(tz, year)`` returns ``{name: (sql, params)}`` so the page can run each through the cached
``query_df``; ``run(con, ...)`` does the same on a connection; ``assemble(frames, year, tz)`` turns the
frames into a :class:`Wrapped`; ``wrapped(con, tz, year)`` = both. ``summary_figure(w)`` builds the
shareable 1080 x 1350 card; ``to_png`` / ``to_html`` export it.
"""

from __future__ import annotations

import html
import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import duckdb
import pandas as pd
import plotly.graph_objects as go

from explore_spotify.analytics import mylistening as ml
from explore_spotify.viz import theme

Query = ml.Query

TOP_N = 5
CARD_WIDTH, CARD_HEIGHT = 1080, 1350  # 4:5 portrait, the usual "story / feed" share size
SKIP_PREDICATE = "(coalesce(skipped, false) OR NOT is_stream)"
SOUND_FEATURES = ("energy", "valence", "danceability")


def _base(tz: str, year: int | None = None) -> Query:
    return ml._base(tz, include_podcasts=False, year=year)


# --- queries ------------------------------------------------------------------------------------------


def by_year_query(tz: str) -> Query:
    """Per year: minutes, streams and the number of artists first streamed that year."""
    base, params = _base(tz)
    return (
        f"""
        WITH {base},
        firsts AS (
            SELECT creator_key, min(local_start) AS first_at
            FROM base WHERE is_stream AND creator IS NOT NULL GROUP BY creator_key
        ),
        y AS (
            SELECT year(local_start) AS year, sum(ms_played) / 60000.0 AS minutes,
                   count(*) FILTER (WHERE is_stream) AS streams
            FROM base GROUP BY 1
        ),
        n AS (SELECT year(first_at) AS year, count(*) AS new_artists FROM firsts GROUP BY 1)
        SELECT y.year, y.minutes, y.streams, coalesce(n.new_artists, 0) AS new_artists
        FROM y LEFT JOIN n USING (year)
        ORDER BY y.year
        """,
        params,
    )


def top_albums_query(tz: str, year: int, limit: int = TOP_N) -> Query:
    base, params = _base(tz, year)
    return (
        f"""
        WITH {base}
        SELECT mode(album_name) AS album, mode(creator) AS artist,
               sum(ms_played) / 60000.0 AS minutes, count(*) FILTER (WHERE is_stream) AS streams,
               count(DISTINCT item_key) AS tracks
        FROM f
        WHERE album_name IS NOT NULL AND norm_text(album_name) <> ''
        GROUP BY norm_text(album_name), creator_key
        ORDER BY minutes DESC, album
        LIMIT ?
        """,
        params + [limit],
    )


def new_artists_query(tz: str, year: int, limit: int = TOP_N) -> Query:
    """Artists first streamed (>= 30 s, across all years) in ``year``, by minutes that year."""
    base, params = _base(tz, year)
    return (
        f"""
        WITH {base},
        firsts AS (
            SELECT creator_key, min(local_start) AS first_at
            FROM base WHERE is_stream AND creator IS NOT NULL GROUP BY creator_key
        )
        SELECT mode(f.creator) AS artist, min(firsts.first_at)::DATE AS first_streamed,
               sum(f.ms_played) / 60000.0 AS minutes, count(*) FILTER (WHERE f.is_stream) AS streams
        FROM f JOIN firsts USING (creator_key)
        WHERE year(firsts.first_at) = ?::INTEGER
        GROUP BY f.creator_key
        ORDER BY minutes DESC, artist
        LIMIT ?
        """,
        params + [year, limit],
    )


def most_skipped_query(tz: str, year: int, limit: int = TOP_N) -> Query:
    base, params = _base(tz, year)
    return (
        f"""
        WITH {base}
        SELECT * FROM (
            SELECT mode(title) AS track, mode(creator) AS artist,
                   count(*) FILTER (WHERE {SKIP_PREDICATE}) AS skips, count(*) AS plays
            FROM f WHERE title IS NOT NULL
            GROUP BY item_key
        )
        WHERE skips > 0
        ORDER BY skips DESC, skips / plays DESC, track
        LIMIT ?
        """,
        params + [limit],
    )


def top_track_monthly_query(tz: str, year: int) -> Query:
    """Monthly plays of the year's #1 track (same ordering as ``mylistening.top_tracks``)."""
    base, params = _base(tz, year)
    return (
        f"""
        WITH {base},
        top AS (
            SELECT item_key FROM f GROUP BY item_key
            ORDER BY sum(ms_played) DESC, mode(title) LIMIT 1
        )
        SELECT date_trunc('month', local_start)::DATE AS month,
               count(*) FILTER (WHERE is_stream) AS streams, count(*) AS plays,
               sum(ms_played) / 60000.0 AS minutes
        FROM f JOIN top USING (item_key)
        GROUP BY 1 ORDER BY 1
        """,
        params,
    )


def _enriched(tz: str, year: int | None) -> Query:
    base, params = _base(tz, year)
    return (
        f"""{base},
        e AS (
            SELECT f.ms_played, f.local_start, pe.features_track_id, pe.genres,
                   pe.energy, pe.valence, pe.danceability
            FROM f JOIN plays_enriched pe USING (play_key)
        )""",
        params,
    )


def top_genres_query(tz: str, year: int, limit: int = TOP_N) -> Query:
    """Minutes per genre; a play with several genres counts fully towards each."""
    e, params = _enriched(tz, year)
    return (
        f"""
        WITH {e},
        g AS (SELECT ms_played, unnest(genres) AS genre FROM e WHERE len(genres) > 0)
        SELECT genre, sum(ms_played) / 60000.0 AS minutes, count(*) AS plays
        FROM g GROUP BY genre ORDER BY minutes DESC, genre LIMIT ?
        """,
        params + [limit],
    )


def sound_query(tz: str, year: int) -> Query:
    """Coverage and minute-weighted audio features, for ``year`` and for all time (scope column)."""
    e, params = _enriched(tz, None)
    avgs = ", ".join(
        f"sum({c} * ms_played) FILTER (WHERE {c} IS NOT NULL) / "
        f"nullif(sum(ms_played) FILTER (WHERE {c} IS NOT NULL), 0) AS {c}"
        for c in SOUND_FEATURES
    )
    cols = f"""
        sum(ms_played) / 60000.0 AS minutes,
        coalesce(sum(ms_played) FILTER (WHERE features_track_id IS NOT NULL), 0) / 60000.0
            AS resolved_minutes,
        coalesce(sum(ms_played) FILTER (WHERE len(genres) > 0), 0) / 60000.0 AS genre_minutes,
        {avgs}
    """
    return (
        f"""
        WITH {e}
        SELECT 'year' AS scope, {cols} FROM e WHERE year(local_start) = ?::INTEGER
        UNION ALL
        SELECT 'all' AS scope, {cols} FROM e
        """,
        params + [year],
    )


def queries(tz: str, year: int) -> dict[str, Query]:
    return {
        "kpis": ml.kpis_query(tz, False, year),
        "by_year": by_year_query(tz),
        "top_artists": ml.top_artists_query(tz, False, year, TOP_N),
        "top_tracks": ml.top_tracks_query(tz, False, year, TOP_N),
        "top_albums": top_albums_query(tz, year),
        "daily": ml.daily_query(tz, False, year),
        "hour_weekday": ml.hour_weekday_query(tz, False, year),
        "new_artists": new_artists_query(tz, year),
        "most_skipped": most_skipped_query(tz, year),
        "top_track_monthly": top_track_monthly_query(tz, year),
        "top_genres": top_genres_query(tz, year),
        "sound": sound_query(tz, year),
    }


def run(con: duckdb.DuckDBPyConnection, tz: str, year: int) -> dict[str, pd.DataFrame]:
    return {name: con.execute(sql, params).df() for name, (sql, params) in queries(tz, year).items()}


# --- assembling ---------------------------------------------------------------------------------------


@dataclass
class Streak:
    days: int = 0
    start: date | None = None
    end: date | None = None


@dataclass
class Wrapped:
    year: int
    tz: str
    minutes: float = 0.0
    hours: float = 0.0
    streams: int = 0
    plays: int = 0
    unique_tracks: int = 0
    unique_artists: int = 0
    active_days: int = 0
    top_artists: pd.DataFrame = field(default_factory=pd.DataFrame)
    top_tracks: pd.DataFrame = field(default_factory=pd.DataFrame)
    top_albums: pd.DataFrame = field(default_factory=pd.DataFrame)
    top_genres: pd.DataFrame = field(default_factory=pd.DataFrame)
    genre_coverage: float = 0.0  # share of the year's minutes on tracks with known genres
    feature_coverage: float = 0.0  # share of the year's minutes on tracks with audio features
    sound: dict[str, dict[str, float | None]] = field(default_factory=dict)  # feature -> {year, all}
    biggest_day: date | None = None
    biggest_day_minutes: float = 0.0
    biggest_day_streams: int = 0
    top_hour: int | None = None
    top_hour_minutes: float = 0.0
    top_weekday: str | None = None
    top_weekday_minutes: float = 0.0
    hour_weekday: pd.DataFrame = field(default_factory=pd.DataFrame)
    daily: pd.DataFrame = field(default_factory=pd.DataFrame)
    streak: Streak = field(default_factory=Streak)
    new_artists: int = 0
    new_artists_top: pd.DataFrame = field(default_factory=pd.DataFrame)
    first_year: bool = False  # the history starts this year, so every artist is "new"
    most_skipped: pd.DataFrame = field(default_factory=pd.DataFrame)
    top_track: str | None = None
    top_track_artist: str | None = None
    top_track_monthly: pd.DataFrame = field(default_factory=pd.DataFrame)
    by_year: pd.DataFrame = field(default_factory=pd.DataFrame)
    prev_year: int | None = None
    prev_minutes: float | None = None  # None: no listening in the previous year
    prev_new_artists: int | None = None

    @property
    def has_data(self) -> bool:
        return self.plays > 0

    @property
    def delta_minutes(self) -> float | None:
        return None if self.prev_minutes is None else self.minutes - self.prev_minutes

    @property
    def delta_new_artists(self) -> int | None:
        return None if self.prev_new_artists is None else self.new_artists - self.prev_new_artists


def longest_streak(days: list[date] | pd.Series) -> Streak:
    """Longest run of consecutive calendar days in ``days`` (any order, duplicates allowed)."""
    ds = sorted({pd.Timestamp(d).date() for d in days})
    best, run_start, prev = Streak(), None, None
    for d in ds:
        run_start = d if prev is None or d - prev != timedelta(days=1) else run_start
        length = (d - run_start).days + 1
        if length > best.days:
            best = Streak(length, run_start, d)
        prev = d
    return best


def monthly_series(df: pd.DataFrame, year: int) -> pd.DataFrame:
    """All 12 months of ``year`` (month as Timestamp), zero-filled.

    Columns: month, streams, plays, minutes."""
    months = pd.date_range(f"{year}-01-01", periods=12, freq="MS")
    out = pd.DataFrame({"month": months})
    if len(df):
        src = df.assign(month=pd.to_datetime(df["month"]))
        out = out.merge(src, on="month", how="left")
    for c, typ in (("streams", int), ("plays", int), ("minutes", float)):
        out[c] = out[c].fillna(0).astype(typ) if c in out else typ(0)
    return out[["month", "streams", "plays", "minutes"]]


def _f(x: Any) -> float | None:
    return None if x is None or pd.isna(x) else float(x)


def assemble(frames: dict[str, pd.DataFrame], year: int, tz: str) -> Wrapped:
    w = Wrapped(year=year, tz=tz)
    k = frames["kpis"]
    if not len(k) or pd.isna(k["plays"].iloc[0]) or int(k["plays"].iloc[0]) == 0:
        return w
    k = k.iloc[0]
    w.minutes, w.hours = float(k["minutes"]), float(k["hours"])
    w.streams, w.plays = int(k["streams"]), int(k["plays"])
    w.unique_tracks, w.unique_artists, w.active_days = (
        int(k["unique_tracks"]),
        int(k["unique_artists"]),
        int(k["active_days"]),
    )
    w.top_artists, w.top_tracks, w.top_albums = (
        frames["top_artists"],
        frames["top_tracks"],
        frames["top_albums"],
    )
    w.top_genres, w.new_artists_top, w.most_skipped = (
        frames["top_genres"],
        frames["new_artists"],
        frames["most_skipped"],
    )

    daily = frames["daily"]
    w.daily = daily
    if len(daily):
        top = daily.sort_values(["minutes", "day"], ascending=[False, True]).iloc[0]
        w.biggest_day = pd.Timestamp(top["day"]).date()
        w.biggest_day_minutes, w.biggest_day_streams = float(top["minutes"]), int(top["streams"])
        w.streak = longest_streak(daily["day"])

    hw = frames["hour_weekday"]
    w.hour_weekday = hw
    if len(hw) and hw["minutes"].sum() > 0:
        by_hour = hw.groupby("hour")["minutes"].sum()
        by_wd = hw.groupby("weekday")["minutes"].sum()
        w.top_hour, w.top_hour_minutes = int(by_hour.idxmax()), float(by_hour.max())
        w.top_weekday, w.top_weekday_minutes = ml.WEEKDAYS[int(by_wd.idxmax())], float(by_wd.max())

    by_year = frames["by_year"]
    w.by_year = by_year
    years = [int(y) for y in by_year["year"]]
    this = by_year[by_year["year"] == year]
    w.new_artists = int(this["new_artists"].iloc[0]) if len(this) else 0
    w.first_year = bool(years) and min(years) == year
    w.prev_year = year - 1
    prev = by_year[by_year["year"] == year - 1]
    if len(prev):
        w.prev_minutes, w.prev_new_artists = float(prev["minutes"].iloc[0]), int(prev["new_artists"].iloc[0])

    if len(w.top_tracks):
        w.top_track = str(w.top_tracks["track"].iloc[0])
        a = w.top_tracks["artist"].iloc[0]
        w.top_track_artist = None if pd.isna(a) else str(a)
    w.top_track_monthly = monthly_series(frames["top_track_monthly"], year)

    sound = frames["sound"].set_index("scope") if len(frames["sound"]) else pd.DataFrame()
    if "year" in sound.index and _f(sound.loc["year", "minutes"]):
        total = float(sound.loc["year", "minutes"])
        w.genre_coverage = float(sound.loc["year", "genre_minutes"]) / total
        w.feature_coverage = float(sound.loc["year", "resolved_minutes"]) / total
        if w.feature_coverage > 0:
            w.sound = {
                c: {"year": _f(sound.loc["year", c]), "all": _f(sound.loc["all", c])} for c in SOUND_FEATURES
            }
    return w


def wrapped(con: duckdb.DuckDBPyConnection, tz: str, year: int) -> Wrapped:
    return assemble(run(con, tz, year), year, tz)


# --- formatting ---------------------------------------------------------------------------------------


def fmt_hour(hour: int | None) -> str:
    return "–" if hour is None else f"{hour:02d}:00–{(hour + 1) % 24:02d}:00"


def change_text(delta: float | None, prev: float | None, unit: str, prev_year: int | None) -> str:
    """'▲ up 1,234 min (+12%) vs 2023' - direction as an icon *and* a word, never colour alone."""
    if delta is None or prev is None:
        return f"No listening in {prev_year} to compare with"
    pct = ""
    if prev:
        r = delta / prev
        pct = f" ({r:+.1%})" if abs(r) < 0.1 else f" ({r:+.0%})"
    if round(delta) == 0:
        return f"■ same as {prev_year}{pct}"
    icon, word = ("▲", "up") if delta > 0 else ("▼", "down")
    if round(abs(delta)) == 1 and unit.endswith("s"):
        unit = unit[:-1]  # "1 artist"
    return f"{icon} {word} {abs(delta):,.0f} {unit}{pct} vs {prev_year}"


def _clip(s: Any, n: int = 30) -> str:
    """Shorten to ``n`` characters and escape for Plotly's HTML-like text."""
    s = "" if s is None or (isinstance(s, float) and math.isnan(s)) else str(s)
    return html.escape(s if len(s) <= n else s[: n - 1].rstrip() + "…", quote=False)


# --- shareable summary card ---------------------------------------------------------------------------

CARD_BG = "#ffffff"


def summary_figure(w: Wrapped) -> go.Figure:
    """One portrait card (``CARD_WIDTH`` x ``CARD_HEIGHT``) composed of annotations and two small charts:
    a bar chart of the top artists and a monthly sparkline of the top song. Explicit white background so
    the exported PNG reads the same in any viewer."""
    fig = go.Figure()
    ann: list[dict[str, Any]] = []

    def text(x, y, s, size=20, color=theme.INK, anchor="left", bold=False, yanchor="top"):
        ann.append(
            dict(
                x=x,
                y=y,
                xref="paper",
                yref="paper",
                text=f"<b>{s}</b>" if bold else s,
                showarrow=False,
                xanchor=anchor,
                yanchor=yanchor,
                align=anchor,
                font=dict(size=size, color=color, family=theme.FONT),
            )
        )

    text(0, 1.0, f"My {w.year} in music", size=44, bold=True)
    text(0, 0.955, f"Year in Review · Spotify streaming history · {w.tz}", size=18, color=theme.INK_SECONDARY)

    # Hero number
    text(0, 0.905, "Minutes listened", size=20, color=theme.INK_SECONDARY)
    text(0, 0.88, f"{w.minutes:,.0f}", size=110, bold=True)
    text(
        0,
        0.77,
        f"{w.hours:,.0f} hours · {w.streams:,} streams · {w.active_days} active days",
        size=20,
        color=theme.INK_SECONDARY,
    )
    if w.prev_minutes is not None:
        text(0, 0.74, change_text(w.delta_minutes, w.prev_minutes, "min", w.prev_year), size=20)

    # Top artists: bars (left half). Top tracks: numbered list (right half).
    text(0, 0.69, "Top artists", size=24, bold=True)
    ta = w.top_artists.head(TOP_N)
    if len(ta):
        names = [f"{i}. {_clip(a, 22)}" for i, a in enumerate(ta["artist"], start=1)]
        fig.add_trace(
            go.Bar(
                x=ta["minutes"],
                y=names,
                orientation="h",
                width=0.42,
                marker=dict(color=theme.CATEGORICAL[0], cornerradius=4),
                text=[f"{m:,.0f} min" for m in ta["minutes"]],
                textposition="outside",
                textfont=dict(color=theme.INK, size=15),
                cliponaxis=False,
                hovertemplate="%{y}: %{x:,.0f} min<extra></extra>",
                showlegend=False,
                xaxis="x",
                yaxis="y",
            )
        )
        for name in names:  # names above the bars, so long names never push the layout around
            ann.append(
                dict(
                    x=0,
                    y=name,
                    xref="paper",
                    yref="y",
                    yshift=13,
                    text=name,
                    showarrow=False,
                    xanchor="left",
                    yanchor="bottom",
                    font=dict(size=17, color=theme.INK, family=theme.FONT),
                )
            )
    text(0.54, 0.69, "Top songs", size=24, bold=True)
    for i, r in enumerate(w.top_tracks.head(TOP_N).itertuples(), start=0):
        y = 0.65 - i * 0.05
        text(0.54, y, f"{i + 1}. {_clip(r.track, 30)}", size=19)
        text(0.565, y - 0.022, _clip(r.artist, 34), size=15, color=theme.INK_SECONDARY)

    # Stat grid: 3 columns x 2 rows
    genre = w.top_genres["genre"].iloc[0] if len(w.top_genres) else "–"
    skipped = w.most_skipped.iloc[0] if len(w.most_skipped) else None
    stats = [
        ("Top genre", _clip(genre, 20)),
        ("Biggest day", f"{w.biggest_day:%b} {w.biggest_day.day}" if w.biggest_day else "–"),
        ("Longest streak", f"{w.streak.days} days"),
        ("New artists", f"{w.new_artists:,}"),
        ("Peak hour", fmt_hour(w.top_hour) if w.top_hour is not None else "–"),
        ("Most skipped", _clip(skipped["track"], 18) if skipped is not None else "–"),
    ]
    for i, (label, value) in enumerate(stats):
        x, y = (i % 3) * 0.35, 0.36 - (i // 3) * 0.1
        text(x, y, label, size=17, color=theme.INK_SECONDARY)
        text(x, y - 0.025, value, size=28, bold=True)

    # Top song's journey sparkline
    if w.top_track:
        text(0, 0.16, f"“{_clip(w.top_track, 40)}”: streams per month", size=20, bold=True)
        m = w.top_track_monthly
        fig.add_trace(
            go.Scatter(
                x=m["month"],
                y=m["streams"],
                mode="lines+markers",
                line=dict(color=theme.CATEGORICAL[0], width=3),
                marker=dict(size=8, color=theme.CATEGORICAL[0]),
                hovertemplate="%{x|%b}: %{y} streams<extra></extra>",
                showlegend=False,
                xaxis="x2",
                yaxis="y2",
            )
        )
    text(1, 0.0, "explore-spotify", size=14, color=theme.INK_SECONDARY, anchor="right", yanchor="bottom")

    fig.update_layout(
        width=CARD_WIDTH,
        height=CARD_HEIGHT,
        margin=dict(l=60, r=60, t=60, b=50),
        paper_bgcolor=CARD_BG,
        plot_bgcolor=CARD_BG,
        annotations=ann,
        showlegend=False,
        xaxis=dict(domain=[0, 0.42], visible=False, rangemode="tozero"),
        yaxis=dict(domain=[0.42, 0.655], autorange="reversed", visible=False),
        xaxis2=dict(
            domain=[0, 1],
            anchor="y2",
            showgrid=False,
            tickformat="%b",
            dtick="M1",
            tickfont=dict(size=14, color=theme.INK_SECONDARY),
        ),
        yaxis2=dict(
            domain=[0.04, 0.12],
            anchor="x2",
            visible=False,
            range=[
                0,
                max(1, int(w.top_track_monthly["streams"].max()) if len(w.top_track_monthly) else 1) * 1.15,
            ],
        ),
    )
    if not w.top_track:
        fig.update_layout(xaxis2=dict(visible=False))
    return fig


def to_png(fig: go.Figure, scale: float = 1.0) -> bytes:
    """PNG bytes via kaleido. Raises if kaleido / its Chrome binary is unavailable."""
    return fig.to_image(format="png", width=CARD_WIDTH, height=CARD_HEIGHT, scale=scale)


def try_png(fig: go.Figure, scale: float = 1.0) -> tuple[bytes | None, str | None]:
    """``(png, None)`` on success, ``(None, reason)`` when kaleido can't render (e.g. no Chrome)."""
    try:
        return to_png(fig, scale), None
    except Exception as e:  # kaleido raises several unrelated types (ChromeNotFoundError, ValueError, ...)
        return None, f"{type(e).__name__}: {e}".strip()


def to_html(fig: go.Figure) -> str:
    """A standalone HTML page of the card (plotly.js inlined, so it works offline)."""
    return fig.to_html(include_plotlyjs=True, full_html=True, config={"displaylogo": False})
