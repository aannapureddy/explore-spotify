"""Song Similarity (page 22): vector mart, nearest-neighbour search, explanations and the page."""

from pathlib import Path

import numpy as np
import pytest
from streamlit.testing.v1 import AppTest

from explore_spotify import db
from explore_spotify.analytics import songsim as ss
from explore_spotify.ingest import tracks

PAGE = Path(__file__).parents[1] / "src" / "explore_spotify" / "app" / "pages" / "22_Song_Similarity.py"
MARTS = ["songsim_vectors", "songsim_feature_stats"]


def tid(i: int) -> str:
    return f"SSIM{i:018d}"


SEED, SEED_DUP, TWIN, COUSIN, ROCK, QUIET, AMBIENT, CHILL, METAL, LOFI, TWIN_REM, BALLAD = (
    tid(i) for i in range(1, 13)
)


@pytest.fixture
def loaded(con, fixtures_dir):
    tracks.load(con, fixtures_dir / "songsim_tracks.csv")
    db.build_marts(con)
    return con


def _insert_plays(con, counts: dict[str, tuple[int, int]]) -> None:
    """counts: track_id -> (n plays, ms_played each). Synthetic, hand-written history."""
    i = 0
    for track_id, (n, ms) in counts.items():
        for _ in range(n):
            con.execute(
                """
                INSERT INTO plays (play_key, ts, ms_played, content_type, track_uri, track_id, track_name,
                                   artist_name)
                VALUES (?, TIMESTAMPTZ '2024-01-01 00:00:00+00' + to_minutes(?), ?, 'track', ?, ?, 'x', 'y')
                """,
                [f"p{i}", i, ms, f"spotify:track:{track_id}", track_id],
            )
            i += 1
    con.execute(
        "INSERT INTO plays (play_key, ts, ms_played, content_type, episode_name) "
        "VALUES ('ep', TIMESTAMPTZ '2024-02-01 00:00:00+00', 3600000, 'episode', 'A podcast')"
    )


def _vecs(con) -> dict[str, np.ndarray]:
    return {
        t: np.asarray(v, dtype=float)
        for t, v in con.execute("SELECT track_id, vec FROM songsim_vectors").fetchall()
    }


def _cos(a, b) -> float:
    return float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)))


# --------------------------------------------------------------------------------------------- marts


def test_marts_public_and_build_empty(con):
    vis = db.table_visibility(con)
    assert all(vis[m] == "public" for m in MARTS)
    assert db.row_count(con, "songsim_vectors") == 0
    assert ss.nearest(con, np.ones(ss.DIM)).empty
    assert ss.similar_to(con, [SEED]).empty
    assert ss.search_tracks(con, "x").empty
    top, recs = ss.more_like_my_top(con)
    assert top.empty and recs.empty


def test_vectors(loaded):
    assert db.row_count(loaded, "songsim_vectors") == 12
    typ = loaded.execute(
        "SELECT data_type FROM information_schema.columns "
        "WHERE table_name = 'songsim_vectors' AND column_name = 'vec'"
    ).fetchone()[0]
    assert typ == "FLOAT[12]"
    m = np.vstack(list(_vecs(loaded).values()))
    # z-scores: mean 0 and (population) std 1 per continuous feature + mode
    zs = m[:, [*range(9), 11]]
    assert np.allclose(zs.mean(axis=0), 0, atol=1e-5)
    assert np.allclose(zs.std(axis=0), 1, atol=1e-4)
    v = _vecs(loaded)
    # key on the circle of fifths: C at angle 0, G (key 7) one step away
    assert v[SEED][9:11] == pytest.approx([0, np.sqrt(2)], abs=1e-6)
    assert v[TWIN][9:11] == pytest.approx(
        np.sqrt(2) * np.array([np.sin(np.pi / 6), np.cos(np.pi / 6)]), abs=1e-6
    )
    row = loaded.execute(
        "SELECT artists, artist_ids, genres, song_key FROM songsim_vectors WHERE track_id = ?", [COUSIN]
    ).fetchone()
    assert row[0] == "Alpha, Gamma" and row[1] == ["name:alpha", "name:gamma"]
    assert row[2] == ["pop"]
    keys = dict(loaded.execute("SELECT track_id, song_key FROM songsim_vectors").fetchall())
    assert keys[TWIN] == keys[TWIN_REM] == "beta|twin"
    stats = loaded.execute("SELECT feature, min, max FROM songsim_feature_stats").df().set_index("feature")
    assert stats.loc["tempo", "max"] == 170.0 and len(stats) == 10


# -------------------------------------------------------------------------------------------- search


def test_search_tracks(loaded):
    s = ss.search_tracks(loaded, "  SEED alpha ")
    assert s["track_id"].tolist() == [SEED]  # duplicate id of the same song collapsed to the popular one
    assert ss.search_tracks(loaded, "twin")["track_id"].tolist() == [TWIN]
    assert ss.search_tracks(loaded, "gamma")["track_id"].tolist() == [COUSIN]  # featured artist
    everything = ss.search_tracks(loaded, "", limit=3)
    assert everything["popularity"].tolist() == [70, 60, 55]


def test_similar_to_matches_numpy(loaded):
    recs = ss.similar_to(loaded, [SEED], k=20)
    ids = recs["track_id"].tolist()
    assert ids[0] == TWIN
    assert SEED not in ids and SEED_DUP not in ids  # the seed and its duplicate are excluded
    assert TWIN_REM not in ids  # same song as Twin, de-duplicated
    assert len(ids) == 9
    assert recs["similarity"].is_monotonic_decreasing
    v = _vecs(loaded)
    for t, s in zip(recs["track_id"], recs["similarity"], strict=True):
        assert s == pytest.approx(_cos(v[t][:9], v[SEED][:9]), abs=1e-5)  # key/mode weights default 0


def test_filters(loaded):
    base = set(ss.similar_to(loaded, [SEED])["track_id"])
    assert COUSIN in base and ROCK in base and CHILL in base
    no_artist = set(ss.similar_to(loaded, [SEED], exclude_same_artist=True)["track_id"])
    assert base - no_artist == {COUSIN}
    genre = set(ss.similar_to(loaded, [SEED], same_genre=True)["track_id"])
    assert genre == {TWIN, COUSIN, CHILL}  # pop or dance only
    pop = set(ss.similar_to(loaded, [SEED], popularity=(20, 100))["track_id"])
    assert CHILL not in pop and TWIN in pop
    assert len(ss.similar_to(loaded, [SEED], k=2)) == 2


def test_weights(loaded):
    v = _vecs(loaded)
    w = {"danceability": 0, "energy": 2.0, "tempo": 0.5, "key": 1, "mode": 1}
    recs = ss.similar_to(loaded, [SEED], weights=w)
    wv = ss.weight_vector(w)
    assert wv.tolist() == [0, 2, 1, 1, 1, 1, 1, 1, 0.5, 1, 1, 1]
    for t, s in zip(recs["track_id"], recs["similarity"], strict=True):
        assert s == pytest.approx(_cos(v[t] * wv, v[SEED] * wv), abs=1e-5)
    only_energy = ss.similar_to(loaded, [SEED], weights={f: 0 for f in ss.FEATURES} | {"energy": 1})
    assert set(np.round(only_energy["similarity"], 5)) <= {1.0, -1.0}
    assert ss.similar_to(loaded, [SEED], weights={f: 0 for f in ss.FEATURES}).empty
    with pytest.raises(ValueError):
        ss.weight_vector({"bogus": 1})


def test_euclidean_metric(loaded):
    v = _vecs(loaded)
    recs = ss.similar_to(loaded, [SEED], k=20, metric="euclidean")
    assert recs["distance"].is_monotonic_increasing
    for t, d in zip(recs["track_id"], recs["distance"], strict=True):
        assert d == pytest.approx(np.linalg.norm(v[t][:9] - v[SEED][:9]), abs=1e-4)
    assert recs["track_id"].iloc[0] == TWIN
    with pytest.raises(ValueError):
        ss.similar_to(loaded, [SEED], metric="manhattan")


def test_blend(loaded):
    v = _vecs(loaded)
    recs = ss.similar_to(loaded, [SEED, QUIET], k=20)
    assert not {SEED, SEED_DUP, QUIET} & set(recs["track_id"])
    c = (v[SEED] + v[QUIET]) / 2
    for t, s in zip(recs["track_id"], recs["similarity"], strict=True):
        assert s == pytest.approx(_cos(v[t][:9], c[:9]), abs=1e-5)


# --------------------------------------------------------------------------------------- explanation


def test_explanations(loaded):
    seeds = ss.tracks(loaded, [SEED])
    recs = ss.similar_to(loaded, [SEED], k=5)
    seed_vec = ss.centroid(seeds)
    d = ss.feature_diffs(seed_vec, recs)
    assert len(d) == 5 * len(ss.EXPLAIN_FEATURES) and "key" not in set(d["feature"])
    v = _vecs(loaded)
    tempo = d[(d["track_id"] == ROCK) & (d["feature"] == "tempo")]["diff"].item()
    assert tempo == pytest.approx(v[ROCK][8] - v[SEED][8], abs=1e-5) and tempo > 0
    why = ss.explain(seed_vec, recs, None, (0, 1))
    assert len(why) == 5 and why.str.startswith("same ").all()
    assert not why.str.contains("key").any()  # key weight 0 -> not mentioned
    why_key = ss.explain(seed_vec, recs, {"key": 1}, (0, 1))
    assert why_key[recs["track_id"].tolist().index(TWIN)].endswith("key G major")
    assert "key" not in why_key[recs["track_id"].tolist().index(COUSIN)]  # same key as the seed
    assert ss.key_name(0, 1) == "C major" and ss.key_name(-1) == "?"


def test_radar_profiles(loaded):
    prof = ss.radar_profiles(
        loaded, {"seed": ss.tracks(loaded, [SEED]), "both": ss.tracks(loaded, [SEED, METAL])}
    )
    assert prof["value"].between(0, 1).all()
    p = prof.set_index(["series", "feature"])
    assert p.loc[("seed", "tempo"), "value"] == pytest.approx((120 - 70) / (170 - 70))
    assert p.loc[("both", "energy"), "raw"] == pytest.approx((0.85 + 0.97) / 2)
    assert len(prof) == 2 * len(ss.RADAR_FEATURES)


# ------------------------------------------------------------------------------------------ personal


def test_more_like_my_top(loaded):
    _insert_plays(
        loaded, {QUIET: (5, 200_000), AMBIENT: (3, 180_000), LOFI: (2, 120_000), METAL: (10, 10_000)}
    )
    top, recs = ss.more_like_my_top(loaded, n_top=20, k=5)
    assert top["track_id"].tolist() == [QUIET, AMBIENT, LOFI]  # Metal plays are all < 30 s
    assert top["streams"].tolist() == [5, 3, 2]
    assert not {QUIET, AMBIENT, LOFI} & set(recs["track_id"])
    assert recs["track_id"].iloc[0] == BALLAD
    assert db.table_visibility(loaded)["plays_enriched"] == "private"


# ---------------------------------------------------------------------------------------------- page


def _load_file(db_file, fixtures_dir, plays: bool = False) -> None:
    con = db.connect(db_file)
    tracks.load(con, fixtures_dir / "songsim_tracks.csv")
    if plays:
        _insert_plays(con, {QUIET: (5, 200_000), AMBIENT: (3, 180_000)})
    db.build_marts(con)
    con.close()


def test_page_renders_with_fixtures(db_file, fixtures_dir):
    _load_file(db_file, fixtures_dir)
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert [t.label for t in at.tabs] == ["Songs like…", "Blend", "More like my top tracks"]
    assert len(at.get("plotly_chart")) == 6  # (bars, radar, heatmap) x (one seed, blend)
    assert any("streaming history" in i.value for i in at.info)  # no personal data note
    assert len(at.get("expander")) >= 3

    at.text_input(key="seed_search").set_value("rock near")
    at.slider(key="w_tempo").set_value(2.0)
    at.slider(key="w_key").set_value(1.0)
    at.checkbox(key="same_genre").set_value(True)
    at.slider(key="pop").set_value((20, 100))
    at.radio(key="metric").set_value("euclidean")
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.selectbox(key="seed").value == ROCK

    at.multiselect(key="blend_seeds").set_value([SEED])
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("at least two" in i.value for i in at.info)


def test_page_my_top_tracks(db_file, fixtures_dir):
    _load_file(db_file, fixtures_dir, plays=True)
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert len(at.get("plotly_chart")) == 9
    assert not any("streaming history" in i.value for i in at.info)
