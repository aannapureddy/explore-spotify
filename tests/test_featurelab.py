from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from explore_spotify import db
from explore_spotify.analytics import featurelab as fl
from explore_spotify.ingest import tracks

PAGE = Path(__file__).parents[1] / "src" / "explore_spotify" / "app" / "pages" / "20_Audio_Feature_Lab.py"
MARTS = ["featurelab_tracks", "featurelab_genre_fingerprint", "featurelab_genre_feature_stats"]
DROP = "FLAB000000000000000008"  # filed under both edm and metal


def tid(i: int) -> str:
    return f"FLAB{i:018d}"


@pytest.fixture
def loaded(con, fixtures_dir):
    tracks.load(con, fixtures_dir / "featurelab_tracks.csv")
    db.build_marts(con)
    return con


def test_marts_are_public_and_build_empty(con):
    vis = db.table_visibility(con)
    assert all(vis[m] == "public" for m in MARTS)
    assert all(db.row_count(con, m) == 0 for m in MARTS)
    assert fl.pca_projection(con).points.empty


def test_tracks_view(loaded):
    row = loaded.execute(
        "SELECT name, artist, genres, n_genres, duration_min FROM featurelab_tracks WHERE track_id = ?",
        [DROP],
    ).fetchone()
    assert row[:4] == ("Drop", "Club Unit", "edm, metal", 2)
    assert row[4] == pytest.approx(190000 / 60000)
    assert db.row_count(loaded, "featurelab_tracks") == 12


def test_genre_fingerprint(loaded):
    fp = fl.genre_fingerprint(loaded).set_index("genre")
    assert list(fp.index) == ["acoustic", "classical", "edm", "metal"]
    assert fp.loc["metal", "n_tracks"] == 4  # the edm/metal crossover counts in both
    assert fp.loc["metal", "energy"] == pytest.approx((0.95 + 0.98 + 0.90 + 0.92) / 4)
    assert fp.loc["classical", "share_major"] == pytest.approx(2 / 3)
    assert fp.loc["metal", "share_explicit"] == pytest.approx(0.5)
    assert fp.loc["edm", "tempo"] == pytest.approx((128 + 126 + 124) / 3)


def test_genre_ranking(loaded):
    r = fl.genre_ranking(loaded, "energy")
    assert r["genre"].tolist() == ["metal", "edm", "acoustic", "classical"]
    classical = r.set_index("genre").loc["classical"]
    assert classical["n"] == 3
    assert classical["median"] == pytest.approx(0.15)
    assert classical["q25"] == pytest.approx(0.125)
    assert classical["q75"] == pytest.approx(0.175)
    assert set(
        loaded.execute("SELECT DISTINCT feature FROM featurelab_genre_feature_stats").df()["feature"]
    ) == (set(fl.FEATURES))


def test_feature_values_keeps_selection_order(loaded):
    v = fl.feature_values(loaded, "tempo", ["metal", "acoustic", "metal"])
    assert list(v["genre"].cat.categories) == ["metal", "acoustic"]
    assert v["genre"].astype(str).tolist() == ["metal"] * 4 + ["acoustic"] * 3
    assert v.loc[v["genre"] == "acoustic", "value"].tolist() == [95.0, 100.0, 105.0]
    assert fl.feature_values(loaded, "tempo", []).empty
    with pytest.raises(ValueError):
        fl.feature_values(loaded, "tempo; DROP TABLE tracks", ["metal"])


def test_correlation_matrix(loaded):
    m = fl.correlation_matrix(loaded)
    assert list(m.index) == fl.CORR_FEATURES == list(m.columns)
    assert np.allclose(np.diag(m), 1)
    assert np.allclose(m.to_numpy(), m.to_numpy().T, equal_nan=True)
    assert m.loc["energy", "acousticness"] < -0.9
    assert m.loc["energy", "loudness"] > 0.9

    edm = fl.correlation_matrix(loaded, ["danceability", "valence"], genre="edm", method="spearman")
    assert edm.shape == (2, 2)
    # edm danceability 0.85, 0.80, 0.90 vs valence 0.60, 0.55, 0.80 -> identical ranks
    assert edm.loc["danceability", "valence"] == pytest.approx(1.0)
    with pytest.raises(ValueError):
        fl.correlation_matrix(loaded, method="kendall")


def test_correlation_pairs():
    m = pd.DataFrame(
        [[1, 0.2, -0.9], [0.2, 1, np.nan], [-0.9, np.nan, 1]], index=list("abc"), columns=list("abc")
    )
    pairs = fl.correlation_pairs(m)
    assert pairs.values.tolist() == [["a", "c", -0.9], ["a", "b", 0.2]]


def test_search(loaded):
    t = fl.search_tracks(loaded, "shine")
    assert t["id"].tolist() == [tid(9), tid(12)]  # most popular first
    assert t["label"].iloc[0] == "Shine — Glow Kid"
    assert len(fl.search_tracks(loaded, "", limit=5)) == 5
    a = fl.search_artists(loaded, "iron")
    assert a[["id", "n_tracks"]].values.tolist() == [["name:iron wall", 3]]  # incl. featured credit


def test_radar_profiles(loaded):
    g = fl.radar_profiles(loaded, "genre", ["classical", "edm"])
    assert g["label"].tolist() == ["classical", "edm"]
    classical = g.iloc[0]
    # tempo min 70, max 180 over all tracks; classical mean 80
    assert classical["tempo_scaled"] == pytest.approx((80 - 70) / 110)
    assert classical["loudness_scaled"] == pytest.approx((-67 / 3 + 25) / 22.5)
    assert classical["energy_scaled"] == pytest.approx(0.15)
    assert all(g[f"{f}_scaled"].min() >= 0 and g[f"{f}_scaled"].max() <= 1 for f in fl.RADAR_FEATURES)

    a = fl.radar_profiles(loaded, "artist", ["name:iron wall", "name:club unit"])
    assert a[["label", "n_tracks"]].values.tolist() == [["Iron Wall", 3], ["Club Unit", 2]]

    t = fl.radar_profiles(loaded, "track", [tid(12), tid(1), tid(2), tid(3)])
    assert t["id"].tolist() == [tid(12), tid(1), tid(2)]  # capped at 3, order kept
    assert t["n_tracks"].tolist() == [1, 1, 1]

    assert fl.radar_profiles(loaded, "track", []).empty
    assert fl.radar_profiles(loaded, "track", ["missing"]).empty
    with pytest.raises(ValueError):
        fl.radar_profiles(loaded, "album", ["x"])


def test_pca_projection(loaded):
    proj = fl.pca_projection(loaded)
    assert len(proj.points) == 12
    assert set(proj.points.columns) == {"track_id", "name", "artist", "genres", "pc1", "pc2"}
    assert proj.loadings["feature"].tolist() == fl.PCA_FEATURES
    e1, e2 = proj.explained
    assert 0 < e2 <= e1 < 1
    for pc in ("pc1", "pc2"):  # sign convention: biggest |loading| is positive
        w = proj.loadings[pc]
        assert w.iloc[w.abs().argmax()] > 0
    # standardised inputs -> centred scores
    assert proj.points[["pc1", "pc2"]].mean().abs().max() < 1e-9
    again = fl.pca_projection(loaded)
    pd.testing.assert_frame_equal(proj.points, again.points)
    # classical and metal land on opposite sides of PC1
    pc1 = proj.points.set_index("track_id")["pc1"]
    assert np.sign(pc1[tid(1)]) != np.sign(pc1[tid(4)])


def test_map_sample(loaded):
    points = fl.pca_projection(loaded).points
    s = fl.map_sample(loaded, points, ["metal", "edm"], n=8, seed=1)
    assert list(s["group"].cat.categories) == ["metal", "edm", fl.OTHER]
    counts = s["group"].value_counts()
    # every highlighted track is kept; the crossover track takes the first highlighted genre
    assert counts["metal"] == 4 and counts["edm"] == 2
    assert counts[fl.OTHER] == 2 and len(s) == 8
    assert s.set_index("track_id").loc[DROP, "group"] == "metal"
    assert s["group"].iloc[0] == fl.OTHER  # grey drawn first

    capped = fl.map_sample(loaded, points, ["metal", "edm"], n=3)
    assert len(capped) == 3 and (capped["group"] != fl.OTHER).all()
    none = fl.map_sample(loaded, points, [], n=100)
    assert len(none) == 12 and (none["group"] == fl.OTHER).all()


def test_page_renders_with_data(db_file, fixtures_dir):
    con = db.connect(db_file)
    tracks.load(con, fixtures_dir / "featurelab_tracks.csv")
    db.build_marts(con)
    con.close()

    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert [t.label for t in at.tabs] == ["Distributions", "Correlations", "Compare", "Map"]
    charts = at.get("plotly_chart")
    assert len(charts) >= 6  # dist, ranking, heatmap, radar, map, loadings
    assert len(at.get("expander")) >= 5

    at.selectbox(key="dist_feature").set_value("tempo")
    at.radio(key="dist_style").set_value("Violin")
    at.selectbox(key="corr_genre").set_value("edm")
    at.selectbox(key="map_family").set_value("Custom")
    at.run()
    assert not at.exception, [e.value for e in at.exception]

    at.radio[2].set_value("track").run()  # Compare -> tracks
    assert not at.exception, [e.value for e in at.exception]
    at.text_input(key="cmp_q_track").set_value("shine").run()
    assert not at.exception, [e.value for e in at.exception]
    assert len(at.multiselect(key="cmp_sel_track").value) >= 1
