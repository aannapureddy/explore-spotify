"""Playlist Analyzer (page 41): playlist overview, per-playlist composition, duplicates, overlap (UpSet and
pairwise Jaccard) and "playlist doctor" suggestions.

Reads the PRIVATE marts ``playlists_entries`` / ``playlists_summary`` (``sql/marts/41_playlists__*.sql``),
built on the live Web API tables. Every function takes a DuckDB connection (or plain DataFrames) and returns
pandas objects so it can be unit-tested on fixtures.

Two ways to say "the same track" (``key``):

* ``"song"``  - normalised primary artist + title (``norm_title`` drops "feat." credits and remaster /
  radio-edit suffixes), so the same recording saved from another album or market counts once;
* ``"track"`` - the exact Spotify track id (local files: title + artist).
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta

import duckdb
import numpy as np
import pandas as pd

KEYS: dict[str, str] = {"song": "song_key", "track": "track_key"}
KEY_LABELS: dict[str, str] = {
    "song": "Same song (title + artist)",
    "track": "Exact track id",
}
SCOPES: dict[str, str] = {"all": "All playlists", "mine": "Owned by me", "followed": "Followed"}
FEATURES = [
    "danceability",
    "energy",
    "speechiness",
    "acousticness",
    "instrumentalness",
    "liveness",
    "valence",
]
MIN_ADDED_AT = "2006-01-01"  # Spotify reports 1970-01-01 for entries of very old playlists
UPSET_MAX_SETS = 6


def _df(con: duckdb.DuckDBPyConnection, sql: str, params: list | None = None) -> pd.DataFrame:
    return con.execute(sql, params or []).df()


def _key(key: str) -> str:
    if key not in KEYS:
        raise ValueError(f"key must be one of {list(KEYS)}")
    return KEYS[key]


# --------------------------------------------------------------------------------------------- overview


def owners(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Playlist owners with how many of your synced playlists each owns (most first)."""
    return _df(
        con,
        """
        SELECT owner_id, coalesce(max(owner_name), owner_id) AS owner_name, count(*) AS n_playlists
        FROM playlists WHERE owner_id IS NOT NULL
        GROUP BY owner_id
        ORDER BY n_playlists DESC, owner_id
        """,
    )


def guess_me(con: duckdb.DuckDBPyConnection) -> str | None:
    """Best guess of your own user id: the owner of most synced playlists (Spotify's own account last),
    ties broken by who added the most entries. The API tables do not store the logged-in user."""
    row = con.execute(
        """
        WITH adds AS (SELECT added_by, count(*) AS n FROM playlist_tracks GROUP BY added_by)
        SELECT p.owner_id
        FROM playlists p LEFT JOIN adds a ON a.added_by = p.owner_id
        WHERE p.owner_id IS NOT NULL
        GROUP BY p.owner_id
        ORDER BY (p.owner_id = 'spotify'), count(*) DESC, max(coalesce(a.n, 0)) DESC, p.owner_id
        LIMIT 1
        """
    ).fetchone()
    return row[0] if row else None


def overview(con: duckdb.DuckDBPyConnection, me: str | None = None, scope: str = "all") -> pd.DataFrame:
    """One row per playlist (``playlists_summary``) plus ``is_mine``; ``scope`` is all / mine / followed."""
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {list(SCOPES)}")
    df = _df(
        con,
        """
        SELECT *, coalesce(owner_id = ?::VARCHAR, false) AS is_mine,
               round(duration_ms / 3600000.0, 2) AS duration_h
        FROM playlists_summary
        ORDER BY n_tracks DESC, name, playlist_id
        """,
        [me],
    )
    if scope == "mine":
        df = df[df["is_mine"]]
    elif scope == "followed":
        df = df[~df["is_mine"]]
    return df.reset_index(drop=True)


def playlist_names(con: duckdb.DuckDBPyConnection) -> dict[str, str]:
    """playlist_id -> display name (duplicate names get the owner appended)."""
    df = _df(con, "SELECT playlist_id, coalesce(name, playlist_id) AS name, owner_name FROM playlists")
    dupes = df["name"].duplicated(keep=False)
    labels = df["name"].where(~dupes, df["name"] + " (" + df["owner_name"].fillna("?") + ")")
    # Still ambiguous (same name + owner): add a short id.
    still = labels.duplicated(keep=False)
    labels = labels.where(~still, labels + " · " + df["playlist_id"].str[:6])
    return dict(zip(df["playlist_id"], labels, strict=True))


# --------------------------------------------------------------------------------------------- per playlist


def entries(con: duckdb.DuckDBPyConnection, playlist_id: str) -> pd.DataFrame:
    """The playlist's entries in order, with metadata and how they resolved to audio features."""
    return _df(
        con,
        """
        SELECT position, track_name, array_to_string(artist_names, ', ') AS artists, album_name,
               duration_ms, added_at, added_by, release_year, explicit, is_local, match_method, track_id
        FROM playlists_entries WHERE playlist_id = ?
        ORDER BY position
        """,
        [playlist_id],
    )


def added_timeline(con: duckdb.DuckDBPyConnection, playlist_id: str) -> pd.DataFrame:
    """Entries added per calendar month (UTC). Bogus 1970 timestamps of old playlists are skipped."""
    return _df(
        con,
        f"""
        SELECT date_trunc('month', timezone('UTC', added_at))::DATE AS month, count(*) AS n_added
        FROM playlists_entries
        WHERE playlist_id = ? AND added_at >= TIMESTAMPTZ '{MIN_ADDED_AT}'
        GROUP BY 1 ORDER BY 1
        """,
        [playlist_id],
    )


def top_artists(con: duckdb.DuckDBPyConnection, playlist_id: str, n: int = 15) -> pd.DataFrame:
    """Most frequent credited artists (every credited artist counts) with their share of entries."""
    return _df(
        con,
        """
        WITH e AS (SELECT position, unnest(artist_names) AS artist
                   FROM playlists_entries WHERE playlist_id = ?),
        tot AS (SELECT count(*) AS n FROM playlists_entries WHERE playlist_id = ?)
        SELECT * FROM (
            SELECT artist, count(DISTINCT position) AS n_tracks,
                   count(DISTINCT position) / max(tot.n) AS share
            FROM e, tot
            WHERE artist IS NOT NULL AND artist <> ''
            GROUP BY artist
        ) ORDER BY n_tracks DESC, artist
        LIMIT ?
        """,
        [playlist_id, playlist_id, n],
    )


def top_genres(
    con: duckdb.DuckDBPyConnection, playlist_id: str, n: int = 15, source: str = "artists"
) -> pd.DataFrame:
    """Genres by number of entries. ``source="artists"``: Spotify artist genres (``artist_genres`` +
    ``api_artists``, needs ``explore-spotify api enrich artists``); ``"features"``: genres of the resolved
    features-dataset track (114 coarse genres)."""
    if source == "artists":
        eg = """
            WITH e AS (SELECT position, unnest(artist_ids) AS artist_id FROM playlists_entries
                       WHERE playlist_id = ?),
            g AS (SELECT artist_id, lower(genre) AS genre FROM artist_genres
                  UNION SELECT artist_id, lower(unnest(genres)) FROM api_artists),
            eg AS (SELECT DISTINCT e.position, g.genre FROM e JOIN g USING (artist_id) WHERE g.genre <> '')
        """
    elif source == "features":
        eg = """
            WITH eg AS (SELECT DISTINCT position, unnest(feature_genres) AS genre FROM playlists_entries
                        WHERE playlist_id = ?)
        """
    else:
        raise ValueError("source must be 'artists' or 'features'")
    return _df(
        con,
        eg
        + """
        , tot AS (SELECT count(*) AS n FROM playlists_entries WHERE playlist_id = ?)
        SELECT * FROM (
            SELECT genre, count(*) AS n_tracks, count(*) / max(tot.n) AS share
            FROM eg, tot WHERE genre IS NOT NULL
            GROUP BY genre
        ) ORDER BY n_tracks DESC, genre
        LIMIT ?
        """,
        [playlist_id, playlist_id, n],
    )


def release_years(con: duckdb.DuckDBPyConnection, playlist_id: str) -> pd.DataFrame:
    """Entries per release year (from ``api_tracks.release_date``)."""
    return _df(
        con,
        """
        SELECT release_year, count(*) AS n_tracks FROM playlists_entries
        WHERE playlist_id = ? AND release_year IS NOT NULL
        GROUP BY 1 ORDER BY 1
        """,
        [playlist_id],
    )


def durations(con: duckdb.DuckDBPyConnection, playlist_id: str) -> pd.DataFrame:
    """Track length in minutes per entry."""
    return _df(
        con,
        """
        SELECT position, track_name, artist_name, duration_ms / 60000.0 AS minutes
        FROM playlists_entries WHERE playlist_id = ? AND duration_ms IS NOT NULL
        ORDER BY position
        """,
        [playlist_id],
    )


def explicit_counts(con: duckdb.DuckDBPyConnection, playlist_id: str) -> dict[str, int]:
    """{"explicit": n, "clean": n, "unknown": n}."""
    rows = con.execute(
        """
        SELECT CASE WHEN explicit THEN 'explicit' WHEN NOT explicit THEN 'clean' ELSE 'unknown' END, count(*)
        FROM playlists_entries WHERE playlist_id = ? GROUP BY 1
        """,
        [playlist_id],
    ).fetchall()
    return {"explicit": 0, "clean": 0, "unknown": 0} | dict(rows)


def feature_profile(con: duckdb.DuckDBPyConnection, playlist_ids: list[str] | None = None) -> pd.Series:
    """Mean audio features over the distinct resolved tracks of the given playlists (None = all of them,
    i.e. your library profile). Index: ``FEATURES`` + ``n_tracks``."""
    cols = ", ".join(FEATURES)
    avgs = ", ".join(f"avg({f}) AS {f}" for f in FEATURES)
    row = _df(
        con,
        f"""
        WITH t AS (
            SELECT DISTINCT features_track_id, {cols} FROM playlists_entries
            WHERE features_track_id IS NOT NULL
              AND (?::VARCHAR[] IS NULL OR list_contains(?::VARCHAR[], playlist_id))
        )
        SELECT {avgs}, count(*) AS n_tracks FROM t
        """,
        [playlist_ids, playlist_ids],
    )
    return row.iloc[0]


def history_profile(con: duckdb.DuckDBPyConnection) -> pd.Series:
    """Mean audio features over the distinct resolved tracks you streamed (>= 30 s), from
    ``plays_enriched``."""
    avgs = ", ".join(f"avg({f}) AS {f}" for f in FEATURES)
    cols = ", ".join(FEATURES)
    return _df(
        con,
        f"""
        WITH t AS (
            SELECT DISTINCT features_track_id, {cols} FROM plays_enriched
            WHERE features_track_id IS NOT NULL AND ms_played >= 30000
        )
        SELECT {avgs}, count(*) AS n_tracks FROM t
        """,
    ).iloc[0]


# --------------------------------------------------------------------------------------------- duplicates


def within_duplicates(con: duckdb.DuckDBPyConnection, playlist_id: str | None = None) -> pd.DataFrame:
    """Duplicates inside a playlist (all playlists when ``playlist_id`` is None).

    ``kind`` = ``"same track id"`` (the same entry added twice) or ``"same song, different id"`` (one
    song saved under several track ids, e.g. single + album version or a remaster)."""
    return _df(
        con,
        """
        WITH e AS (SELECT * FROM playlists_entries WHERE ?::VARCHAR IS NULL OR playlist_id = ?),
        d AS (
            SELECT playlist_id, 'same track id' AS kind, track_key AS dup_key,
                   min(track_name) AS title, min(artist_name) AS artist, count(*) AS n_entries,
                   list(position ORDER BY position) AS positions,
                   list(DISTINCT track_name ORDER BY track_name) AS versions
            FROM e GROUP BY playlist_id, track_key HAVING count(*) > 1
            UNION ALL
            SELECT playlist_id, 'same song, different id', song_key,
                   min(track_name), min(artist_name), count(*),
                   list(position ORDER BY position),
                   list(DISTINCT track_name ORDER BY track_name)
            FROM e GROUP BY playlist_id, song_key HAVING count(DISTINCT track_key) > 1
        )
        SELECT * FROM (
            SELECT p.name AS playlist, p.owner_id, p.collaborative, d.*
            FROM d JOIN playlists p USING (playlist_id)
        ) ORDER BY playlist, kind, n_entries DESC, title
        """,
        [playlist_id, playlist_id],
    )


def cross_duplicates(
    con: duckdb.DuckDBPyConnection,
    key: str = "song",
    min_playlists: int = 2,
    playlist_ids: list[str] | None = None,
) -> pd.DataFrame:
    """Tracks that appear in at least ``min_playlists`` different playlists (optionally among a subset)."""
    k = _key(key)
    return _df(
        con,
        f"""
        WITH m AS (
            SELECT DISTINCT e.playlist_id, e.{k} AS item_key, coalesce(p.name, e.playlist_id) AS name
            FROM playlists_entries e JOIN playlists p USING (playlist_id)
            WHERE ?::VARCHAR[] IS NULL OR list_contains(?::VARCHAR[], e.playlist_id)
        ),
        t AS (SELECT {k} AS item_key, min(track_name) AS title, min(artist_name) AS artist
              FROM playlists_entries GROUP BY 1)
        SELECT * FROM (
            SELECT m.item_key, t.title, t.artist, count(*) AS n_playlists,
                   list(m.name ORDER BY m.name) AS playlists
            FROM m JOIN t USING (item_key)
            GROUP BY m.item_key, t.title, t.artist
            HAVING count(*) >= ?
        ) ORDER BY n_playlists DESC, title, item_key
        """,
        [playlist_ids, playlist_ids, min_playlists],
    )


# --------------------------------------------------------------------------------------------- overlap


def membership(con: duckdb.DuckDBPyConnection, playlist_ids: list[str], key: str = "song") -> pd.DataFrame:
    """Distinct (playlist_id, item_key) pairs for the given playlists, with a title / artist per item."""
    k = _key(key)
    return _df(
        con,
        f"""
        SELECT playlist_id, {k} AS item_key, min(track_name) AS title, min(artist_name) AS artist
        FROM playlists_entries WHERE list_contains(?::VARCHAR[], playlist_id)
        GROUP BY 1, 2 ORDER BY 1, 2
        """,
        [list(playlist_ids)],
    )


def upset(
    members: pd.DataFrame, playlist_ids: list[str], max_intersections: int | None = None
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """UpSet decomposition of the sets in ``members`` (output of :func:`membership`).

    Returns ``(intersections, set_sizes, items)``:

    * ``intersections`` - one row per non-empty EXCLUSIVE intersection: ``members`` (tuple of playlist ids
      in ``playlist_ids`` order), ``degree`` and ``size``; largest first;
    * ``set_sizes`` - ``playlist_id``, ``size``;
    * ``items`` - ``item_key``, ``title``, ``artist``, ``members`` per item.
    """
    order = {pid: i for i, pid in enumerate(playlist_ids)}
    m = members[members["playlist_id"].isin(order)]
    if m.empty:
        empty = pd.DataFrame(columns=["members", "degree", "size"])
        return (
            empty,
            pd.DataFrame({"playlist_id": playlist_ids, "size": 0}),
            pd.DataFrame(columns=["item_key", "title", "artist", "members"]),
        )
    items = (
        m.groupby("item_key", sort=True)
        .agg(
            title=("title", "first"),
            artist=("artist", "first"),
            members=("playlist_id", lambda s: tuple(sorted(set(s), key=order.__getitem__))),
        )
        .reset_index()
    )
    counts = Counter(items["members"])
    inter = pd.DataFrame(
        [{"members": sig, "degree": len(sig), "size": n} for sig, n in counts.items()],
    )
    # Largest first; ties: lower degree first, then playlist order.
    inter["_order"] = inter["members"].map(lambda sig: tuple(order[p] for p in sig))
    inter = inter.sort_values(["size", "degree", "_order"], ascending=[False, True, True]).drop(
        columns="_order"
    )
    if max_intersections:
        inter = inter.head(max_intersections)
    sizes = (
        m.groupby("playlist_id")["item_key"]
        .nunique()
        .reindex(playlist_ids, fill_value=0)
        .rename("size")
        .rename_axis("playlist_id")
        .reset_index()
    )
    return inter.reset_index(drop=True), sizes, items


def pair_overlap(
    con: duckdb.DuckDBPyConnection, key: str = "song", playlist_ids: list[str] | None = None
) -> pd.DataFrame:
    """Every ordered pair of playlists sharing at least one item (diagonal included).

    Columns: ``a``, ``b``, ``shared``, ``size_a``, ``size_b``, ``jaccard`` = shared / |a ∪ b| and
    ``a_in_b`` = shared / size_a (how much of ``a`` is also in ``b``)."""
    k = _key(key)
    return _df(
        con,
        f"""
        WITH m AS (
            SELECT DISTINCT playlist_id, {k} AS item_key FROM playlists_entries
            WHERE ?::VARCHAR[] IS NULL OR list_contains(?::VARCHAR[], playlist_id)
        ),
        sz AS (SELECT playlist_id, count(*) AS n FROM m GROUP BY 1),
        pairs AS (
            SELECT x.playlist_id AS a, y.playlist_id AS b, count(*) AS shared
            FROM m x JOIN m y ON x.item_key = y.item_key
            GROUP BY 1, 2
        )
        SELECT p.a, p.b, p.shared, sa.n AS size_a, sb.n AS size_b,
               p.shared / (sa.n + sb.n - p.shared) AS jaccard,
               p.shared / sa.n AS a_in_b
        FROM pairs p JOIN sz sa ON sa.playlist_id = p.a JOIN sz sb ON sb.playlist_id = p.b
        ORDER BY p.a, p.b
        """,
        [playlist_ids, playlist_ids],
    )


def jaccard_matrix(pairs: pd.DataFrame, playlist_ids: list[str], cluster: bool = True) -> pd.DataFrame:
    """Square Jaccard matrix (playlists without items get 0, diagonal 1 for non-empty playlists).

    With ``cluster=True`` rows/columns are reordered by average-linkage hierarchical clustering so similar
    playlists sit next to each other."""
    p = pairs[pairs["a"].isin(playlist_ids) & pairs["b"].isin(playlist_ids)]
    mat = (
        p.pivot_table(index="a", columns="b", values="jaccard", aggfunc="first")
        .reindex(index=playlist_ids, columns=playlist_ids)
        .fillna(0.0)
        .astype(float)
    )
    if cluster and len(playlist_ids) > 2:
        from scipy.cluster.hierarchy import leaves_list, linkage
        from scipy.spatial.distance import squareform

        dist = 1.0 - mat.to_numpy()
        dist = (dist + dist.T) / 2
        np.fill_diagonal(dist, 0.0)
        order = leaves_list(linkage(squareform(np.clip(dist, 0, 1), checks=False), method="average"))
        ids = [playlist_ids[i] for i in order]
        mat = mat.reindex(index=ids, columns=ids)
    mat.index.name, mat.columns.name = None, None
    return mat


# --------------------------------------------------------------------------------------------- doctor


def contained_playlists(pairs: pd.DataFrame, threshold: float = 0.8, min_size: int = 3) -> pd.DataFrame:
    """Pairs where at least ``threshold`` of playlist ``a`` (with >= ``min_size`` items) is also in ``b``."""
    c = pairs[(pairs["a"] != pairs["b"]) & (pairs["size_a"] >= min_size) & (pairs["a_in_b"] >= threshold)]
    c = c.assign(identical=(c["shared"] == c["size_a"]) & (c["shared"] == c["size_b"]))
    return c.sort_values(["a_in_b", "size_a", "a", "b"], ascending=[False, False, True, True]).reset_index(
        drop=True
    )


def doctor(
    con: duckdb.DuckDBPyConnection,
    me: str | None,
    key: str = "song",
    min_playlists: int = 3,
    threshold: float = 0.8,
    stale_years: float = 2.0,
    now: datetime | None = None,
) -> dict[str, pd.DataFrame]:
    """Every "playlist doctor" check as a DataFrame (empty = nothing to fix). Keys, in display order:

    ``exact_dupes``  the same track added twice to one playlist you can edit
    ``song_dupes``   one song under several track ids in one playlist you can edit
    ``spread``       tracks that sit in ``min_playlists``+ playlists
    ``contained``    playlists whose items are >= ``threshold`` inside another playlist
    ``unreadable``   playlists Spotify reports tracks for but none were synced (fetch failed / unavailable)
    ``stale``        your own playlists with nothing added for ``stale_years`` years
    """
    names = playlist_names(con)
    ov = overview(con, me)
    editable = set(ov.loc[ov["is_mine"] | ov["collaborative"].fillna(False).astype(bool), "playlist_id"])

    dup = within_duplicates(con)
    dup = dup[dup["playlist_id"].isin(editable)]
    exact = dup[dup["kind"] == "same track id"].reset_index(drop=True)
    song = dup[dup["kind"] != "same track id"].reset_index(drop=True)

    pairs = pair_overlap(con, key)
    contained = contained_playlists(pairs, threshold)
    contained = contained.assign(
        playlist=contained["a"].map(names),
        contained_in=contained["b"].map(names),
        mine=contained["a"].isin(set(ov.loc[ov["is_mine"], "playlist_id"])),
    )[["playlist", "contained_in", "a_in_b", "shared", "size_a", "size_b", "identical", "mine", "a", "b"]]

    unreadable = ov[(ov["n_tracks"] == 0) & (ov["tracks_total"].fillna(0) > 0)][
        ["name", "owner_name", "tracks_total", "playlist_id"]
    ].reset_index(drop=True)

    now = now or datetime.now(UTC)
    cutoff = pd.Timestamp(now - timedelta(days=365.25 * stale_years))
    last = pd.to_datetime(ov["last_added"], utc=True)
    stale = ov[ov["is_mine"] & last.notna() & (last < cutoff)][
        ["name", "n_tracks", "last_added", "playlist_id"]
    ].sort_values("last_added")

    return {
        "exact_dupes": exact,
        "song_dupes": song,
        "spread": cross_duplicates(con, key, min_playlists),
        "contained": contained,
        "unreadable": unreadable,
        "stale": stale.reset_index(drop=True),
    }
