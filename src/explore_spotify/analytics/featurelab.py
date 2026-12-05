"""Audio Feature Lab (page 20): distributions, correlations, radar profiles and a PCA map.

Every function takes a DuckDB connection and returns pandas objects. They read the public marts
``featurelab_tracks`` (view), ``featurelab_genre_fingerprint`` and ``featurelab_genre_feature_stats``
(see ``sql/marts/20_featurelab__*.sql``). Feature names are validated against :data:`FEATURES` before
they are interpolated into SQL.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

import duckdb
import numpy as np
import pandas as pd

# name -> display label. Every name is a column of `featurelab_tracks`.
FEATURES: dict[str, str] = {
    "danceability": "Danceability",
    "energy": "Energy",
    "valence": "Valence",
    "acousticness": "Acousticness",
    "instrumentalness": "Instrumentalness",
    "speechiness": "Speechiness",
    "liveness": "Liveness",
    "loudness": "Loudness (dB)",
    "tempo": "Tempo (BPM)",
    "duration_min": "Duration (min)",
    "popularity": "Popularity",
}
# Features already on a 0..1 scale.
UNIT_FEATURES = [
    "danceability",
    "energy",
    "valence",
    "acousticness",
    "instrumentalness",
    "speechiness",
    "liveness",
]
# Radar axes: the 0..1 features plus tempo and loudness, min-max scaled over the whole dataset.
RADAR_FEATURES = [*UNIT_FEATURES, "tempo", "loudness"]
SCALED_FEATURES = ("tempo", "loudness")
# Inputs of the PCA map (standardised first).
PCA_FEATURES = [*UNIT_FEATURES, "loudness", "tempo"]
# Default feature set of the correlation heatmap.
CORR_FEATURES = [*UNIT_FEATURES, "loudness", "tempo", "duration_min", "popularity"]

# Curated highlight presets for the map; at most 3 genres each (scatter: max 3 hues).
GENRE_FAMILIES: dict[str, list[str]] = {
    "Metal": ["death-metal", "black-metal", "heavy-metal"],
    "Electronic": ["techno", "house", "trance"],
    "Calm": ["classical", "ambient", "sleep"],
    "Hip-hop & R&B": ["hip-hop", "r-n-b", "dancehall"],
    "Latin": ["reggaeton", "salsa", "samba"],
    "Asian pop": ["k-pop", "j-pop", "mandopop"],
    "Rock": ["rock", "punk", "grunge"],
}
OTHER = "Other"


def _check_features(features: Sequence[str]) -> list[str]:
    bad = [f for f in features if f not in FEATURES]
    if bad:
        raise ValueError(f"unknown feature(s): {bad}")
    return list(features)


def _placeholders(values: Sequence) -> str:
    return ", ".join("?" for _ in values)


# --------------------------------------------------------------------------------------------- genres


def genres(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Every genre with its track count, most tracks first."""
    return con.execute(
        "SELECT genre, n_tracks FROM featurelab_genre_fingerprint ORDER BY n_tracks DESC, genre"
    ).df()


def genre_fingerprint(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Per-genre mean of every feature (the public fingerprint mart)."""
    return con.execute("SELECT * FROM featurelab_genre_fingerprint ORDER BY genre").df()


# ------------------------------------------------------------------------------------- distributions


def feature_values(con: duckdb.DuckDBPyConnection, feature: str, genre_list: Sequence[str]) -> pd.DataFrame:
    """Long table (genre, track_id, name, artist, value) for one feature over the chosen genres.

    ``genre`` is an ordered categorical in the order of ``genre_list`` so charts keep a fixed order.
    """
    (feature,) = _check_features([feature])
    genre_list = list(dict.fromkeys(genre_list))
    if not genre_list:
        return pd.DataFrame(columns=["genre", "track_id", "name", "artist", "value"])
    df = con.execute(
        f"""
        SELECT g.genre, t.track_id, t.name, t.artist, t.{feature}::DOUBLE AS value
        FROM track_genres g JOIN featurelab_tracks t USING (track_id)
        WHERE g.genre IN ({_placeholders(genre_list)}) AND t.{feature} IS NOT NULL
        """,
        genre_list,
    ).df()
    df["genre"] = pd.Categorical(df["genre"], categories=genre_list, ordered=True)
    return df.sort_values(["genre", "value"], kind="stable").reset_index(drop=True)


def genre_ranking(con: duckdb.DuckDBPyConnection, feature: str) -> pd.DataFrame:
    """Every genre's mean, median and inter-quartile range of ``feature``, sorted by mean (descending)."""
    (feature,) = _check_features([feature])
    return con.execute(
        """
        SELECT genre, n, mean, std, q25, median, q75
        FROM featurelab_genre_feature_stats WHERE feature = ?
        ORDER BY mean DESC, genre
        """,
        [feature],
    ).df()


# -------------------------------------------------------------------------------------- correlations


def correlation_matrix(
    con: duckdb.DuckDBPyConnection,
    features: Sequence[str] = CORR_FEATURES,
    genre: str | None = None,
    method: str = "pearson",
) -> pd.DataFrame:
    """Square feature x feature correlation matrix (index and columns = feature names).

    ``genre`` restricts to tracks filed under that genre; ``method`` is ``pearson`` or ``spearman``.
    Pairs with no variance come back as NaN.
    """
    features = _check_features(features)
    if method not in ("pearson", "spearman"):
        raise ValueError("method must be 'pearson' or 'spearman'")
    if not features:
        return pd.DataFrame()
    cols = ", ".join(f"t.{f}::DOUBLE AS {f}" for f in features)
    if genre:
        df = con.execute(
            f"SELECT {cols} FROM featurelab_tracks t JOIN track_genres g USING (track_id) WHERE g.genre = ?",
            [genre],
        ).df()
    else:
        df = con.execute(f"SELECT {cols} FROM featurelab_tracks t").df()
    return df.corr(method=method)


def correlation_pairs(matrix: pd.DataFrame) -> pd.DataFrame:
    """Upper triangle of a correlation matrix as (feature_a, feature_b, r), strongest |r| first."""
    rows = [
        (a, b, matrix.loc[a, b])
        for i, a in enumerate(matrix.index)
        for b in matrix.columns[i + 1 :]
        if pd.notna(matrix.loc[a, b])
    ]
    out = pd.DataFrame(rows, columns=["feature_a", "feature_b", "r"])
    return out.reindex(out["r"].abs().sort_values(ascending=False).index).reset_index(drop=True)


# ------------------------------------------------------------------------------------------- compare


def search_tracks(con: duckdb.DuckDBPyConnection, query: str = "", limit: int = 50) -> pd.DataFrame:
    """Tracks whose name or primary artist matches ``query`` (case-insensitive), most popular first."""
    pattern = f"%{query.strip()}%"
    return con.execute(
        """
        SELECT track_id AS id, name, artist, popularity,
               name || CASE WHEN artist <> '' THEN ' — ' || artist ELSE '' END AS label
        FROM featurelab_tracks
        WHERE name ILIKE ? OR artist ILIKE ?
        ORDER BY popularity DESC NULLS LAST, name, track_id
        LIMIT ?
        """,
        [pattern, pattern, limit],
    ).df()


def search_artists(con: duckdb.DuckDBPyConnection, query: str = "", limit: int = 50) -> pd.DataFrame:
    """Artists (with at least one featured track) matching ``query``, by number of tracks."""
    pattern = f"%{query.strip()}%"
    return con.execute(
        """
        SELECT a.artist_id AS id, a.name, count(*) AS n_tracks,
               a.name || ' (' || count(*) || ' tracks)' AS label
        FROM track_artists ta
        JOIN track_features f USING (track_id)
        JOIN artists a USING (artist_id)
        WHERE a.name ILIKE ?
        GROUP BY a.artist_id, a.name
        ORDER BY n_tracks DESC, a.name, a.artist_id
        LIMIT ?
        """,
        [pattern, limit],
    ).df()


def _scale_bounds(con: duckdb.DuckDBPyConnection) -> dict[str, tuple[float, float]]:
    sel = ", ".join(f"min({f}), max({f})" for f in SCALED_FEATURES)
    row = con.execute(f"SELECT {sel} FROM track_features").fetchone()
    return {f: (row[2 * i], row[2 * i + 1]) for i, f in enumerate(SCALED_FEATURES)}


def radar_profiles(con: duckdb.DuckDBPyConnection, kind: str, ids: Sequence[str]) -> pd.DataFrame:
    """Mean radar features for up to 3 tracks / artists / genres.

    Returns one row per entity (in the order of ``ids``) with ``id``, ``label``, ``n_tracks``, the raw
    feature means and a ``<feature>_scaled`` 0..1 column for every :data:`RADAR_FEATURES` entry (tempo and
    loudness are min-max scaled over the whole features table; the others are already 0..1).
    """
    ids = list(dict.fromkeys(ids))[:3]
    cols = [*RADAR_FEATURES]
    empty = pd.DataFrame(columns=["id", "label", "n_tracks", *cols, *(f"{c}_scaled" for c in cols)])
    if not ids:
        return empty
    means = ", ".join(f"avg(t.{f}) AS {f}" for f in cols)
    ph = _placeholders(ids)
    if kind == "track":
        sql = f"""
            SELECT t.track_id AS id,
                   any_value(t.name || CASE WHEN t.artist <> '' THEN ' — ' || t.artist ELSE '' END) AS label,
                   count(*) AS n_tracks, {means}
            FROM featurelab_tracks t WHERE t.track_id IN ({ph}) GROUP BY t.track_id"""
    elif kind == "artist":
        sql = f"""
            SELECT ta.artist_id AS id, any_value(a.name) AS label, count(*) AS n_tracks, {means}
            FROM track_artists ta
            JOIN artists a USING (artist_id)
            JOIN featurelab_tracks t USING (track_id)
            WHERE ta.artist_id IN ({ph}) GROUP BY ta.artist_id"""
    elif kind == "genre":
        sql = f"""
            SELECT g.genre AS id, g.genre AS label, count(*) AS n_tracks, {means}
            FROM track_genres g JOIN featurelab_tracks t USING (track_id)
            WHERE g.genre IN ({ph}) GROUP BY g.genre"""
    else:
        raise ValueError("kind must be 'track', 'artist' or 'genre'")
    df = con.execute(sql, ids).df()
    if df.empty:
        return empty
    df = df.set_index("id").reindex([i for i in ids if i in set(df["id"])]).reset_index()
    # Disambiguate duplicate labels (e.g. two artists or recordings with the same name).
    dup = df["label"].duplicated(keep=False)
    df.loc[dup, "label"] = df.loc[dup, "label"] + " [" + df.loc[dup, "id"].str[-6:] + "]"
    bounds = _scale_bounds(con)
    for f in cols:
        if f in SCALED_FEATURES:
            lo, hi = bounds[f]
            span = (hi - lo) if hi is not None and lo is not None and hi > lo else None
            df[f"{f}_scaled"] = ((df[f] - lo) / span).clip(0, 1) if span else 0.5
        else:
            df[f"{f}_scaled"] = df[f].clip(0, 1)
    return df


# ----------------------------------------------------------------------------------------------- map


class Projection(NamedTuple):
    points: pd.DataFrame  # track_id, name, artist, genres, pc1, pc2
    loadings: pd.DataFrame  # feature, pc1, pc2 (component weights on standardised features)
    explained: tuple[float, float]  # explained-variance ratio of pc1, pc2


def pca_projection(con: duckdb.DuckDBPyConnection, features: Sequence[str] = PCA_FEATURES) -> Projection:
    """2-D PCA of every track on standardised ``features`` (fit on the full dataset, deterministic).

    Component signs are fixed so each component's largest absolute loading is positive.
    """
    from sklearn.decomposition import PCA
    from sklearn.preprocessing import StandardScaler

    features = _check_features(features)
    not_null = " AND ".join(f"{f} IS NOT NULL" for f in features)
    cols = ", ".join(f"{f}::DOUBLE AS {f}" for f in features)
    df = con.execute(
        f"""SELECT track_id, name, artist, genres, {cols}
            FROM featurelab_tracks WHERE {not_null} ORDER BY track_id"""
    ).df()
    empty_loadings = pd.DataFrame({"feature": features, "pc1": np.nan, "pc2": np.nan})
    if len(df) < 3 or len(features) < 2:
        points = df[["track_id", "name", "artist", "genres"]].assign(pc1=np.nan, pc2=np.nan)
        return Projection(points.iloc[0:0], empty_loadings, (float("nan"), float("nan")))
    x = StandardScaler().fit_transform(df[features].to_numpy())
    pca = PCA(n_components=2, svd_solver="full").fit(x)
    components = pca.components_.copy()
    for i, comp in enumerate(components):
        if comp[np.argmax(np.abs(comp))] < 0:
            components[i] = -comp
    coords = x @ components.T  # StandardScaler output is already centred
    points = df[["track_id", "name", "artist", "genres"]].assign(pc1=coords[:, 0], pc2=coords[:, 1])
    loadings = pd.DataFrame({"feature": features, "pc1": components[0], "pc2": components[1]})
    explained = (float(pca.explained_variance_ratio_[0]), float(pca.explained_variance_ratio_[1]))
    return Projection(points, loadings, explained)


def map_sample(
    con: duckdb.DuckDBPyConnection,
    points: pd.DataFrame,
    highlight: Sequence[str],
    n: int = 15_000,
    seed: int = 0,
) -> pd.DataFrame:
    """Sample ``points`` for plotting and label each with a ``group``: its first highlighted genre or Other.

    Highlighted tracks are kept preferentially (up to ``n``); the rest of the budget is a random,
    seeded sample of the other tracks. ``group`` is an ordered categorical: highlight order, then Other.
    """
    highlight = list(dict.fromkeys(highlight))[:3]
    order = [*highlight, OTHER]
    df = points.copy()
    if highlight:
        tg = con.execute(
            f"SELECT track_id, genre FROM track_genres WHERE genre IN ({_placeholders(highlight)})",
            highlight,
        ).df()
        rank = {g: i for i, g in enumerate(highlight)}
        tg["rank"] = tg["genre"].map(rank)
        first = tg.sort_values(["track_id", "rank"]).drop_duplicates("track_id").set_index("track_id")
        df["group"] = df["track_id"].map(first["genre"]).fillna(OTHER)
    else:
        df["group"] = OTHER
    hi = df[df["group"] != OTHER]
    lo = df[df["group"] == OTHER]
    if len(hi) > n:
        hi = hi.sample(n=n, random_state=seed)
    budget = max(n - len(hi), 0)
    if len(lo) > budget:
        lo = lo.sample(n=budget, random_state=seed)
    out = pd.concat([lo, hi], ignore_index=True)
    out["group"] = pd.Categorical(out["group"], categories=order, ordered=True)
    return out.sort_values("group", kind="stable", ascending=False).reset_index(drop=True)
