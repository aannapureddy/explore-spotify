"""My Taste × Features (page 32): mood, genre drift, mainstreamness and your feature profile vs the charts.

Reads the private ``mytaste_plays`` mart (music plays + resolved features / genres + Top 200 flags) and the
public ``mytaste_chart_profile`` (stream-weighted Top 200 profile per month and country) and
``featurelab_genre_fingerprint``. See ``sql/marts/32_mytaste__*.sql``.

Like :mod:`explore_spotify.analytics.mylistening`, each analysis comes as a pair:
``<name>_query(...) -> (sql, params)`` for the page's cached ``query_df`` and ``<name>(con, ...)``.

Conventions:

* ``tz`` is an IANA zone; UTC instants are converted with ``timezone(tz, ...)`` *before* bucketing by
  month / season / year (time-zone helpers come from ``mylistening``).
* ``years=(first, last)`` filters by local calendar year (inclusive); ``None`` means all years.
* Feature means are **minutes-weighted** over plays whose track resolved to the features dataset.
* Mainstream shares count **streams** (plays >= 30 s) dated inside the Top 200 data (2017-01-01 ..
  2021-12-31); a stream is mainstream when the song was on the Top 200 of the country you played it in
  or the Global Top 200 within +-7 days.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from explore_spotify.analytics.mylistening import default_timezone, guess_timezone, top_country_query

__all__ = ["default_timezone", "guess_timezone", "top_country_query"]  # re-exported tz helpers

Query = tuple[str, list[Any]]
Years = tuple[int, int] | None

# Radar / profile axes: the audio features on a 0..1 scale.
PROFILE_FEATURES: dict[str, str] = {
    "danceability": "Danceability",
    "energy": "Energy",
    "valence": "Valence",
    "acousticness": "Acousticness",
    "instrumentalness": "Instrumentalness",
    "speechiness": "Speechiness",
    "liveness": "Liveness",
}
TOP_GENRES = 7
OTHER = "Other"
CHART_FIRST_YEAR, CHART_LAST_YEAR = 2017, 2021
SEASONS = ["Spring", "Summer", "Autumn", "Winter"]  # order of the 2 x 2 small multiples
# Countries mostly in the southern hemisphere (seasons flipped).
SOUTHERN = {"AR", "AU", "BO", "BR", "CL", "NZ", "PE", "PY", "UY", "ZA"}
MOOD_QUADRANTS = {  # (valence high?, energy high?) -> label
    (True, True): "Happy / energetic",
    (False, True): "Tense / angry",
    (False, False): "Sad / low",
    (True, False): "Calm / content",
}


def _run(con: duckdb.DuckDBPyConnection, query: Query) -> pd.DataFrame:
    sql, params = query
    return con.execute(sql, params).df()


def _years(years: Years) -> list[Any]:
    return [None, None] if years is None else [int(years[0]), int(years[1])]


def _base(tz: str, years: Years = None) -> Query:
    """``base`` = every music play with local time (all years); ``f`` = ``base`` within ``years``."""
    sql = """
        base AS (
            SELECT *, timezone(?, started_at) AS local_start,
                   date_trunc('month', timezone(?, started_at))::DATE AS month,
                   ms_played / 60000.0 AS minutes
            FROM mytaste_plays
        ),
        f AS (
            SELECT * FROM base
            WHERE ?::INTEGER IS NULL OR year(local_start) BETWEEN ?::INTEGER AND ?::INTEGER
        )
    """
    lo, hi = _years(years)
    return sql, [tz, tz, lo, lo, hi]


def is_southern(country: str | None) -> bool:
    return (country or "").upper() in SOUTHERN


def mood_quadrant(valence: float, energy: float) -> str:
    return MOOD_QUADRANTS[(valence >= 0.5, energy >= 0.5)]


# --- years & coverage ---------------------------------------------------------------------------------


def years_query(tz: str) -> Query:
    base, params = _base(tz)
    return f"WITH {base} SELECT DISTINCT year(local_start) AS year FROM base ORDER BY year", params


def years(con: duckdb.DuckDBPyConnection, tz: str) -> list[int]:
    return [int(y) for y in _run(con, years_query(tz))["year"]]


def coverage_query(tz: str, years: Years = None) -> Query:
    base, params = _base(tz, years)
    return (
        f"""
        WITH {base}
        SELECT sum(minutes)                                                    AS minutes,
               coalesce(sum(minutes) FILTER (WHERE has_features), 0)           AS feature_minutes,
               coalesce(sum(minutes) FILTER (WHERE has_features), 0) / nullif(sum(minutes), 0)
                                                                               AS feature_share,
               coalesce(sum(minutes) FILTER (WHERE len(genres) > 0), 0) / nullif(sum(minutes), 0)
                                                                               AS genre_share,
               count(*) FILTER (WHERE is_stream)                               AS streams,
               count(*) FILTER (WHERE is_stream AND chart_eligible)            AS eligible_streams,
               count(*) FILTER (WHERE is_stream AND chart_eligible)::DOUBLE
                   / nullif(count(*) FILTER (WHERE is_stream), 0)              AS eligible_share,
               avg(on_chart::INTEGER) FILTER (WHERE is_stream AND chart_eligible) AS mainstream,
               count(DISTINCT song_key) FILTER (WHERE is_stream)               AS songs,
               count(DISTINCT song_key) FILTER (WHERE is_stream AND has_features) AS songs_with_features
        FROM f
        """,
        params,
    )


def coverage(con: duckdb.DuckDBPyConnection, tz: str, years: Years = None) -> pd.DataFrame:
    """One row: minutes, feature_minutes, feature_share (share of listening minutes whose track has audio
    features), genre_share, streams, eligible_streams (streams dated 2017-2021), eligible_share,
    mainstream (share of eligible streams on a Top 200 within +-7 days), songs, songs_with_features."""
    return _run(con, coverage_query(tz, years))


# --- mood ---------------------------------------------------------------------------------------------


def monthly_mood_query(tz: str, years: Years = None) -> Query:
    base, params = _base(tz, years)
    return (
        f"""
        WITH {base}
        SELECT month,
               sum(minutes)                                               AS minutes,
               coalesce(sum(minutes) FILTER (WHERE has_features), 0)      AS feature_minutes,
               coalesce(sum(minutes) FILTER (WHERE has_features), 0) / sum(minutes) AS coverage,
               sum(valence * minutes) / sum(minutes) FILTER (WHERE has_features)      AS valence,
               sum(energy * minutes) / sum(minutes) FILTER (WHERE has_features)       AS energy,
               sum(danceability * minutes) / sum(minutes) FILTER (WHERE has_features) AS danceability
        FROM f
        GROUP BY month
        HAVING sum(minutes) FILTER (WHERE has_features) > 0
        ORDER BY month
        """,
        params,
    )


def monthly_mood(con: duckdb.DuckDBPyConnection, tz: str, years: Years = None) -> pd.DataFrame:
    """Minutes-weighted mean valence / energy / danceability per local month (months without any
    feature-covered minutes are dropped). Columns: month, minutes, feature_minutes, coverage, valence,
    energy, danceability."""
    return _run(con, monthly_mood_query(tz, years))


def seasonal_mood_query(tz: str, years: Years = None, southern: bool = False) -> Query:
    base, params = _base(tz, years)
    # Shift by two months so Mar-May -> 0 (spring), Jun-Aug -> 1, Sep-Nov -> 2, Dec-Feb -> 3 (winter) and
    # December counts toward the following winter's season_year (Dec 2020 + Jan/Feb 2021 = winter 2020).
    return (
        f"""
        WITH {base},
        s AS (
            SELECT *, year(local_start - INTERVAL 2 MONTH) AS season_year,
                   (((month(local_start - INTERVAL 2 MONTH) - 1) // 3) + CASE WHEN ? THEN 2 ELSE 0 END) % 4
                       AS season_idx
            FROM f WHERE has_features
        )
        SELECT season_year, season_idx,
               sum(minutes) AS feature_minutes,
               sum(valence * minutes) / sum(minutes) AS valence,
               sum(energy * minutes) / sum(minutes) AS energy
        FROM s GROUP BY ALL ORDER BY season_idx, season_year
        """,
        params + [bool(southern)],
    )


def seasonal_mood(
    con: duckdb.DuckDBPyConnection, tz: str, years: Years = None, southern: bool = False
) -> pd.DataFrame:
    """Minutes-weighted valence / energy per (season_year, season). Meteorological seasons, flipped for
    the southern hemisphere. Columns: season_year, season (one of :data:`SEASONS`), feature_minutes,
    valence, energy."""
    return label_seasons(_run(con, seasonal_mood_query(tz, years, southern)))


def label_seasons(df: pd.DataFrame) -> pd.DataFrame:
    """Replace the ``season_idx`` column of :func:`seasonal_mood_query` by a ``season`` name."""
    df = df.copy()
    df.insert(1, "season", [SEASONS[int(i)] for i in df.pop("season_idx")])
    return df


# --- genres -------------------------------------------------------------------------------------------


def genre_monthly_query(tz: str, years: Years = None, top_n: int = TOP_GENRES) -> Query:
    base, params = _base(tz, years)
    return (
        f"""
        WITH {base},
        g AS (  -- a track filed under several genres splits its minutes evenly between them
            SELECT month, local_start, unnest(genres) AS genre, minutes / len(genres) AS minutes
            FROM base WHERE len(genres) > 0
        ),
        top AS (  -- ranked over all years so colours stay stable when filtering
            SELECT genre, row_number() OVER (ORDER BY sum(minutes) DESC, genre) AS genre_rank
            FROM g GROUP BY genre
        ),
        filtered AS (
            SELECT * FROM g
            WHERE ?::INTEGER IS NULL OR year(local_start) BETWEEN ?::INTEGER AND ?::INTEGER
        ),
        agg AS (
            SELECT month,
                   CASE WHEN t.genre_rank <= ? THEN genre ELSE '{OTHER}' END AS genre,
                   CASE WHEN t.genre_rank <= ? THEN t.genre_rank ELSE ? + 1 END AS genre_rank,
                   sum(minutes) AS minutes
            FROM filtered JOIN top t USING (genre)
            GROUP BY ALL
        )
        SELECT month, genre, genre_rank, minutes,
               minutes / sum(minutes) OVER (PARTITION BY month) AS share
        FROM agg ORDER BY month, genre_rank
        """,
        params + _years(years)[:1] + _years(years) + [top_n, top_n, top_n],
    )


def genre_monthly(
    con: duckdb.DuckDBPyConnection, tz: str, years: Years = None, top_n: int = TOP_GENRES
) -> pd.DataFrame:
    """Monthly minutes share per genre: the ``top_n`` genres by all-time minutes, the rest folded into
    "Other". Shares are of genre-tagged minutes and sum to 1 per month.
    Columns: month, genre, genre_rank (Other = top_n + 1), minutes, share."""
    return _run(con, genre_monthly_query(tz, years, top_n))


def complete_genre_grid(df: pd.DataFrame) -> pd.DataFrame:
    """Add zero rows so every genre has every month (stacked areas need aligned x values)."""
    if df.empty:
        return df
    months = sorted(df["month"].unique())
    genres = df[["genre", "genre_rank"]].drop_duplicates().sort_values("genre_rank")
    grid = genres.merge(pd.DataFrame({"month": months}), how="cross")
    out = grid.merge(df, on=["month", "genre", "genre_rank"], how="left")
    out[["minutes", "share"]] = out[["minutes", "share"]].fillna(0.0)
    return out.sort_values(["genre_rank", "month"]).reset_index(drop=True)[list(df.columns)]


# --- mainstream ---------------------------------------------------------------------------------------


def mainstream_monthly_query(tz: str, years: Years = None) -> Query:
    base, params = _base(tz, years)
    return (
        f"""
        WITH {base}
        SELECT month,
               count(*) AS streams,
               avg(on_chart::INTEGER)        AS mainstream,
               avg(on_local_chart::INTEGER)  AS local_share,
               avg(on_global_chart::INTEGER) AS global_share
        FROM f WHERE is_stream AND chart_eligible
        GROUP BY month ORDER BY month
        """,
        params,
    )


def mainstream_monthly(con: duckdb.DuckDBPyConnection, tz: str, years: Years = None) -> pd.DataFrame:
    """Per local month (2017-2021 only): streams, mainstream (local OR global), local_share, global_share."""
    return _run(con, mainstream_monthly_query(tz, years))


def artist_mainstream_query(tz: str, years: Years = None, min_streams: int = 20) -> Query:
    base, params = _base(tz, years)
    return (
        f"""
        WITH {base}
        SELECT mode(creator) AS artist,
               count(*) AS streams,
               count(*) FILTER (WHERE on_chart) AS charting_streams,
               avg(on_chart::INTEGER) AS mainstream,
               count(DISTINCT song_key) AS songs,
               count(DISTINCT song_key) FILTER (WHERE on_chart) AS charting_songs
        FROM f
        WHERE is_stream AND chart_eligible AND creator IS NOT NULL
        GROUP BY creator_key
        HAVING count(*) >= ?
        ORDER BY mainstream DESC, streams DESC, artist
        """,
        params + [min_streams],
    )


def artist_mainstream(
    con: duckdb.DuckDBPyConnection, tz: str, years: Years = None, min_streams: int = 20
) -> pd.DataFrame:
    """Per artist with >= ``min_streams`` eligible streams: streams, charting_streams, mainstream (share),
    songs, charting_songs. Sorted most mainstream first."""
    return _run(con, artist_mainstream_query(tz, years, min_streams))


def most_mainstream_and_niche(df: pd.DataFrame, n: int = 10) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Split :func:`artist_mainstream` into the ``n`` most mainstream (highest share, ties by streams) and the
    ``n`` most niche (lowest share, ties by most streams) artists. The two never overlap."""
    if df.empty:
        return df, df
    main = df.sort_values(["mainstream", "streams", "artist"], ascending=[False, False, True]).head(n)
    rest = df.drop(index=main.index)
    niche = rest.sort_values(["mainstream", "streams", "artist"], ascending=[True, False, True]).head(n)
    return main.reset_index(drop=True), niche.reset_index(drop=True)


# --- profiles -----------------------------------------------------------------------------------------

_FEATS = list(PROFILE_FEATURES)


def profile_query(tz: str, years: Years = None, chart_window_only: bool = False) -> Query:
    base, params = _base(tz, years)
    cols = ",\n".join(f"sum({c} * minutes) / sum(minutes) AS {c}" for c in _FEATS)
    window = "AND chart_eligible" if chart_window_only else ""
    return (
        f"""
        WITH {base}
        SELECT sum(minutes) AS feature_minutes, count(DISTINCT month) AS months, {cols}
        FROM f WHERE has_features {window}
        """,
        params,
    )


def profile(
    con: duckdb.DuckDBPyConnection, tz: str, years: Years = None, chart_window_only: bool = False
) -> pd.DataFrame:
    """One row: your minutes-weighted mean of each :data:`PROFILE_FEATURES` (+ feature_minutes, months)."""
    return _run(con, profile_query(tz, years, chart_window_only))


def chart_profile_query(tz: str, years: Years = None, country: str = "global") -> Query:
    """The chart's stream-weighted profile over the months in which you have feature-covered plays."""
    base, params = _base(tz, years)
    cols = ",\n".join(f"sum(c.{c} * c.covered_streams) / sum(c.covered_streams) AS {c}" for c in _FEATS)
    return (
        f"""
        WITH {base},
        my_months AS (SELECT DISTINCT month FROM f WHERE has_features)
        SELECT count(*) AS months, min(c.month) AS first_month, max(c.month) AS last_month,
               sum(c.streams) AS streams, sum(c.covered_streams) AS covered_streams, {cols}
        FROM mytaste_chart_profile c
        WHERE c.country = ? AND c.covered_streams > 0 AND c.month IN (SELECT month FROM my_months)
        """,
        params + [country],
    )


def chart_profile(
    con: duckdb.DuckDBPyConnection, tz: str, years: Years = None, country: str = "global"
) -> pd.DataFrame:
    """One row: months, first_month, last_month, streams, covered_streams and the stream-weighted mean of
    each profile feature for the ``country`` Top 200 (default Global) over the same months as you.
    Features are NULL when no month overlaps (e.g. all your plays are after 2021)."""
    return _run(con, chart_profile_query(tz, years, country))


def chart_countries_query() -> Query:
    return "SELECT DISTINCT country FROM mytaste_chart_profile ORDER BY country = 'global' DESC, country", []


def profile_long(mine: pd.DataFrame, chart: pd.DataFrame, chart_label: str) -> pd.DataFrame:
    """Radar-ready long table: feature, label, you, <chart_label>, difference."""
    rows = []
    for c, label in PROFILE_FEATURES.items():
        you = float(mine[c].iloc[0]) if len(mine) and pd.notna(mine[c].iloc[0]) else np.nan
        them = float(chart[c].iloc[0]) if len(chart) and pd.notna(chart[c].iloc[0]) else np.nan
        rows.append({"feature": c, "label": label, "you": you, chart_label: them, "difference": you - them})
    return pd.DataFrame(rows)


def genre_fingerprint_query(features: Sequence[str] = _FEATS) -> Query:
    unknown = set(features) - set(PROFILE_FEATURES)
    if unknown:
        raise ValueError(f"unknown features: {sorted(unknown)}")
    return f"SELECT genre, n_tracks, {', '.join(features)} FROM featurelab_genre_fingerprint", []


def nearest_genres(
    fingerprint: pd.DataFrame, mine: pd.DataFrame, n: int = 5, features: Sequence[str] = _FEATS
) -> pd.DataFrame:
    """Genres of ``fingerprint`` (:func:`genre_fingerprint_query` rows) whose mean feature profile is closest
    (Euclidean over the 0..1 ``features``) to your :func:`profile` row ``mine``.
    Columns: genre, distance, n_tracks, <features>."""
    cols = ["genre", "distance", "n_tracks", *features]
    if fingerprint.empty or mine.empty or mine[list(features)].isna().any(axis=None):
        return pd.DataFrame(columns=cols)
    me = mine[list(features)].iloc[0].to_numpy(dtype=float)
    fp = fingerprint.copy()
    fp["distance"] = np.sqrt(((fp[list(features)].to_numpy(dtype=float) - me) ** 2).sum(axis=1))
    return fp.sort_values(["distance", "genre"]).head(n)[cols].reset_index(drop=True)


def closest_genres(
    con: duckdb.DuckDBPyConnection, mine: pd.DataFrame, n: int = 5, features: Sequence[str] = _FEATS
) -> pd.DataFrame:
    """:func:`nearest_genres` against ``featurelab_genre_fingerprint`` (the Audio Feature Lab mart)."""
    return nearest_genres(_run(con, genre_fingerprint_query(features)), mine, n, features)
