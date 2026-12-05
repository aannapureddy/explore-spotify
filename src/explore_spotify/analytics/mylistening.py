"""My Listening (page 30): KPIs, calendar, listening clock, sessions and top artists over time.

Everything reads the private ``mylistening_plays`` view (``sql/marts/30_mylistening__plays.sql``).

Each analysis comes as a pair:

* ``<name>_query(...) -> (sql, params)`` - so the Streamlit page can run it through the cached
  ``query_df(sql, params)``;
* ``<name>(con, ...) -> DataFrame`` - the same query on a connection (used by tests / notebooks).

Conventions shared by every query:

* ``tz`` is an IANA time zone name. UTC instants are converted with ``timezone(tz, ...)`` *before*
  bucketing by year / day / weekday / hour. Plays are bucketed by when they **started**.
* Music only (``content_type = 'track'``) by default; ``include_podcasts`` adds episodes and video
  podcasts. Plays with 0 ms are ignored.
* A **stream** is a play of >= 30 s (Spotify's convention); minutes always sum every play.
* ``year=None`` means all years.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

import duckdb
import numpy as np
import pandas as pd

Query = tuple[str, list[Any]]

STREAM_MS = 30_000
SESSION_GAP_MINUTES = 30
TOP_N_ARTISTS = 8
MUSIC_TYPES = ("track",)
PODCAST_TYPES = ("episode", "video")
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
SESSION_BUCKETS = [  # (label, upper bound in minutes, exclusive)
    ("< 15 min", 15),
    ("15–30 min", 30),
    ("30–60 min", 60),
    ("1–2 h", 120),
    ("2–4 h", 240),
    ("4 h +", float("inf")),
]

# Best-guess listening time zone for the country Spotify saw you in most (``conn_country``). Multi-zone
# countries map to their most populous zone; the page lets you override it.
COUNTRY_TZ: dict[str, str] = {
    "US": "America/New_York",
    "CA": "America/Toronto",
    "MX": "America/Mexico_City",
    "BR": "America/Sao_Paulo",
    "AR": "America/Argentina/Buenos_Aires",
    "CL": "America/Santiago",
    "CO": "America/Bogota",
    "PE": "America/Lima",
    "GB": "Europe/London",
    "IE": "Europe/Dublin",
    "FR": "Europe/Paris",
    "DE": "Europe/Berlin",
    "NL": "Europe/Amsterdam",
    "BE": "Europe/Brussels",
    "ES": "Europe/Madrid",
    "PT": "Europe/Lisbon",
    "IT": "Europe/Rome",
    "CH": "Europe/Zurich",
    "AT": "Europe/Vienna",
    "SE": "Europe/Stockholm",
    "NO": "Europe/Oslo",
    "DK": "Europe/Copenhagen",
    "FI": "Europe/Helsinki",
    "PL": "Europe/Warsaw",
    "CZ": "Europe/Prague",
    "GR": "Europe/Athens",
    "TR": "Europe/Istanbul",
    "RU": "Europe/Moscow",
    "UA": "Europe/Kyiv",
    "IL": "Asia/Jerusalem",
    "AE": "Asia/Dubai",
    "SA": "Asia/Riyadh",
    "EG": "Africa/Cairo",
    "ZA": "Africa/Johannesburg",
    "NG": "Africa/Lagos",
    "KE": "Africa/Nairobi",
    "IN": "Asia/Kolkata",
    "PK": "Asia/Karachi",
    "ID": "Asia/Jakarta",
    "SG": "Asia/Singapore",
    "MY": "Asia/Kuala_Lumpur",
    "PH": "Asia/Manila",
    "TH": "Asia/Bangkok",
    "VN": "Asia/Ho_Chi_Minh",
    "HK": "Asia/Hong_Kong",
    "TW": "Asia/Taipei",
    "CN": "Asia/Shanghai",
    "KR": "Asia/Seoul",
    "JP": "Asia/Tokyo",
    "AU": "Australia/Sydney",
    "NZ": "Pacific/Auckland",
}


def content_types(include_podcasts: bool) -> tuple[str, ...]:
    return MUSIC_TYPES + (PODCAST_TYPES if include_podcasts else ())


def guess_timezone(country: str | None) -> str:
    """IANA zone for an ISO alpha-2 country code (case-insensitive); 'UTC' if unknown."""
    return COUNTRY_TZ.get((country or "").upper(), "UTC")


def _run(con: duckdb.DuckDBPyConnection, query: Query) -> pd.DataFrame:
    sql, params = query
    return con.execute(sql, params).df()


def _base(tz: str, include_podcasts: bool, year: int | None = None) -> Query:
    """``base`` = filtered plays with local times (all years); ``f`` = ``base`` restricted to ``year``."""
    types = ", ".join(f"'{t}'" for t in content_types(include_podcasts))  # constants, not user input
    sql = f"""
        base AS (
            SELECT *, timezone(?, started_at) AS local_start, timezone(?, ended_at) AS local_end
            FROM mylistening_plays
            WHERE content_type IN ({types}) AND ms_played > 0
        ),
        f AS (
            SELECT * FROM base WHERE ?::INTEGER IS NULL OR year(local_start) = ?::INTEGER
        )
    """
    return sql, [tz, tz, year, year]


# --- time zone & years ------------------------------------------------------------------------------


def top_country_query() -> Query:
    """The ``conn_country`` with the most plays (any content), for the default time zone."""
    return (
        """
        SELECT conn_country, count(*) AS plays FROM mylistening_plays
        WHERE conn_country IS NOT NULL GROUP BY 1 ORDER BY plays DESC, conn_country LIMIT 1
        """,
        [],
    )


def default_timezone(con: duckdb.DuckDBPyConnection) -> str:
    df = _run(con, top_country_query())
    return guess_timezone(df["conn_country"].iloc[0] if len(df) else None)


def years_query(tz: str, include_podcasts: bool) -> Query:
    base, params = _base(tz, include_podcasts)
    return f"WITH {base} SELECT DISTINCT year(local_start) AS year FROM base ORDER BY year", params


def years(con: duckdb.DuckDBPyConnection, tz: str, include_podcasts: bool = False) -> list[int]:
    return [int(y) for y in _run(con, years_query(tz, include_podcasts))["year"]]


# --- KPIs ---------------------------------------------------------------------------------------------

_KPI_COLUMNS = """
    sum(ms_played) / 3600000.0                                          AS hours,
    sum(ms_played) / 60000.0                                            AS minutes,
    count(*) FILTER (WHERE is_stream)                                   AS streams,
    count(*)                                                            AS plays,
    count(DISTINCT item_key) FILTER (WHERE is_stream)                   AS unique_tracks,
    count(DISTINCT creator_key) FILTER (WHERE is_stream AND creator IS NOT NULL) AS unique_artists,
    count(DISTINCT local_start::DATE)                                   AS active_days
"""


def kpis_query(tz: str, include_podcasts: bool = False, year: int | None = None) -> Query:
    base, params = _base(tz, include_podcasts, year)
    return f"WITH {base} SELECT {_KPI_COLUMNS} FROM f", params


def kpis(
    con: duckdb.DuckDBPyConnection, tz: str, include_podcasts: bool = False, year: int | None = None
) -> pd.DataFrame:
    """One row: hours, minutes, streams (>= 30 s), plays, unique_tracks, unique_artists, active_days."""
    return _run(con, kpis_query(tz, include_podcasts, year))


def kpis_by_year_query(tz: str, include_podcasts: bool = False) -> Query:
    base, params = _base(tz, include_podcasts)
    return (
        f"WITH {base} SELECT year(local_start) AS year, {_KPI_COLUMNS} FROM base GROUP BY 1 ORDER BY 1",
        params,
    )


def kpis_by_year(con: duckdb.DuckDBPyConnection, tz: str, include_podcasts: bool = False) -> pd.DataFrame:
    return _run(con, kpis_by_year_query(tz, include_podcasts))


# --- calendar & clock ---------------------------------------------------------------------------------


def daily_query(tz: str, include_podcasts: bool = False, year: int | None = None) -> Query:
    base, params = _base(tz, include_podcasts, year)
    return (
        f"""
        WITH {base}
        SELECT local_start::DATE AS day, sum(ms_played) / 60000.0 AS minutes,
               count(*) FILTER (WHERE is_stream) AS streams
        FROM f GROUP BY 1 ORDER BY 1
        """,
        params,
    )


def daily(
    con: duckdb.DuckDBPyConnection, tz: str, include_podcasts: bool = False, year: int | None = None
) -> pd.DataFrame:
    """Columns: day (date, local), minutes, streams. Days without listening are absent."""
    return _run(con, daily_query(tz, include_podcasts, year))


def calendar_grid(daily_df: pd.DataFrame, year: int) -> pd.DataFrame:
    """A complete GitHub-style grid for one year: one row per calendar day.

    Columns: day, week (0-based column; weeks start on Monday and week 0 contains Jan 1),
    weekday (0 = Monday), minutes, streams (0 on days without listening).
    """
    start, end = date(year, 1, 1), date(year, 12, 31)
    days = pd.date_range(start, end, freq="D")
    grid = pd.DataFrame({"day": days.date})
    first_monday = start - timedelta(days=start.weekday())
    grid["week"] = [(d - first_monday).days // 7 for d in grid["day"]]
    grid["weekday"] = [d.weekday() for d in grid["day"]]
    if len(daily_df):
        src = daily_df.assign(day=pd.to_datetime(daily_df["day"]).dt.date)[["day", "minutes", "streams"]]
        grid = grid.merge(src, on="day", how="left")
    else:
        grid["minutes"] = np.nan
        grid["streams"] = np.nan
    grid["minutes"] = grid["minutes"].fillna(0.0).astype(float)
    grid["streams"] = grid["streams"].fillna(0).astype(int)
    return grid


def hour_weekday_query(tz: str, include_podcasts: bool = False, year: int | None = None) -> Query:
    base, params = _base(tz, include_podcasts, year)
    return (
        f"""
        WITH {base},
        agg AS (
            SELECT isodow(local_start) - 1 AS weekday, hour(local_start) AS hour,
                   sum(ms_played) / 60000.0 AS minutes, count(*) FILTER (WHERE is_stream) AS streams
            FROM f GROUP BY ALL
        )
        SELECT d.weekday, h.hour, coalesce(a.minutes, 0) AS minutes, coalesce(a.streams, 0) AS streams
        FROM range(7) d(weekday) CROSS JOIN range(24) h(hour)
        LEFT JOIN agg a ON a.weekday = d.weekday AND a.hour = h.hour
        ORDER BY d.weekday, h.hour
        """,
        params,
    )


def hour_weekday(
    con: duckdb.DuckDBPyConnection, tz: str, include_podcasts: bool = False, year: int | None = None
) -> pd.DataFrame:
    """Complete 7 x 24 grid. Columns: weekday (0 = Monday), hour (0-23, local), minutes, streams."""
    return _run(con, hour_weekday_query(tz, include_podcasts, year))


# --- sessions -----------------------------------------------------------------------------------------


def sessions_query(
    tz: str,
    include_podcasts: bool = False,
    year: int | None = None,
    gap_minutes: int = SESSION_GAP_MINUTES,
) -> Query:
    base, params = _base(tz, include_podcasts, year)
    return (
        f"""
        WITH {base},
        ordered AS (
            SELECT *,
                   max(ended_at) OVER (ORDER BY started_at, play_key
                                       ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS prev_end
            FROM base
        ),
        flagged AS (
            SELECT *,
                   sum(CASE WHEN prev_end IS NULL
                              OR started_at - prev_end > to_minutes(?::BIGINT) THEN 1 ELSE 0 END)
                       OVER (ORDER BY started_at, play_key ROWS UNBOUNDED PRECEDING)::BIGINT AS session_id
            FROM ordered
        ),
        sessions AS (
            SELECT session_id,
                   min(local_start) AS session_start,
                   max(local_end) AS session_end,
                   (epoch_ms(max(ended_at)) - epoch_ms(min(started_at))) / 60000.0 AS length_min,
                   sum(ms_played) / 60000.0 AS listened_min,
                   count(*) AS plays,
                   count(*) FILTER (WHERE is_stream) AS streams
            FROM flagged GROUP BY session_id
        )
        SELECT * FROM sessions
        WHERE ?::INTEGER IS NULL OR year(session_start) = ?::INTEGER
        ORDER BY session_start
        """,
        params + [gap_minutes, year, year],
    )


def sessions(
    con: duckdb.DuckDBPyConnection,
    tz: str,
    include_podcasts: bool = False,
    year: int | None = None,
    gap_minutes: int = SESSION_GAP_MINUTES,
) -> pd.DataFrame:
    """One row per listening session: a gap of more than ``gap_minutes`` between the end of the previous
    play and the start of the next starts a new session. Sessions are detected across all years, then
    filtered by the year they started in.

    Columns: session_id, session_start / session_end (local), length_min (wall clock),
    listened_min (sum of ms_played), plays, streams.
    """
    return _run(con, sessions_query(tz, include_podcasts, year, gap_minutes))


def session_summary(sessions_df: pd.DataFrame) -> dict[str, Any]:
    """count, avg / median length (min), longest length (min) and when it started."""
    if sessions_df.empty:
        return {"count": 0, "avg_min": None, "median_min": None, "longest_min": None, "longest_start": None}
    longest = sessions_df.loc[sessions_df["length_min"].idxmax()]
    return {
        "count": len(sessions_df),
        "avg_min": float(sessions_df["length_min"].mean()),
        "median_min": float(sessions_df["length_min"].median()),
        "longest_min": float(longest["length_min"]),
        "longest_start": pd.Timestamp(longest["session_start"]),
    }


def session_length_buckets(sessions_df: pd.DataFrame) -> pd.DataFrame:
    """Sessions per length bucket (all buckets present, in order). Columns: bucket, sessions, share."""
    labels = [b[0] for b in SESSION_BUCKETS]
    edges = [0.0] + [b[1] for b in SESSION_BUCKETS]
    if sessions_df.empty:
        counts = pd.Series(0, index=labels)
    else:
        cut = pd.cut(sessions_df["length_min"], bins=edges, labels=labels, right=False, include_lowest=True)
        counts = cut.value_counts().reindex(labels, fill_value=0)
    total = int(counts.sum())
    return pd.DataFrame(
        {
            "bucket": labels,
            "sessions": counts.to_numpy().astype(int),
            "share": (counts.to_numpy() / total) if total else np.zeros(len(labels)),
        }
    )


# --- top artists / tracks -----------------------------------------------------------------------------


def monthly_artist_ranks_query(
    tz: str, include_podcasts: bool = False, year: int | None = None, top_n: int = TOP_N_ARTISTS
) -> Query:
    base, params = _base(tz, include_podcasts, year)
    return (
        f"""
        WITH {base},
        top AS (
            SELECT creator_key, mode(creator) AS artist,
                   row_number() OVER (ORDER BY sum(ms_played) DESC, creator_key) AS overall_rank
            FROM base WHERE creator IS NOT NULL
            GROUP BY creator_key
            QUALIFY overall_rank <= ?
        ),
        monthly AS (
            SELECT date_trunc('month', local_start)::DATE AS month, creator_key,
                   sum(ms_played) / 60000.0 AS minutes, count(*) FILTER (WHERE is_stream) AS streams
            FROM base WHERE creator IS NOT NULL
            GROUP BY ALL
        ),
        ranked AS (
            SELECT *, row_number() OVER (PARTITION BY month ORDER BY minutes DESC, creator_key) AS rank
            FROM monthly
        )
        SELECT r.month, t.artist, t.overall_rank, r.rank, r.minutes, r.streams
        FROM ranked r JOIN top t USING (creator_key)
        WHERE ?::INTEGER IS NULL OR year(r.month) = ?::INTEGER
        ORDER BY t.overall_rank, r.month
        """,
        params + [top_n, year, year],
    )


def monthly_artist_ranks(
    con: duckdb.DuckDBPyConnection,
    tz: str,
    include_podcasts: bool = False,
    year: int | None = None,
    top_n: int = TOP_N_ARTISTS,
) -> pd.DataFrame:
    """Monthly rank (by minutes, among *all* artists) of the ``top_n`` artists by all-time minutes.

    The top set and ``overall_rank`` ignore ``year`` so colours stay stable when filtering; ``year`` only
    restricts the months returned. Months where an artist wasn't played are absent.
    Columns: month, artist, overall_rank, rank, minutes, streams.
    """
    return _run(con, monthly_artist_ranks_query(tz, include_podcasts, year, top_n))


def top_artists_query(
    tz: str, include_podcasts: bool = False, year: int | None = None, limit: int = 50
) -> Query:
    base, params = _base(tz, include_podcasts, year)
    return (
        f"""
        WITH {base}
        SELECT mode(creator) AS artist,
               sum(ms_played) / 60000.0 AS minutes,
               count(*) FILTER (WHERE is_stream) AS streams,
               count(DISTINCT item_key) FILTER (WHERE is_stream) AS tracks,
               min(local_start)::DATE AS first_played,
               max(local_start)::DATE AS last_played
        FROM f WHERE creator IS NOT NULL
        GROUP BY creator_key
        ORDER BY minutes DESC, artist
        LIMIT ?
        """,
        params + [limit],
    )


def top_artists(
    con: duckdb.DuckDBPyConnection,
    tz: str,
    include_podcasts: bool = False,
    year: int | None = None,
    limit: int = 50,
) -> pd.DataFrame:
    return _run(con, top_artists_query(tz, include_podcasts, year, limit))


def top_tracks_query(
    tz: str, include_podcasts: bool = False, year: int | None = None, limit: int = 50
) -> Query:
    base, params = _base(tz, include_podcasts, year)
    return (
        f"""
        WITH {base}
        SELECT mode(title) AS track,
               mode(creator) AS artist,
               sum(ms_played) / 60000.0 AS minutes,
               count(*) FILTER (WHERE is_stream) AS streams,
               count(*) AS plays,
               min(local_start)::DATE AS first_played,
               max(local_start)::DATE AS last_played
        FROM f
        GROUP BY item_key
        ORDER BY minutes DESC, track
        LIMIT ?
        """,
        params + [limit],
    )


def top_tracks(
    con: duckdb.DuckDBPyConnection,
    tz: str,
    include_podcasts: bool = False,
    year: int | None = None,
    limit: int = 50,
) -> pd.DataFrame:
    return _run(con, top_tracks_query(tz, include_podcasts, year, limit))
