"""Page 40 (Live Top & Genres): marts, analytics and the Streamlit page, on hand-written fixture snapshots."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from explore_spotify import db
from explore_spotify.analytics import livetop
from explore_spotify.ingest import api

PAGE = Path(__file__).parents[1] / "src" / "explore_spotify" / "app" / "pages" / "40_Live_Top_And_Genres.py"
D1, D2 = date(2024, 3, 2), date(2024, 3, 9)
A = {c: f"artist{c * 15}{i}" for i, c in enumerate("ABCDEFGH", start=1)}


def load_fixture(con, fixtures_dir: Path) -> None:
    data = json.loads((fixtures_dir / "livetop" / "top_snapshots.json").read_text())
    api.upsert_artists(con, data["artists"])
    api.upsert_tracks(con, data["tracks"])
    names = {o["id"]: o["name"] for o in data["artists"] + data["tracks"]}
    rows = [
        (snap, kind, term, rank, item, names[item])
        for snap, kinds in data["top"].items()
        for kind, terms in kinds.items()
        for term, items in terms.items()
        for rank, item in enumerate(items, start=1)
    ]
    con.executemany("INSERT INTO api_top_items VALUES (?, ?, ?, ?, ?, ?)", rows)


@pytest.fixture
def loaded(con, fixtures_dir):
    load_fixture(con, fixtures_dir)
    return con


# --------------------------------------------------------------------------------------------- marts


def test_marts_are_private_and_build_on_empty_db(con):
    vis = db.table_visibility(con)
    assert vis["livetop_items"] == "private"
    assert vis["livetop_artist_genres"] == "private"
    assert db.row_count(con, "livetop_items") == 0
    assert livetop.snapshot_dates(con) == []
    assert livetop.top_items(con, "artist", "short_term").empty
    assert livetop.genre_weights(con, "short_term").empty
    assert livetop.artist_genre_graph(con, "short_term").number_of_nodes() == 0
    nodes, edges = livetop.graph_layout(livetop.artist_genre_graph(con, "short_term"))
    assert nodes.empty and edges.empty
    assert livetop.taste_drift(con, "artist")["n_base"].tolist() == [0, 0, 0]
    assert livetop.drift_over_time(con, "artist").empty


@pytest.mark.parametrize(
    "genre, family",
    [
        ("trip hop", "electronic"),
        ("deep house", "electronic"),
        ("edmonton indie", "pop"),  # whole words: not 'edm'
        ("uk drill", "hip hop"),
        ("pop rap", "hip hop"),
        ("neo soul", "r&b & soul"),
        ("metalcore", "metal"),
        ("indie rock", "rock"),
        ("permanent wave", "rock"),
        ("latin pop", "latin"),
        ("classical", "classical & score"),
        ("k-pop", "pop"),
        ("electropop", "pop"),
        ("stomp and holler", "country & folk"),
        ("bedroom pop", "pop"),
        ("afrobeats", "reggae & afro"),
        ("escape room", "other"),
        (None, "other"),
    ],
)
def test_genre_family(con, genre, family):
    assert con.execute("SELECT livetop_genre_family(?)", [genre]).fetchone()[0] == family


def test_items_join_metadata(loaded):
    assert livetop.snapshot_dates(loaded) == [D2, D1]
    assert livetop.snapshot_dates(loaded, "track", "long_term") == [D2, D1]

    top = livetop.top_items(loaded, "artist", "short_term")  # latest by default
    assert top["snapshot_date"].dt.date.unique().tolist() == [D2]
    assert top["name"].tolist() == [
        "The Placeholders",
        "Null & Void",
        "Dummy Data",
        "Beta Release",
        "Fixture Kid",
    ]
    first = top.iloc[0]
    assert (first["image_url"], first["popularity"], first["followers"]) == (
        "https://img.example/a1.jpg",
        55,
        12000,
    )
    assert list(first["genres"]) == ["indie pop", "bedroom pop"]

    tracks = livetop.top_items(loaded, "track", "short_term", D1).set_index("rank")
    assert tracks.loc[1, "artist_names"] == "Dummy Data, Beta Release"
    assert tracks.loc[1, "release_year"] == 2019
    assert tracks.loc[2, "image_url"] == "https://img.example/al1.jpg"
    assert tracks["followers"].isna().all()


# --------------------------------------------------------------------------------------------- diffs


def test_snapshot_diff(loaded):
    diff = livetop.snapshot_diff(loaded, "artist", "short_term", D1, D2).set_index("name")
    assert diff.loc["The Placeholders", ["rank_before", "rank_after", "change", "status"]].tolist() == [
        2,
        1,
        1,
        "climber",
    ]
    assert diff.loc["Null & Void", "change"] == 3
    assert diff.loc["Dummy Data", ["change", "status"]].tolist() == [-2, "faller"]
    assert set(diff.index[diff["status"] == "new"]) == {"Beta Release", "Fixture Kid"}
    assert set(diff.index[diff["status"] == "dropped"]) == {"Lorem Ipsum Trio", "Stub Collective"}
    assert livetop.diff_summary(diff.reset_index()) == {
        "climber": 2,
        "new": 2,
        "steady": 0,
        "faller": 1,
        "dropped": 2,
    }
    # Ordered climbers first, biggest move first.
    assert diff.index[0] == "Null & Void"

    same = livetop.snapshot_diff(loaded, "artist", "long_term", D1, D2)
    assert set(same["status"]) == {"steady"}


# --------------------------------------------------------------------------------------------- genres


def test_genre_weights_rank_weighted(loaded):
    # D2 short_term: Placeholders #1, Null & Void #2, Dummy Data #3, Beta #4, Kid #5 (2 genres each)
    full = livetop.genre_weights(loaded, "short_term", D2, max_rank=50, split=False).set_index("genre")
    assert full.loc["indie pop", "weight"] == 50
    assert full.loc["deep house", "weight"] == 48 + 47  # Dummy Data #3 + Beta Release #4
    assert full.loc["trap", "n_artists"] == 2
    assert list(full.loc["trap", "artists"]) == ["Null & Void", "Fixture Kid"]

    split = livetop.genre_weights(loaded, "short_term", D2, max_rank=50, split=True)
    assert split["weight"].sum() == pytest.approx(50 + 49 + 48 + 47 + 46)
    assert split.set_index("genre").loc["deep house", "weight"] == pytest.approx((48 + 47) / 2)

    fam = livetop.family_weights(split).set_index("family")
    assert fam["share"].sum() == pytest.approx(1)
    assert set(fam.index) == {"pop", "hip hop", "electronic"}
    assert fam.loc["hip hop", "weight"] == pytest.approx(49 + 46)  # trap+hip hop / trap+pop rap


def test_genre_coverage(loaded):
    # D1 short_term includes 'Lorem Ipsum Trio' who has no genres.
    assert livetop.genre_coverage(loaded, "short_term", D1) == {"artists": 5, "with_genres": 4}


def test_artist_genre_graph(loaded):
    g = livetop.artist_genre_graph(loaded, "short_term", D2, top_n=50, min_artists=2)
    genres = {d["label"] for _, d in g.nodes(data=True) if d["type"] == "genre"}
    assert genres == {"deep house", "trap"}
    artists = {d["label"] for _, d in g.nodes(data=True) if d["type"] == "artist"}
    assert artists == {"Null & Void", "Dummy Data", "Beta Release", "Fixture Kid"}
    assert g.nodes["genre:trap"]["weight"] == 2
    assert g.nodes[f"artist:{A['F']}"]["rank"] == 2

    every = livetop.artist_genre_graph(loaded, "short_term", D2, top_n=2, min_artists=1)
    assert every.number_of_nodes() == 2 + 4  # Placeholders + Null & Void and their 4 genres

    nodes, edges = livetop.graph_layout(g)
    assert len(nodes) == g.number_of_nodes() and len(edges) == g.number_of_edges() == 4
    assert nodes[["x", "y"]].notna().all().all()
    trap = nodes.set_index("label").loc["trap"]
    assert sorted(trap["neighbors"]) == ["Fixture Kid", "Null & Void"]
    # Deterministic layout.
    again, _ = livetop.graph_layout(g)
    assert again["x"].tolist() == nodes["x"].tolist()


# --------------------------------------------------------------------------------------------- drift


def test_term_ranks_and_taste_drift(loaded):
    ranks = livetop.term_ranks(loaded, "artist", D2).set_index("name")
    assert ranks.loc["The Placeholders", ["rank_long", "rank_medium", "rank_short"]].tolist() == [1, 1, 1]
    assert ranks.loc["Mock Orchestra", ["rank_long", "rank_medium", "rank_short"]].isna().tolist() == [
        False,
        True,
        True,
    ]

    drift = livetop.taste_drift(loaded, "artist", D2).set_index(["from_term", "to_term"])
    # long: Placeholders, Orchestra, Stub, Null & Void; short: Placeholders, Null & Void, Dummy, Beta, Kid
    assert drift.loc[("long", "short"), ["n_base", "n_persist"]].tolist() == [4, 2]
    assert drift.loc[("long", "short"), "persist_share"] == pytest.approx(0.5)
    assert drift.loc[("long", "short"), "jaccard"] == pytest.approx(2 / 7)
    assert drift.loc[("long", "medium"), "n_persist"] == 3

    over = livetop.drift_over_time(loaded, "artist").set_index("snapshot_date")
    assert over.loc[pd.Timestamp(D1), "long_in_short"] == pytest.approx(
        3 / 4
    )  # Placeholders, Stub, Null & Void
    assert over.loc[pd.Timestamp(D2), "long_in_short"] == pytest.approx(2 / 4)


# --------------------------------------------------------------------------------------------- page


def test_page_renders_with_fixture_data(db_file, fixtures_dir):
    con = db.connect(db_file)
    load_fixture(con, fixtures_dir)
    con.close()

    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert len(at.tabs) == 5
    assert [m.label for m in at.metric][:4] == ["Climbers", "Fallers", "New entries", "Dropped"]
    assert [m.value for m in at.metric][:4] == ["2", "1", "2", "2"]
    assert len(at.get("plotly_chart")) >= 5  # slope, genre map, family bars, network, drift slope, drift line
    assert at.dataframe  # ranked list + data tables

    # Tracks + long term + sunburst + all genres in the network.
    at.sidebar.radio[0].set_value("track")
    at.sidebar.radio[1].set_value("long_term")
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    for r in at.radio:
        if r.label == "Chart":
            r.set_value("Sunburst")
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_page_with_single_snapshot(db_file, fixtures_dir):
    con = db.connect(db_file)
    load_fixture(con, fixtures_dir)
    con.execute("DELETE FROM api_top_items WHERE snapshot_date = ?", [D1])
    con.close()
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("Only one snapshot" in i.value for i in at.info)
