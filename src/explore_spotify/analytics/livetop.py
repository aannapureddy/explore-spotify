"""Live Top & Genres (page 40): top-item snapshots, snapshot diffs, rank-weighted genres, the artist-genre
network and term-to-term taste drift.

Everything here reads the PRIVATE marts ``livetop_items`` / ``livetop_artist_genres``
(``sql/marts/40_livetop__*.sql``), built on the live Web API tables. Functions take a DuckDB connection and
return pandas DataFrames (plus one ``networkx`` graph) so they can be unit-tested on fixtures.
"""

from __future__ import annotations

from datetime import date

import duckdb
import networkx as nx
import pandas as pd

TERMS: dict[str, str] = {
    "short_term": "Short term (~4 weeks)",
    "medium_term": "Medium term (~6 months)",
    "long_term": "Long term (years)",
}
TERM_SHORT = {"short_term": "short", "medium_term": "medium", "long_term": "long"}
KINDS = ("artist", "track")
TOP_LIMIT = 50  # the API returns at most 50 items per term; weight = TOP_LIMIT + 1 - rank
STATUS_ORDER = ["climber", "new", "steady", "faller", "dropped"]


def _df(con: duckdb.DuckDBPyConnection, sql: str, params: list | None = None) -> pd.DataFrame:
    return con.execute(sql, params or []).df()


def snapshot_dates(
    con: duckdb.DuckDBPyConnection, kind: str | None = None, term: str | None = None
) -> list[date]:
    """Snapshot dates (newest first), optionally only those that have rows for ``kind`` / ``term``."""
    rows = con.execute(
        """
        SELECT DISTINCT snapshot_date FROM api_top_items
        WHERE (?::VARCHAR IS NULL OR kind = ?) AND (?::VARCHAR IS NULL OR term = ?)
        ORDER BY snapshot_date DESC
        """,
        [kind, kind, term, term],
    ).fetchall()
    return [r[0] for r in rows]


def _resolve_snapshot(
    con: duckdb.DuckDBPyConnection, kind: str | None, term: str | None, snapshot_date: date | None
) -> date | None:
    if snapshot_date is not None:
        return snapshot_date
    dates = snapshot_dates(con, kind, term)
    return dates[0] if dates else None


def top_items(
    con: duckdb.DuckDBPyConnection, kind: str, term: str, snapshot_date: date | None = None
) -> pd.DataFrame:
    """Ranked top artists or tracks for one term and snapshot (default: the latest one)."""
    snap = _resolve_snapshot(con, kind, term, snapshot_date)
    return _df(
        con,
        """
        SELECT rank, image_url, name, artist_names, album_name, release_year, popularity, followers,
               genres, item_id, snapshot_date
        FROM livetop_items
        WHERE kind = ? AND term = ? AND snapshot_date = ?
        ORDER BY rank
        """,
        [kind, term, snap],
    )


def snapshot_diff(
    con: duckdb.DuckDBPyConnection, kind: str, term: str, before: date, after: date
) -> pd.DataFrame:
    """Compare two snapshots of one list.

    ``change`` is positive when an item climbed (rank 7 -> 3 is +4). ``status`` is one of
    climber / faller / steady / new (only in ``after``) / dropped (only in ``before``).
    """
    return _df(
        con,
        """
        WITH b AS (
            SELECT item_id, min(rank) AS rank, any_value(name) AS name FROM livetop_items
            WHERE kind = ? AND term = ? AND snapshot_date = ? GROUP BY item_id
        ), a AS (
            SELECT item_id, min(rank) AS rank, any_value(name) AS name FROM livetop_items
            WHERE kind = ? AND term = ? AND snapshot_date = ? GROUP BY item_id
        ), d AS (
            SELECT
                coalesce(a.item_id, b.item_id) AS item_id,
                coalesce(a.name, b.name)       AS name,
                b.rank                         AS rank_before,
                a.rank                         AS rank_after,
                b.rank - a.rank                AS change,
                CASE
                    WHEN b.rank IS NULL THEN 'new'
                    WHEN a.rank IS NULL THEN 'dropped'
                    WHEN b.rank > a.rank THEN 'climber'
                    WHEN b.rank < a.rank THEN 'faller'
                    ELSE 'steady'
                END AS status
            FROM a FULL OUTER JOIN b ON a.item_id = b.item_id
        )
        SELECT * FROM d
        ORDER BY list_position(['climber', 'new', 'steady', 'faller', 'dropped'], status),
                 abs(change) DESC NULLS LAST, coalesce(rank_after, rank_before)
        """,
        [kind, term, before, kind, term, after],
    )


def diff_summary(diff: pd.DataFrame) -> dict[str, int]:
    """Counts per status (every status present, zero if none)."""
    counts = diff["status"].value_counts() if len(diff) else pd.Series(dtype="int64")
    return {s: int(counts.get(s, 0)) for s in STATUS_ORDER}


def genre_weights(
    con: duckdb.DuckDBPyConnection,
    term: str,
    snapshot_date: date | None = None,
    max_rank: int = TOP_LIMIT,
    split: bool = True,
) -> pd.DataFrame:
    """Rank-weighted genres of your top artists: each artist weighs ``max_rank + 1 - rank``.

    With ``split`` the weight is shared equally between an artist's genres (so the treemap sums to the
    artists' total weight); otherwise every genre gets the artist's full weight.
    Columns: family, genre, weight, n_artists, artists (names, best-ranked first).
    """
    snap = _resolve_snapshot(con, "artist", term, snapshot_date)
    return _df(
        con,
        """
        WITH g AS (
            SELECT *,
                   greatest(? + 1 - rank, 0)::DOUBLE
                       / CASE WHEN ? THEN count(*) OVER (PARTITION BY artist_id) ELSE 1 END AS w
            FROM livetop_artist_genres
            WHERE term = ? AND snapshot_date = ? AND rank <= ?
        )
        SELECT family, genre, sum(w) AS weight, count(DISTINCT artist_id) AS n_artists,
               list(artist_name ORDER BY rank) AS artists
        FROM g
        GROUP BY family, genre
        ORDER BY weight DESC, genre
        """,
        [max_rank, split, term, snap, max_rank],
    )


def family_weights(genres: pd.DataFrame) -> pd.DataFrame:
    """Roll :func:`genre_weights` up to families, with each family's share of the total weight."""
    if genres.empty:
        return pd.DataFrame(columns=["family", "weight", "n_genres", "share"])
    out = (
        genres.groupby("family", as_index=False)
        .agg(weight=("weight", "sum"), n_genres=("genre", "nunique"))
        .sort_values(["weight", "family"], ascending=[False, True], ignore_index=True)
    )
    out["share"] = out["weight"] / out["weight"].sum()
    return out


def genre_coverage(
    con: duckdb.DuckDBPyConnection, term: str, snapshot_date: date | None = None
) -> dict[str, int]:
    """How many top artists of a snapshot have at least one genre (Spotify leaves many untagged)."""
    snap = _resolve_snapshot(con, "artist", term, snapshot_date)
    total, tagged = con.execute(
        """
        SELECT count(DISTINCT t.item_id),
               count(DISTINCT t.item_id) FILTER (WHERE g.artist_id IS NOT NULL)
        FROM api_top_items t
        LEFT JOIN (SELECT DISTINCT snapshot_date, term, artist_id FROM livetop_artist_genres) g
          ON g.artist_id = t.item_id AND g.snapshot_date = t.snapshot_date AND g.term = t.term
        WHERE t.kind = 'artist' AND t.term = ? AND t.snapshot_date = ?
        """,
        [term, snap],
    ).fetchone()
    return {"artists": int(total), "with_genres": int(tagged)}


def artist_genre_graph(
    con: duckdb.DuckDBPyConnection,
    term: str,
    snapshot_date: date | None = None,
    top_n: int = 30,
    min_artists: int = 2,
) -> nx.Graph:
    """Bipartite graph of your top ``top_n`` artists and their genres.

    Only genres shared by at least ``min_artists`` of those artists are kept (``min_artists=1`` keeps
    all), and artists left without any genre are dropped. Node attributes: ``type`` ('artist'|'genre'),
    ``label``, ``family``, ``rank`` (artists), ``weight`` (artist: ``TOP_LIMIT + 1 - rank``; genre: number
    of connected artists).
    """
    snap = _resolve_snapshot(con, "artist", term, snapshot_date)
    rows = _df(
        con,
        """
        WITH g AS (
            SELECT artist_id, artist_name, rank, genre, family FROM livetop_artist_genres
            WHERE term = ? AND snapshot_date = ? AND rank <= ?
        ), keep AS (
            SELECT genre FROM g GROUP BY genre HAVING count(DISTINCT artist_id) >= ?
        )
        SELECT g.* FROM g JOIN keep USING (genre) ORDER BY rank, genre
        """,
        [term, snap, top_n, max(min_artists, 1)],
    )
    graph = nx.Graph()
    for r in rows.itertuples(index=False):
        a, gn = f"artist:{r.artist_id}", f"genre:{r.genre}"
        graph.add_node(a, type="artist", label=r.artist_name, rank=int(r.rank), weight=TOP_LIMIT + 1 - r.rank)
        graph.add_node(gn, type="genre", label=r.genre, family=r.family)
        graph.add_edge(a, gn)
    for n, attrs in graph.nodes(data=True):
        if attrs["type"] == "genre":
            attrs["weight"] = graph.degree(n)
    return graph


def graph_layout(graph: nx.Graph, seed: int = 7) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Spring layout -> (nodes, edges) frames ready for Plotly scatter traces.

    nodes: id, type, label, family, rank, weight, degree, neighbors, x, y.
    edges: source, target, x0, y0, x1, y1.
    """
    node_cols = ["id", "type", "label", "family", "rank", "weight", "degree", "neighbors", "x", "y"]
    edge_cols = ["source", "target", "x0", "y0", "x1", "y1"]
    if graph.number_of_nodes() == 0:
        return pd.DataFrame(columns=node_cols), pd.DataFrame(columns=edge_cols)
    # A virtual hub weakly tied to every node acts as gravity, so small disconnected components stay
    # near the main one instead of being pushed to the edges of the canvas.
    hub = object()
    layout_graph = nx.Graph()
    layout_graph.add_edges_from(graph.edges(), weight=1.0)
    layout_graph.add_nodes_from(graph.nodes())
    layout_graph.add_edges_from(((hub, n) for n in graph.nodes()), weight=0.02)
    k = 1.5 / max(graph.number_of_nodes(), 1) ** 0.5
    pos = nx.spring_layout(layout_graph, k=k, iterations=200, seed=seed, weight="weight")
    nodes = pd.DataFrame(
        [
            {
                "id": n,
                "type": a["type"],
                "label": a["label"],
                "family": a.get("family"),
                "rank": a.get("rank"),
                "weight": a["weight"],
                "degree": graph.degree(n),
                "neighbors": sorted(graph.nodes[m]["label"] for m in graph.neighbors(n)),
                "x": float(pos[n][0]),
                "y": float(pos[n][1]),
            }
            for n, a in graph.nodes(data=True)
        ],
        columns=node_cols,
    )
    edges = pd.DataFrame(
        [
            {"source": u, "target": v, "x0": pos[u][0], "y0": pos[u][1], "x1": pos[v][0], "y1": pos[v][1]}
            for u, v in graph.edges()
        ],
        columns=edge_cols,
    )
    return nodes, edges


def term_ranks(con: duckdb.DuckDBPyConnection, kind: str, snapshot_date: date | None = None) -> pd.DataFrame:
    """One row per item in any term of a snapshot, with its rank in each term (NaN when absent)."""
    snap = _resolve_snapshot(con, kind, None, snapshot_date)
    return _df(
        con,
        """
        SELECT item_id, any_value(name) AS name,
               min(rank) FILTER (WHERE term = 'long_term')   AS rank_long,
               min(rank) FILTER (WHERE term = 'medium_term') AS rank_medium,
               min(rank) FILTER (WHERE term = 'short_term')  AS rank_short
        FROM livetop_items
        WHERE kind = ? AND snapshot_date = ?
        GROUP BY item_id
        ORDER BY rank_long NULLS LAST, rank_medium NULLS LAST, rank_short NULLS LAST
        """,
        [kind, snap],
    )


_PAIRS = [("long", "short"), ("long", "medium"), ("medium", "short")]


def taste_drift(con: duckdb.DuckDBPyConnection, kind: str, snapshot_date: date | None = None) -> pd.DataFrame:
    """How much of one term's list survives in a more recent term, for one snapshot.

    Rows: long->short, long->medium, medium->short with ``n_base`` (size of the older list), ``n_persist``
    (how many of them are also in the newer list), ``persist_share`` and the Jaccard index of the two lists.
    """
    ranks = term_ranks(con, kind, snapshot_date)
    out = []
    for base, newer in _PAIRS:
        b, n = ranks[f"rank_{base}"].notna(), ranks[f"rank_{newer}"].notna()
        n_base, n_persist, union = int(b.sum()), int((b & n).sum()), int((b | n).sum())
        out.append(
            {
                "from_term": base,
                "to_term": newer,
                "n_base": n_base,
                "n_persist": n_persist,
                "persist_share": n_persist / n_base if n_base else float("nan"),
                "jaccard": n_persist / union if union else float("nan"),
            }
        )
    return pd.DataFrame(out)


def drift_over_time(con: duckdb.DuckDBPyConnection, kind: str) -> pd.DataFrame:
    """Per snapshot: share of the long-term list that is also in the short- and medium-term lists."""
    return _df(
        con,
        """
        WITH t AS (
            SELECT snapshot_date, item_id,
                   bool_or(term = 'long_term')   AS in_long,
                   bool_or(term = 'medium_term') AS in_medium,
                   bool_or(term = 'short_term')  AS in_short
            FROM api_top_items WHERE kind = ?
            GROUP BY snapshot_date, item_id
        )
        SELECT snapshot_date,
               count(*) FILTER (WHERE in_long) AS n_long,
               count(*) FILTER (WHERE in_long AND in_short)  / nullif(count(*) FILTER (WHERE in_long), 0)
                   AS long_in_short,
               count(*) FILTER (WHERE in_long AND in_medium) / nullif(count(*) FILTER (WHERE in_long), 0)
                   AS long_in_medium
        FROM t
        GROUP BY snapshot_date
        HAVING count(*) FILTER (WHERE in_long) > 0
        ORDER BY snapshot_date
        """,
        [kind],
    )
