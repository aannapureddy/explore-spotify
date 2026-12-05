"""Cross-source track resolution (``track_xref``) helpers and the coverage report used by ``doctor``.

The resolution itself lives in SQL marts so it is rebuilt on every ``explore-spotify build``:

* ``sql/marts/05_xref__charts.sql`` (public): the ``norm_title`` / ``track_name_key`` macros,
  ``track_name_index``, ``track_xref_public`` (chart ids -> features ids), ``track_features_resolved``
  (any public track_id -> features + genres) and the ``chart_entries_enriched`` view.
* ``sql/marts/05_xref__personal.sql`` (private): ``track_xref_private`` (history / Web API tracks),
  the combined ``track_xref`` view and ``plays_enriched``.

Every resolution targets a ``track_id`` that has a row in ``track_features``. Order: exact id, then the
same ``norm_text`` title + primary artist (confidence 0.9), then the same ``norm_title`` (credits and
remaster / edit / version decorations stripped) + primary artist (0.75). Ties go to the most popular
candidate, then the smallest track_id.
"""

from __future__ import annotations

from dataclasses import dataclass

import duckdb
import pandas as pd
from rich.console import Console
from rich.table import Table

from explore_spotify import db

EXACT_CONFIDENCE = 1.0
TEXT_CONFIDENCE = 0.9
TITLE_CONFIDENCE = 0.75


@dataclass(frozen=True)
class Match:
    track_id: str
    method: str  # 'exact' | 'name'
    confidence: float


def norm_title(con: duckdb.DuckDBPyConnection, title: str | None) -> str:
    """The ``norm_title`` SQL macro applied to one string (needs the marts built on ``con``)."""
    return con.execute("SELECT norm_title(?)", [title]).fetchone()[0]


def name_key(con: duckdb.DuckDBPyConnection, title: str | None, artist: str | None) -> str:
    """``source_key`` used in ``track_xref`` for rows without a track id: ``'name:<artist>|<title>'``."""
    return con.execute("SELECT track_name_key(?, ?)", [title, artist]).fetchone()[0]


def resolve_track(
    con: duckdb.DuckDBPyConnection,
    title: str | None = None,
    artist: str | None = None,
    track_id: str | None = None,
) -> Match | None:
    """Resolve one track (id and/or title + primary artist) to a track with audio features."""
    if track_id:
        row = con.execute(
            "SELECT features_track_id, match_method, match_confidence FROM track_features_resolved "
            "WHERE track_id = ?",
            [track_id],
        ).fetchone()
        if row:
            return Match(*row)
    if not title or not artist:
        return None
    row = con.execute(
        """
        SELECT i.track_id, 'name', CASE i.kind WHEN 'text' THEN ? ELSE ? END
        FROM track_name_index i
        WHERE i.artist_key = norm_text(?)
          AND ((i.kind = 'text' AND i.title_key = norm_text(?))
            OR (i.kind = 'title' AND i.title_key = norm_title(?)))
          AND norm_text(?) <> ''
        ORDER BY i.kind = 'text' DESC
        LIMIT 1
        """,
        [TEXT_CONFIDENCE, TITLE_CONFIDENCE, artist, title, title, artist],
    ).fetchone()
    return Match(*row) if row else None


# (label, base table, xref table, xref source, weight label, SQL yielding (key, w) rows). Keys must match the
# source_key expressions in the 05_xref marts.
_COVERAGE_SOURCES: tuple[tuple[str, str, str, str, str, str], ...] = (
    (
        "charts top200",
        "chart_entries",
        "track_xref_public",
        "charts",
        "streams",
        "SELECT track_id AS key, streams AS w FROM chart_entries WHERE chart = 'top200'",
    ),
    (
        "charts viral50",
        "chart_entries",
        "track_xref_public",
        "charts",
        "chart entries",
        "SELECT track_id AS key, 1 AS w FROM chart_entries WHERE chart = 'viral50'",
    ),
    (
        "plays",
        "plays",
        "track_xref_private",
        "plays",
        "ms played",
        """SELECT coalesce(track_id, track_name_key(track_name, artist_name)) AS key, ms_played AS w
           FROM plays
           WHERE content_type = 'track' AND (track_id IS NOT NULL OR norm_text(track_name) <> '')""",
    ),
    (
        "api_tracks",
        "api_tracks",
        "track_xref_private",
        "api_tracks",
        "tracks",
        "SELECT track_id AS key, 1 AS w FROM api_tracks",
    ),
    (
        "playlist_tracks",
        "playlist_tracks",
        "track_xref_private",
        "playlist_tracks",
        "playlist rows",
        """SELECT coalesce(track_id, track_name_key(track_name, artist_names[1])) AS key, 1 AS w
           FROM playlist_tracks WHERE track_id IS NOT NULL OR norm_text(track_name) <> ''""",
    ),
    (
        "recent_plays",
        "recent_plays",
        "track_xref_private",
        "recent_plays",
        "plays",
        """SELECT coalesce(track_id, track_name_key(track_name, artist_names[1])) AS key, 1 AS w
           FROM recent_plays WHERE track_id IS NOT NULL OR norm_text(track_name) <> ''""",
    ),
)

COVERAGE_COLUMNS = [
    "source",
    "weighted_by",
    "tracks",
    "exact_tracks",
    "resolved_tracks",
    "exact_pct",
    "resolved_pct",
    "weighted_exact_pct",
    "weighted_resolved_pct",
]


def coverage(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Resolution coverage per source: distinct tracks and weight (streams, ms played, rows) resolved
    exactly (``*_exact_*`` = the 'before' baseline) and by any method (``*_resolved_*``).

    Sources with no rows, or whose xref mart has not been built yet, are omitted.
    """
    rows = []
    for label, base, xref, source, weight, sql in _COVERAGE_SOURCES:
        if not db.table_exists(con, xref) or db.row_count(con, base) == 0:
            continue
        r = con.execute(
            f"""
            WITH s AS ({sql}),
            x AS (SELECT source_key, method FROM {xref} WHERE source = ?),
            j AS (SELECT s.key, coalesce(s.w, 0) AS w, x.method FROM s LEFT JOIN x ON x.source_key = s.key)
            SELECT count(DISTINCT key),
                   count(DISTINCT key) FILTER (WHERE method = 'exact'),
                   count(DISTINCT key) FILTER (WHERE method IS NOT NULL),
                   sum(w), sum(w) FILTER (WHERE method = 'exact'), sum(w) FILTER (WHERE method IS NOT NULL)
            FROM j
            """,
            [source],
        ).fetchone()
        n, n_exact, n_res, w, w_exact, w_res = (v or 0 for v in r)
        if n == 0:
            continue
        rows.append(
            (
                label,
                weight,
                int(n),
                int(n_exact),
                int(n_res),
                100.0 * n_exact / n,
                100.0 * n_res / n,
                100.0 * w_exact / w if w else None,
                100.0 * w_res / w if w else None,
            )
        )
    return pd.DataFrame(rows, columns=COVERAGE_COLUMNS)


def _pct(v: float | None) -> str:
    return "-" if v is None or pd.isna(v) else f"{v:.1f}%"


def print_coverage(con: duckdb.DuckDBPyConnection, console: Console | None = None) -> pd.DataFrame:
    """Print the coverage table (``explore-spotify doctor``) and return it."""
    console = console or Console()
    if not db.table_exists(con, "track_xref_public"):
        console.print("Track resolution: marts not built yet - run [bold]explore-spotify build[/]")
        return pd.DataFrame(columns=COVERAGE_COLUMNS)
    df = coverage(con)
    if df.empty:
        console.print("Track resolution: no chart, history or API tracks loaded yet")
        return df
    table = Table(
        "source",
        "tracks",
        "exact",
        "resolved",
        "weight",
        "w. exact",
        "w. resolved",
        title="Tracks with audio features (track_xref: exact id, then name match)",
    )
    for r in df.itertuples(index=False):
        table.add_row(
            r.source,
            f"{r.tracks:,}",
            _pct(r.exact_pct),
            _pct(r.resolved_pct),
            r.weighted_by,
            _pct(r.weighted_exact_pct),
            _pct(r.weighted_resolved_pct),
        )
    console.print(table)
    return df
