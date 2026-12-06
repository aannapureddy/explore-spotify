"""Song Similarity (page 22): "songs like X" by cosine similarity over standardised audio features.

Reads the public mart ``songsim_vectors`` (one row per features track with ``vec FLOAT[12]``, see
``sql/marts/22_songsim__vectors.sql``) and ``songsim_feature_stats``. Nearest neighbours are an exact
scan with DuckDB's ``array_cosine_similarity`` (~90k vectors: tens of milliseconds, so no ANN index).

Feature weights are applied by multiplying each dimension of *both* the query and every candidate
vector, i.e. a weighted cosine similarity; a weight of 0 removes the feature. The personal
"more like my top tracks" helpers read the private ``plays_enriched`` view at query time and never
write anything.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import duckdb
import numpy as np
import pandas as pd

DIM = 12
# Vector dimensions in order (must match the mart). Each maps to a weight group (a slider).
VECTOR_DIMS: list[tuple[str, str]] = [
    ("danceability", "danceability"),
    ("energy", "energy"),
    ("loudness", "loudness"),
    ("speechiness", "speechiness"),
    ("acousticness", "acousticness"),
    ("instrumentalness", "instrumentalness"),
    ("liveness", "liveness"),
    ("valence", "valence"),
    ("tempo", "tempo"),
    ("key_sin", "key"),
    ("key_cos", "key"),
    ("mode", "mode"),
]
# Weight groups (sliders) -> display label.
FEATURES: dict[str, str] = {
    "danceability": "Danceability",
    "energy": "Energy",
    "loudness": "Loudness",
    "speechiness": "Speechiness",
    "acousticness": "Acousticness",
    "instrumentalness": "Instrumentalness",
    "liveness": "Liveness",
    "valence": "Valence",
    "tempo": "Tempo",
    "key": "Key (circle of fifths)",
    "mode": "Mode (major/minor)",
}
# Key and mode are opt-in: by default similarity is about sound, not harmony.
DEFAULT_WEIGHTS: dict[str, float] = {f: (0.0 if f in ("key", "mode") else 1.0) for f in FEATURES}
# Features explained as z-score differences (key is circular, so it is described in words instead).
EXPLAIN_FEATURES = [f for f in FEATURES if f != "key"]
# Radar axes: 0..1 features as-is, tempo and loudness min-max scaled over the dataset.
RADAR_FEATURES = [
    "danceability",
    "energy",
    "valence",
    "acousticness",
    "instrumentalness",
    "speechiness",
    "liveness",
    "tempo",
    "loudness",
]
KEY_NAMES = ["C", "C♯/D♭", "D", "D♯/E♭", "E", "F", "F♯/G♭", "G", "G♯/A♭", "A", "A♯/B♭", "B"]
METRICS: dict[str, str] = {
    "cosine": "Cosine similarity (same direction)",
    "euclidean": "Euclidean distance (same place)",
}


@dataclass(frozen=True)
class Filters:
    """Candidate filters. ``genres``/``exclude_artist_ids`` empty = no restriction."""

    genres: tuple[str, ...] = ()
    exclude_artist_ids: tuple[str, ...] = ()
    popularity: tuple[int, int] | None = None


# ---------------------------------------------------------------------------------------- helpers


def weight_vector(weights: Mapping[str, float] | None = None) -> np.ndarray:
    """Per-dimension multipliers from per-feature weights (missing features use the defaults)."""
    w = {**DEFAULT_WEIGHTS, **dict(weights or {})}
    bad = set(w) - set(FEATURES)
    if bad:
        raise ValueError(f"unknown feature(s): {sorted(bad)}")
    return np.array([float(w[group]) for _, group in VECTOR_DIMS], dtype=np.float64)


def _as_matrix(col: pd.Series) -> np.ndarray:
    if len(col) == 0:
        return np.zeros((0, DIM))
    return np.vstack([np.asarray(v, dtype=np.float64) for v in col])


def key_name(key: float | int | None, mode: float | int | None = None) -> str:
    if key is None or pd.isna(key) or not 0 <= int(key) <= 11:
        return "?"
    suffix = "" if mode is None or pd.isna(mode) else (" major" if int(mode) == 1 else " minor")
    return KEY_NAMES[int(key)] + suffix


# ------------------------------------------------------------------------------------------ lookup


def search_tracks(con: duckdb.DuckDBPyConnection, text: str = "", limit: int = 50) -> pd.DataFrame:
    """Tracks whose title + artists contain every word of ``text`` (accent/case-insensitive).

    One row per song (duplicates across albums collapsed to the most popular id), most popular first.
    An empty ``text`` returns the most popular songs.
    """
    tokens = [t for t in " ".join(text.lower().split()).split(" ") if t]
    where = " AND ".join(
        "contains(lower(strip_accents(name || ' ' || artists)), strip_accents(?))" for _ in tokens
    )
    sql = f"""
        SELECT track_id, name, artists, genres, popularity
        FROM songsim_vectors
        {"WHERE " + where if where else ""}
        QUALIFY row_number() OVER (PARTITION BY song_key ORDER BY popularity DESC NULLS LAST, track_id) = 1
        ORDER BY popularity DESC NULLS LAST, name, track_id
        LIMIT {int(limit)}
    """
    return con.execute(sql, tokens).df()


def tracks(con: duckdb.DuckDBPyConnection, track_ids: Sequence[str]) -> pd.DataFrame:
    """Rows of ``songsim_vectors`` for the given ids, in the given order (unknown ids are dropped)."""
    if not track_ids:
        return con.execute("SELECT * FROM songsim_vectors LIMIT 0").df()
    df = con.execute(
        "SELECT * FROM songsim_vectors WHERE track_id IN (SELECT unnest(?::VARCHAR[]))", [list(track_ids)]
    ).df()
    order = {t: i for i, t in enumerate(track_ids)}
    return df.sort_values("track_id", key=lambda s: s.map(order)).reset_index(drop=True)


def centroid(seeds: pd.DataFrame) -> np.ndarray:
    """Mean standardised vector of the seed rows (unweighted)."""
    m = _as_matrix(seeds["vec"])
    return m.mean(axis=0) if len(m) else np.zeros(DIM)


# ---------------------------------------------------------------------------------- nearest search


def nearest(
    con: duckdb.DuckDBPyConnection,
    query_vec: Sequence[float] | np.ndarray,
    k: int = 20,
    weights: Mapping[str, float] | None = None,
    filters: Filters | None = None,
    exclude_track_ids: Sequence[str] = (),
    exclude_song_keys: Sequence[str] = (),
    metric: str = "cosine",
) -> pd.DataFrame:
    """Top-``k`` tracks nearest to ``query_vec`` (a standardised FLOAT[12]), weights applied to both.

    ``metric='cosine'`` ranks by ``array_cosine_similarity`` (highest first; direction only, so a more
    extreme track pointing the same way scores as high as a close one); ``'euclidean'`` ranks by
    ``array_distance`` (smallest first). Both scores are returned as ``similarity`` (cosine, -1..1)
    and ``distance``. One row per song (``song_key``); ties by popularity. Also returns the display
    columns, the raw features and ``vec``.
    """
    if metric not in METRICS:
        raise ValueError(f"metric must be one of {list(METRICS)}")
    w = weight_vector(weights)
    q = np.asarray(query_vec, dtype=np.float64) * w
    if not np.any(w) or (metric == "cosine" and not np.any(q)):
        return tracks(con, []).assign(
            similarity=pd.Series(dtype="float64"), distance=pd.Series(dtype="float64")
        )
    f = filters or Filters()
    order = "similarity DESC" if metric == "cosine" else "distance ASC"

    uniform = bool(np.all(w == 1.0))
    cand = (
        "v.vec"
        if uniform
        else "[" + ", ".join(f"v.vec[{i}] * p.w[{i}]" for i in range(1, DIM + 1)) + "]::FLOAT[12]"
    )
    where = ["NOT list_contains(p.ex_ids, v.track_id)", "NOT list_contains(p.ex_keys, v.song_key)"]
    if f.genres:
        where.append("list_has_any(v.genres, p.genres)")
    if f.exclude_artist_ids:
        where.append("NOT list_has_any(v.artist_ids, p.ex_artists)")
    if f.popularity is not None:
        where.append("coalesce(v.popularity, 0) BETWEEN p.pop_lo AND p.pop_hi")
    lo, hi = f.popularity or (0, 100)
    sql = f"""
        WITH p AS (
            SELECT ?::FLOAT[12] AS q, ?::FLOAT[12] AS w,
                   ?::VARCHAR[] AS ex_ids, ?::VARCHAR[] AS ex_keys, ?::VARCHAR[] AS genres,
                   ?::VARCHAR[] AS ex_artists, ?::INTEGER AS pop_lo, ?::INTEGER AS pop_hi
        ),
        scored AS (
            SELECT v.*, array_cosine_similarity({cand}, p.q)::DOUBLE AS similarity,
                   array_distance({cand}, p.q)::DOUBLE AS distance
            FROM songsim_vectors v, p
            WHERE {" AND ".join(where)}
        ),
        top AS (  -- over-fetch, then collapse duplicate songs (same artist + title under several ids)
            SELECT * FROM scored
            WHERE similarity IS NOT NULL AND NOT isnan(similarity)
            ORDER BY {order}, popularity DESC NULLS LAST, track_id
            LIMIT {int(k) * 5 + 50}
        )
        SELECT * FROM top
        QUALIFY row_number() OVER (PARTITION BY song_key ORDER BY {order},
                                   popularity DESC NULLS LAST, track_id) = 1
        ORDER BY {order}, popularity DESC NULLS LAST, track_id
        LIMIT {int(k)}
    """
    params = [
        q.tolist(),
        w.tolist(),
        list(exclude_track_ids),
        list(exclude_song_keys),
        list(f.genres),
        list(f.exclude_artist_ids),
        int(lo),
        int(hi),
    ]
    return con.execute(sql, params).df()


def _seed_filters(seeds: pd.DataFrame, same_genre: bool, exclude_same_artist: bool, popularity) -> Filters:
    genres = sorted({g for gs in seeds["genres"] for g in gs}) if same_genre else []
    artists = sorted({a for ids in seeds["artist_ids"] for a in ids}) if exclude_same_artist else []
    return Filters(genres=tuple(genres), exclude_artist_ids=tuple(artists), popularity=popularity)


def similar_to(
    con: duckdb.DuckDBPyConnection,
    seed_ids: Sequence[str],
    k: int = 20,
    weights: Mapping[str, float] | None = None,
    same_genre: bool = False,
    exclude_same_artist: bool = False,
    popularity: tuple[int, int] | None = None,
    metric: str = "cosine",
) -> pd.DataFrame:
    """Songs near one seed track, or near the centroid of 2-3 seeds ("blend").

    The seeds themselves (and other ids of the same songs) are excluded. ``same_genre`` keeps
    candidates sharing at least one genre with any seed; ``exclude_same_artist`` drops tracks by any
    seed artist (including features).
    """
    seeds = tracks(con, seed_ids)
    if seeds.empty:
        return nearest(con, np.zeros(DIM), k)
    return nearest(
        con,
        centroid(seeds),
        k=k,
        weights=weights,
        filters=_seed_filters(seeds, same_genre, exclude_same_artist, popularity),
        exclude_track_ids=seeds["track_id"].tolist(),
        exclude_song_keys=seeds["song_key"].tolist(),
        metric=metric,
    )


# ------------------------------------------------------------------------------- personal (private)


def my_top_tracks(con: duckdb.DuckDBPyConnection, n: int = 20) -> pd.DataFrame:
    """Your ``n`` most-streamed tracks (plays >= 30 s) that resolve to a track with audio features.

    Reads the PRIVATE ``plays_enriched`` view at query time; returns songsim rows + ``streams``.
    """
    top = con.execute(
        """
        SELECT features_track_id AS track_id, count(*) AS streams, sum(ms_played) AS ms_played
        FROM plays_enriched
        WHERE content_type = 'track' AND features_track_id IS NOT NULL AND ms_played >= 30000
        GROUP BY features_track_id
        ORDER BY streams DESC, ms_played DESC, track_id
        LIMIT ?
        """,
        [int(n)],
    ).df()
    if top.empty:
        return tracks(con, []).assign(streams=pd.Series(dtype="int64"))
    rows = tracks(con, top["track_id"].tolist())
    return rows.merge(top[["track_id", "streams"]], on="track_id", how="left")


def more_like_my_top(
    con: duckdb.DuckDBPyConnection,
    n_top: int = 20,
    k: int = 20,
    weights: Mapping[str, float] | None = None,
    popularity: tuple[int, int] | None = None,
    metric: str = "cosine",
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(your top tracks, recommendations near their centroid excluding them)."""
    top = my_top_tracks(con, n_top)
    if top.empty:
        return top, nearest(con, np.zeros(DIM), k)
    recs = nearest(
        con,
        centroid(top),
        k=k,
        weights=weights,
        filters=Filters(popularity=popularity),
        exclude_track_ids=top["track_id"].tolist(),
        exclude_song_keys=top["song_key"].tolist(),
        metric=metric,
    )
    return top, recs


# ------------------------------------------------------------------------------------- explanation


def feature_diffs(seed_vec: Sequence[float] | np.ndarray, recs: pd.DataFrame) -> pd.DataFrame:
    """Long frame (track_id, feature, label, diff): recommendation minus seed, in standard deviations.

    Covers :data:`EXPLAIN_FEATURES` (key is circular and left to :func:`explain`).
    """
    cols = ["track_id", "feature", "label", "diff"]
    if recs.empty:
        return pd.DataFrame(columns=cols)
    idx = {name: i for i, (name, _) in enumerate(VECTOR_DIMS)}
    m = _as_matrix(recs["vec"]) - np.asarray(seed_vec, dtype=np.float64)
    rows = [
        (tid, f, FEATURES[f], float(m[r, idx[f]]))
        for r, tid in enumerate(recs["track_id"])
        for f in EXPLAIN_FEATURES
    ]
    return pd.DataFrame(rows, columns=cols)


def explain(
    seed_vec: Sequence[float] | np.ndarray,
    recs: pd.DataFrame,
    weights: Mapping[str, float] | None = None,
    seed_key: tuple[int | None, int | None] | None = None,
) -> pd.Series:
    """One-line "why" per recommendation: closest weighted features and the biggest differences."""
    if recs.empty:
        return pd.Series(dtype="string")
    w = {**DEFAULT_WEIGHTS, **dict(weights or {})}
    d = feature_diffs(seed_vec, recs)
    d = d[d["feature"].map(lambda f: w[f] > 0)]
    out = []
    for tid, g in d.groupby("track_id", sort=False):
        g = g.assign(a=g["diff"].abs())
        close = g.nsmallest(2, "a")
        far = g[g["a"] >= 0.5].nlargest(2, "a")
        parts = ["same " + " & ".join(close["label"].str.lower())]
        parts += [
            f"{'more' if r.diff > 0 else 'less'} {r.label.lower()} ({r.diff:+.1f}σ)" for r in far.itertuples()
        ]
        out.append((tid, "; ".join(parts)))
    s = pd.Series(dict(out))
    if seed_key is not None and w["key"] > 0:
        seed_name = key_name(*seed_key)
        keys = recs.set_index("track_id").apply(lambda r: key_name(r["key"], r["mode"]), axis=1)
        s = s.combine(keys, lambda a, b: a if b == seed_name else f"{a}; key {b}", fill_value="")
    return recs["track_id"].map(s).fillna("").astype("string").reset_index(drop=True)


def radar_profiles(con: duckdb.DuckDBPyConnection, rows: Mapping[str, pd.DataFrame]) -> pd.DataFrame:
    """Long frame (series, feature, value 0..1, raw) for radar charts.

    ``rows`` maps a series label to songsim rows; several rows (blend seeds, your top tracks) are
    averaged into one profile. Tempo and loudness are min-max scaled over the whole dataset.
    """
    stats = con.execute("SELECT feature, min, max FROM songsim_feature_stats").df().set_index("feature")
    out = []
    for label, df in rows.items():
        if df.empty:
            continue
        for f in RADAR_FEATURES:
            raw = float(pd.to_numeric(df[f], errors="coerce").mean())
            val = raw
            if f in ("tempo", "loudness"):
                lo, hi = stats.loc[f, "min"], stats.loc[f, "max"]
                val = (raw - lo) / (hi - lo) if pd.notna(lo) and hi > lo else 0.0
            out.append((label, f, FEATURES[f], float(np.clip(val, 0, 1)), raw))
    return pd.DataFrame(out, columns=["series", "feature", "label", "value", "raw"])
