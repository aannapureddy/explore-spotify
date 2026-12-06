"""My Habits (page 31): skips, shuffle, streaks, discovery, artist loyalty and listening diversity.

Builds on page 30: plays come from the private ``mylistening_plays`` mart (times, creator / item keys,
stream flag) joined 1:1 on ``play_key`` to the private ``myhabits_plays`` mart (skip flag, normalised
reasons, shuffle, platform family). Time zone / podcast / year handling is ``mylistening``'s, imported
rather than duplicated, so both pages bucket plays identically.

Each analysis comes as a pair, like ``mylistening``:

* ``<name>_query(...) -> (sql, params)`` for the page's cached ``query_df(sql, params)``;
* ``<name>(con, ...) -> DataFrame`` - the same query on a connection (tests / notebooks).

Definitions:

* **Skip** - Spotify flagged the play ``skipped``, OR it ended with the forward button
  (``reason_end = 'fwdbtn'``), OR less than 30 s were played. Skip rate = skips / plays.
* **Listening day** - a local calendar day with at least one *stream* (a play of >= 30 s).
* **First listen** - the first *stream* of an artist / track, over all years (never just the selected
  year), so the first month of your history counts everything you already knew as "new".
* **Rediscovered** - a track streamed again after more than ``REDISCOVERY_GAP_DAYS`` without a stream.
* **Cohort retention** - artists are grouped by the month of their first stream; retention at
  ``N`` months = share of the cohort with at least one stream in month ``cohort + N``.
* **Diversity** - Shannon entropy ``H = -sum(p_i ln p_i)`` of the monthly distribution of streams over
  artists (nats); ``exp(H)`` is the effective number of equally-played artists.
"""

from __future__ import annotations

from typing import Any

import duckdb
import numpy as np
import pandas as pd

from explore_spotify.analytics import mylistening as ml
from explore_spotify.analytics.mylistening import Query

STREAM_MS = ml.STREAM_MS
REDISCOVERY_GAP_DAYS = 365
REDISCOVERY_FOLLOWUP_DAYS = 90
MIN_ARTIST_PLAYS = 20
RETENTION_MAX_MONTHS = 24
PLATFORM_FAMILIES = ["ios", "android", "desktop", "web", "cast & speakers", "other", "unknown"]
SHUFFLE_MODES = ["Shuffle on", "Shuffle off", "Unknown"]
PICKED_REASONS = ("clickrow", "playbtn")  # reason_start values that mean "you chose this track"
SKIP_DEFINITION = (
    "A play counts as a **skip** if Spotify flagged it as skipped, it ended with the forward button "
    "(`reason_end = fwdbtn`), or less than 30 s were played."
)

# Re-exported so the page only needs this module for its controls.
guess_timezone = ml.guess_timezone
top_country_query = ml.top_country_query
years_query = ml.years_query
_run = ml._run


def _hbase(tz: str, include_podcasts: bool, year: int | None = None) -> Query:
    """``mylistening``'s ``base`` / ``f`` CTEs plus ``hb`` (= base + habit flags, all years) and
    ``hf`` (= hb restricted to ``year``)."""
    base, params = ml._base(tz, include_podcasts, year)
    sql = f"""
        {base},
        hb AS (
            SELECT b.*, h.* EXCLUDE (play_key)
            FROM base b JOIN myhabits_plays h USING (play_key)
        ),
        hf AS (
            SELECT * FROM hb WHERE ?::INTEGER IS NULL OR year(local_start) = ?::INTEGER
        )
    """
    return sql, params + [year, year]


def _year_overlap(start: str, end: str) -> str:
    """Predicate: the ``[start, end]`` date range overlaps ``year`` (3 params: year, year, year)."""
    return f"(?::INTEGER IS NULL OR (year({start}) <= ?::INTEGER AND year({end}) >= ?::INTEGER))"


_SKIP_COLUMNS = """
    count(*)                                                AS plays,
    count(*) FILTER (WHERE is_skip)                         AS skips,
    avg(CASE WHEN is_skip THEN 1.0 ELSE 0.0 END)            AS skip_rate,
    sum(ms_played) / 60000.0                                AS minutes
"""


# --- skips --------------------------------------------------------------------------------------------


def skip_summary_query(tz: str, include_podcasts: bool = False, year: int | None = None) -> Query:
    base, params = _hbase(tz, include_podcasts, year)
    return (
        f"""
        WITH {base}
        SELECT {_SKIP_COLUMNS},
               count(*) FILTER (WHERE skipped)                         AS flagged_skipped,
               count(*) FILTER (WHERE reason_end = 'fwdbtn')           AS forward_button,
               count(*) FILTER (WHERE NOT is_stream)                   AS under_30s
        FROM hf
        """,
        params,
    )


def skip_summary(
    con: duckdb.DuckDBPyConnection, tz: str, include_podcasts: bool = False, year: int | None = None
) -> pd.DataFrame:
    """One row: plays, skips, skip_rate, minutes and how many plays meet each part of the skip
    definition (flagged_skipped, forward_button, under_30s - they overlap)."""
    return _run(con, skip_summary_query(tz, include_podcasts, year))


def skips_by_artist_query(
    tz: str,
    include_podcasts: bool = False,
    year: int | None = None,
    min_plays: int = MIN_ARTIST_PLAYS,
) -> Query:
    base, params = _hbase(tz, include_podcasts, year)
    return (
        f"""
        WITH {base}
        SELECT * FROM (
            SELECT mode(creator) AS artist, {_SKIP_COLUMNS}
            FROM hf WHERE creator IS NOT NULL
            GROUP BY creator_key
            HAVING count(*) >= ?
        ) ORDER BY skip_rate DESC, plays DESC, artist
        """,
        params + [min_plays],
    )


def skips_by_artist(
    con: duckdb.DuckDBPyConnection,
    tz: str,
    include_podcasts: bool = False,
    year: int | None = None,
    min_plays: int = MIN_ARTIST_PLAYS,
) -> pd.DataFrame:
    """Artists with at least ``min_plays`` plays, most skipped first.
    Columns: artist, plays, skips, skip_rate, minutes."""
    return _run(con, skips_by_artist_query(tz, include_podcasts, year, min_plays))


def skips_by_hour_query(tz: str, include_podcasts: bool = False, year: int | None = None) -> Query:
    base, params = _hbase(tz, include_podcasts, year)
    return (
        f"""
        WITH {base},
        agg AS (SELECT hour(local_start) AS hour, {_SKIP_COLUMNS} FROM hf GROUP BY 1)
        SELECT h.hour, coalesce(a.plays, 0) AS plays, coalesce(a.skips, 0) AS skips, a.skip_rate
        FROM range(24) h(hour) LEFT JOIN agg a ON a.hour = h.hour
        ORDER BY h.hour
        """,
        params,
    )


def skips_by_hour(
    con: duckdb.DuckDBPyConnection, tz: str, include_podcasts: bool = False, year: int | None = None
) -> pd.DataFrame:
    """All 24 local start hours. Columns: hour, plays, skips, skip_rate (NULL for hours with no plays)."""
    return _run(con, skips_by_hour_query(tz, include_podcasts, year))


def skips_by_platform_query(tz: str, include_podcasts: bool = False, year: int | None = None) -> Query:
    base, params = _hbase(tz, include_podcasts, year)
    order = ", ".join(f"'{p}'" for p in PLATFORM_FAMILIES)  # constants
    return (
        f"""
        WITH {base}
        SELECT * FROM (
            SELECT platform_family, {_SKIP_COLUMNS},
                   list_position([{order}], platform_family) AS ord
            FROM hf GROUP BY platform_family
        ) ORDER BY ord
        """,
        params,
    )


def skips_by_platform(
    con: duckdb.DuckDBPyConnection, tz: str, include_podcasts: bool = False, year: int | None = None
) -> pd.DataFrame:
    """Platform families present, in ``PLATFORM_FAMILIES`` order.
    Columns: platform_family, plays, skips, skip_rate, minutes, ord."""
    return _run(con, skips_by_platform_query(tz, include_podcasts, year))


_SHUFFLE_MODE = """
    CASE WHEN shuffle THEN 'Shuffle on' WHEN NOT shuffle THEN 'Shuffle off' ELSE 'Unknown' END
"""


def skips_by_shuffle_query(tz: str, include_podcasts: bool = False, year: int | None = None) -> Query:
    base, params = _hbase(tz, include_podcasts, year)
    picked = ", ".join(f"'{r}'" for r in PICKED_REASONS)
    return (
        f"""
        WITH {base}
        SELECT * FROM (
            SELECT {_SHUFFLE_MODE} AS mode, {_SKIP_COLUMNS},
                   count(*) / sum(count(*)) OVER () AS share_of_plays,
                   avg(CASE WHEN reason_start IN ({picked}) THEN 1.0 ELSE 0.0 END) AS picked_share
            FROM hf GROUP BY 1
        ) ORDER BY list_position(['Shuffle on', 'Shuffle off', 'Unknown'], mode)
        """,
        params,
    )


def skips_by_shuffle(
    con: duckdb.DuckDBPyConnection, tz: str, include_podcasts: bool = False, year: int | None = None
) -> pd.DataFrame:
    """Shuffle on / off / unknown (account data has no flag). Columns: mode, plays, skips, skip_rate,
    minutes, share_of_plays, picked_share (share started by clicking a row / the play button)."""
    return _run(con, skips_by_shuffle_query(tz, include_podcasts, year))


def shuffle_monthly_query(tz: str, include_podcasts: bool = False, year: int | None = None) -> Query:
    base, params = _hbase(tz, include_podcasts, year)
    picked = ", ".join(f"'{r}'" for r in PICKED_REASONS)
    return (
        f"""
        WITH {base}
        SELECT * FROM (
            SELECT date_trunc('month', local_start)::DATE AS month,
                   count(*) AS plays,
                   count(*) FILTER (WHERE shuffle IS NOT NULL) AS plays_with_flag,
                   avg(CASE WHEN shuffle THEN 1.0 WHEN NOT shuffle THEN 0.0 END) AS shuffle_share,
                   avg(CASE WHEN reason_start IN ({picked}) THEN 1.0 ELSE 0.0 END) AS picked_share,
                   avg(CASE WHEN is_skip THEN 1.0 ELSE 0.0 END) FILTER (WHERE shuffle) AS skip_rate_shuffle,
                   avg(CASE WHEN is_skip THEN 1.0 ELSE 0.0 END) FILTER (WHERE NOT shuffle)
                       AS skip_rate_no_shuffle
            FROM hf GROUP BY 1
        ) ORDER BY month
        """,
        params,
    )


def shuffle_monthly(
    con: duckdb.DuckDBPyConnection, tz: str, include_podcasts: bool = False, year: int | None = None
) -> pd.DataFrame:
    """Per month: plays, plays_with_flag, shuffle_share (of plays with a shuffle flag; NULL if none),
    picked_share (started by clickrow / playbtn), skip rates with shuffle on / off."""
    return _run(con, shuffle_monthly_query(tz, include_podcasts, year))


# --- reason_start -> reason_end -----------------------------------------------------------------------


def reason_flows_query(tz: str, include_podcasts: bool = False, year: int | None = None) -> Query:
    base, params = _hbase(tz, include_podcasts, year)
    return (
        f"""
        WITH {base}
        SELECT * FROM (
            SELECT reason_start, reason_end, count(*) AS plays,
                   avg(CASE WHEN is_skip THEN 1.0 ELSE 0.0 END) AS skip_rate
            FROM hf GROUP BY ALL
        ) ORDER BY plays DESC, reason_start, reason_end
        """,
        params,
    )


def reason_flows(
    con: duckdb.DuckDBPyConnection, tz: str, include_podcasts: bool = False, year: int | None = None
) -> pd.DataFrame:
    """Columns: reason_start, reason_end, plays, skip_rate - one row per observed pair."""
    return _run(con, reason_flows_query(tz, include_podcasts, year))


def sankey_links(flows: pd.DataFrame, max_nodes: int = 7, max_links: int = 20) -> pd.DataFrame:
    """Fold a ``reason_flows`` frame for a Sankey: keep the ``max_nodes`` most common start and end
    reasons (the rest become 'other'), then the ``max_links`` biggest flows.

    Columns: source, target, plays, share (of all plays, before dropping small flows).
    """
    cols = ["source", "target", "plays", "share"]
    if flows.empty:
        return pd.DataFrame(columns=cols)

    def fold(col: str) -> pd.Series:
        top = flows.groupby(col)["plays"].sum().sort_values(ascending=False, kind="stable")
        keep = set(top.index[:max_nodes]) if len(top) > max_nodes else set(top.index)
        return flows[col].where(flows[col].isin(keep), "other")

    out = (
        pd.DataFrame({"source": fold("reason_start"), "target": fold("reason_end"), "plays": flows["plays"]})
        .groupby(["source", "target"], as_index=False)["plays"]
        .sum()
    )
    total = out["plays"].sum()
    out["share"] = out["plays"] / total if total else 0.0
    out = out.sort_values(["plays", "source", "target"], ascending=[False, True, True], kind="stable")
    return out.head(max_links).reset_index(drop=True)[cols]


# --- streaks ------------------------------------------------------------------------------------------


def streaks_query(tz: str, include_podcasts: bool = False, year: int | None = None) -> Query:
    base, params = ml._base(tz, include_podcasts)
    return (
        f"""
        WITH {base},
        days AS (SELECT DISTINCT local_start::DATE AS day FROM base WHERE is_stream),
        isl AS (SELECT day, day - (row_number() OVER (ORDER BY day))::INTEGER AS grp FROM days),
        st AS (SELECT min(day) AS start_day, max(day) AS end_day, count(*) AS days FROM isl GROUP BY grp)
        SELECT * FROM st
        WHERE {_year_overlap("start_day", "end_day")}
        ORDER BY days DESC, start_day DESC
        """,
        params + [year, year, year],
    )


def streaks(
    con: duckdb.DuckDBPyConnection, tz: str, include_podcasts: bool = False, year: int | None = None
) -> pd.DataFrame:
    """Every run of consecutive listening days (computed over all years, then kept if it overlaps
    ``year``), longest first. Columns: start_day, end_day, days."""
    return _run(con, streaks_query(tz, include_podcasts, year))


def streak_summary(streaks_df: pd.DataFrame) -> dict[str, Any]:
    """longest / latest streak (length + start + end) and the number of listening days.

    "latest" is the streak that ends on the last listening day in ``streaks_df`` - your *current*
    streak as of your most recent play when ``streaks_df`` covers all years.
    """
    empty = {"longest": 0, "longest_start": None, "longest_end": None}
    empty |= {"latest": 0, "latest_start": None, "latest_end": None, "listening_days": 0}
    if streaks_df.empty:
        return empty
    longest = streaks_df.sort_values(["days", "start_day"], ascending=[False, False], kind="stable").iloc[0]
    latest = streaks_df.loc[pd.to_datetime(streaks_df["end_day"]).idxmax()]
    return {
        "longest": int(longest["days"]),
        "longest_start": pd.Timestamp(longest["start_day"]).date(),
        "longest_end": pd.Timestamp(longest["end_day"]).date(),
        "latest": int(latest["days"]),
        "latest_start": pd.Timestamp(latest["start_day"]).date(),
        "latest_end": pd.Timestamp(latest["end_day"]).date(),
        "listening_days": int(streaks_df["days"].sum()),
    }


def artist_streaks_query(
    tz: str, include_podcasts: bool = False, year: int | None = None, limit: int = 10
) -> Query:
    base, params = ml._base(tz, include_podcasts)
    return (
        f"""
        WITH {base},
        ad AS (
            SELECT DISTINCT creator_key, local_start::DATE AS day
            FROM base WHERE is_stream AND creator IS NOT NULL
        ),
        names AS (SELECT creator_key, mode(creator) AS artist FROM base WHERE creator IS NOT NULL GROUP BY 1),
        isl AS (
            SELECT creator_key, day,
                   day - (row_number() OVER (PARTITION BY creator_key ORDER BY day))::INTEGER AS grp
            FROM ad
        ),
        st AS (
            SELECT creator_key, min(day) AS start_day, max(day) AS end_day, count(*) AS days
            FROM isl GROUP BY creator_key, grp
        ),
        best AS (
            SELECT * FROM st
            WHERE {_year_overlap("start_day", "end_day")}
            QUALIFY row_number() OVER (PARTITION BY creator_key ORDER BY days DESC, start_day DESC) = 1
        )
        SELECT * FROM (
            SELECT n.artist, b.days, b.start_day, b.end_day
            FROM best b JOIN names n USING (creator_key)
        ) ORDER BY days DESC, start_day DESC, artist
        LIMIT ?
        """,
        params + [year, year, year, limit],
    )


def artist_streaks(
    con: duckdb.DuckDBPyConnection,
    tz: str,
    include_podcasts: bool = False,
    year: int | None = None,
    limit: int = 10,
) -> pd.DataFrame:
    """Each artist's longest run of consecutive days with a stream of them (overlapping ``year``),
    top ``limit``. Columns: artist, days, start_day, end_day."""
    return _run(con, artist_streaks_query(tz, include_podcasts, year, limit))


# --- discovery ----------------------------------------------------------------------------------------


def discovery_monthly_query(tz: str, include_podcasts: bool = False, year: int | None = None) -> Query:
    base, params = ml._base(tz, include_podcasts)
    return (
        f"""
        WITH {base},
        s AS (SELECT * FROM base WHERE is_stream),
        fa AS (
            SELECT date_trunc('month', min(local_start))::DATE AS month
            FROM s WHERE creator IS NOT NULL GROUP BY creator_key
        ),
        ft AS (SELECT date_trunc('month', min(local_start))::DATE AS month FROM s GROUP BY item_key),
        bounds AS (SELECT min(month) AS lo, max(month) AS hi FROM ft),
        months AS (
            SELECT unnest(generate_series(lo::TIMESTAMP, hi::TIMESTAMP, INTERVAL 1 MONTH))::DATE AS month
            FROM bounds WHERE lo IS NOT NULL
        ),
        na AS (SELECT month, count(*) AS n FROM fa GROUP BY 1),
        nt AS (SELECT month, count(*) AS n FROM ft GROUP BY 1)
        SELECT m.month, coalesce(na.n, 0) AS new_artists, coalesce(nt.n, 0) AS new_tracks,
               m.month = (SELECT lo FROM bounds) AS is_first_month
        FROM months m LEFT JOIN na USING (month) LEFT JOIN nt USING (month)
        WHERE ?::INTEGER IS NULL OR year(m.month) = ?::INTEGER
        ORDER BY m.month
        """,
        params + [year, year],
    )


def discovery_monthly(
    con: duckdb.DuckDBPyConnection, tz: str, include_podcasts: bool = False, year: int | None = None
) -> pd.DataFrame:
    """Every month from your first to last stream. Columns: month, new_artists, new_tracks (first ever
    stream that month), is_first_month (the start of your history: everything counts as new)."""
    return _run(con, discovery_monthly_query(tz, include_podcasts, year))


def first_listens_query(
    tz: str, include_podcasts: bool = False, year: int | None = None, limit: int = 500
) -> Query:
    base, params = ml._base(tz, include_podcasts)
    return (
        f"""
        WITH {base}
        SELECT * FROM (
            SELECT mode(creator) AS artist,
                   min(local_start)::DATE AS first_listened,
                   arg_min(title, local_start) AS first_track,
                   count(*) AS streams
            FROM base WHERE is_stream AND creator IS NOT NULL
            GROUP BY creator_key
        )
        WHERE ?::INTEGER IS NULL OR year(first_listened) = ?::INTEGER
        ORDER BY first_listened DESC, artist
        LIMIT ?
        """,
        params + [year, year, limit],
    )


def first_listens(
    con: duckdb.DuckDBPyConnection,
    tz: str,
    include_podcasts: bool = False,
    year: int | None = None,
    limit: int = 500,
) -> pd.DataFrame:
    """Artists by first stream (newest first). Columns: artist, first_listened, first_track, streams
    (all-time)."""
    return _run(con, first_listens_query(tz, include_podcasts, year, limit))


def rediscovered_query(
    tz: str,
    include_podcasts: bool = False,
    year: int | None = None,
    gap_days: int = REDISCOVERY_GAP_DAYS,
    followup_days: int = REDISCOVERY_FOLLOWUP_DAYS,
) -> Query:
    base, params = ml._base(tz, include_podcasts)
    return (
        f"""
        WITH {base},
        s AS (
            SELECT item_key, title, creator, started_at, local_start,
                   lag(started_at) OVER w AS prev_at,
                   lag(local_start) OVER w AS prev_local,
                   count(*) OVER (PARTITION BY item_key ORDER BY started_at
                                  RANGE BETWEEN CURRENT ROW AND to_days(?::INTEGER) FOLLOWING) AS followup
            FROM base WHERE is_stream
            WINDOW w AS (PARTITION BY item_key ORDER BY started_at, play_key)
        )
        SELECT * FROM (
            SELECT title AS track, creator AS artist,
                   prev_local::DATE AS last_before,
                   local_start::DATE AS rediscovered_on,
                   (epoch(started_at) - epoch(prev_at)) / 86400.0 AS gap_days,
                   followup AS streams_next_days
            FROM s
            WHERE prev_at IS NOT NULL AND started_at - prev_at > to_days(?::INTEGER)
        )
        WHERE ?::INTEGER IS NULL OR year(rediscovered_on) = ?::INTEGER
        ORDER BY rediscovered_on DESC, gap_days DESC, track
        """,
        params + [followup_days, gap_days, year, year],
    )


def rediscovered(
    con: duckdb.DuckDBPyConnection,
    tz: str,
    include_podcasts: bool = False,
    year: int | None = None,
    gap_days: int = REDISCOVERY_GAP_DAYS,
    followup_days: int = REDISCOVERY_FOLLOWUP_DAYS,
) -> pd.DataFrame:
    """Streams of a track after more than ``gap_days`` without one. Columns: track, artist,
    last_before, rediscovered_on (local dates), gap_days, streams_next_days (streams of it in the
    ``followup_days`` from the rediscovery on, inclusive)."""
    return _run(con, rediscovered_query(tz, include_podcasts, year, gap_days, followup_days))


# --- loyalty: artist cohort retention -----------------------------------------------------------------


def cohort_retention_query(
    tz: str,
    include_podcasts: bool = False,
    year: int | None = None,
    max_months: int = RETENTION_MAX_MONTHS,
) -> Query:
    base, params = ml._base(tz, include_podcasts)
    return (
        f"""
        WITH {base},
        am AS (
            SELECT DISTINCT creator_key, date_trunc('month', local_start)::DATE AS month
            FROM base WHERE is_stream AND creator IS NOT NULL
        ),
        coh AS (SELECT creator_key, min(month) AS cohort FROM am GROUP BY 1),
        sizes AS (SELECT cohort, count(*) AS cohort_size FROM coh GROUP BY 1),
        act AS (
            SELECT c.cohort, date_diff('month', c.cohort, a.month) AS months_since, count(*) AS active
            FROM am a JOIN coh c USING (creator_key) GROUP BY ALL
        ),
        last AS (SELECT max(month) AS last_month FROM am),
        grid AS (
            SELECT s.cohort, s.cohort_size, m.months_since
            FROM sizes s CROSS JOIN range(0, ?::BIGINT + 1) m(months_since) CROSS JOIN last
            WHERE s.cohort + to_months(m.months_since) <= last.last_month
        )
        SELECT g.cohort, g.cohort_size, g.months_since, coalesce(a.active, 0) AS active,
               coalesce(a.active, 0) / g.cohort_size AS retention
        FROM grid g LEFT JOIN act a ON a.cohort = g.cohort AND a.months_since = g.months_since
        WHERE ?::INTEGER IS NULL OR year(g.cohort) = ?::INTEGER
        ORDER BY g.cohort, g.months_since
        """,
        params + [max_months, year, year],
    )


def cohort_retention(
    con: duckdb.DuckDBPyConnection,
    tz: str,
    include_podcasts: bool = False,
    year: int | None = None,
    max_months: int = RETENTION_MAX_MONTHS,
) -> pd.DataFrame:
    """Long format, one row per (cohort, months_since) up to ``max_months`` and not past your last
    month of data. ``year`` selects cohorts. Columns: cohort (month of first stream), cohort_size,
    months_since, active (cohort artists streamed that month), retention (active / cohort_size)."""
    return _run(con, cohort_retention_query(tz, include_podcasts, year, max_months))


def retention_curve(cohorts: pd.DataFrame) -> pd.DataFrame:
    """Cohort-size-weighted average retention per ``months_since`` (only cohorts observed that long).
    Columns: months_since, cohorts, artists, retention."""
    if cohorts.empty:
        return pd.DataFrame(columns=["months_since", "cohorts", "artists", "retention"])
    g = cohorts.groupby("months_since").agg(
        cohorts=("cohort", "count"), artists=("cohort_size", "sum"), active=("active", "sum")
    )
    g["retention"] = g["active"] / g["artists"]
    return g.reset_index()[["months_since", "cohorts", "artists", "retention"]]


# --- diversity ----------------------------------------------------------------------------------------


def diversity_monthly_query(tz: str, include_podcasts: bool = False, year: int | None = None) -> Query:
    base, params = ml._base(tz, include_podcasts, year)
    return (
        f"""
        WITH {base},
        am AS (
            SELECT date_trunc('month', local_start)::DATE AS month, creator_key, count(*)::DOUBLE AS n
            FROM f WHERE is_stream AND creator IS NOT NULL GROUP BY ALL
        ),
        p AS (SELECT month, n / sum(n) OVER (PARTITION BY month) AS p, n FROM am),
        h AS (
            SELECT month, -sum(p * ln(p)) AS entropy, count(*) AS artists, sum(n)::BIGINT AS streams
            FROM p GROUP BY month
        )
        SELECT month, entropy, exp(entropy) AS effective_artists, artists, streams,
               CASE WHEN artists > 1 THEN entropy / ln(artists) END AS evenness
        FROM h ORDER BY month
        """,
        params,
    )


def diversity_monthly(
    con: duckdb.DuckDBPyConnection, tz: str, include_podcasts: bool = False, year: int | None = None
) -> pd.DataFrame:
    """Per month: entropy (nats) of streams over artists, effective_artists = exp(entropy), artists
    (distinct), streams, evenness = entropy / ln(artists) (NULL with a single artist)."""
    return _run(con, diversity_monthly_query(tz, include_podcasts, year))


def shannon_entropy(counts: list[float] | np.ndarray) -> float:
    """Reference implementation (nats) used by the tests to check the SQL."""
    c = np.asarray([x for x in counts if x > 0], dtype=float)
    if c.size == 0:
        return 0.0
    p = c / c.sum()
    return float(-(p * np.log(p)).sum())
