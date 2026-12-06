"""Page 41 (Playlist Analyzer): marts, analytics and the Streamlit page, on hand-written fixture playlists."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from explore_spotify import db
from explore_spotify.analytics import playlists as pl
from explore_spotify.ingest import api

PAGE = Path(__file__).parents[1] / "src" / "explore_spotify" / "app" / "pages" / "41_Playlist_Analyzer.py"
RUN, LITE, CHILL, HITS, BROKEN, OLD = (
    "plMorningRunAAAAAAAAA1",
    "plRunLiteAAAAAAAAAAAA2",
    "plChillMixAAAAAAAAAAA3",
    "plHitsTodayAAAAAAAAAA4",
    "plBrokenAAAAAAAAAAAAA5",
    "plOldStuffAAAAAAAAAAA6",
)
NOW = datetime(2025, 1, 1, tzinfo=UTC)


def load_fixture(con, fixtures_dir: Path) -> None:
    data = json.loads((fixtures_dir / "playlists" / "playlists.json").read_text())
    artists = data["artists"]
    api.upsert_artists(con, artists)

    def track_obj(t: dict) -> dict:
        credited = [artists[t["artist"]]] + ([artists[t["extra_artist"]]] if "extra_artist" in t else [])
        return {
            "id": t["id"],
            "type": "track",
            "name": t["name"],
            "artists": [{"id": a["id"], "name": a["name"]} for a in credited],
            "album": {
                "id": "album" + t["id"][5:],
                "name": f"Album of {t['name']}",
                "release_date": t["release_date"],
            },
            "duration_ms": t["duration_ms"],
            "explicit": t["explicit"],
            "popularity": 50,
        }

    tracks = {t["id"]: track_obj(t) for t in data["tracks"]}
    api.upsert_tracks(con, tracks.values())
    rows = []
    for p in data["playlists"]:
        con.execute(
            "INSERT INTO playlists VALUES (?, ?, ?, ?, ?, ?, NULL, 'snap', ?, now())",
            [
                p["id"],
                p["name"],
                p["owner"],
                p["owner_name"],
                p["public"],
                p["collaborative"],
                p.get("tracks_total", len(p["items"])),
            ],
        )
        for pos, (tid, added_at) in enumerate(p["items"]):
            if tid.startswith("local:"):
                title, artist = tid[6:].split("|")
                rows.append(
                    (p["id"], pos, None, title, [], [artist], None, 123000, added_at, p["owner"], True)
                )
            else:
                t = tracks[tid]
                rows.append(
                    (
                        p["id"],
                        pos,
                        tid,
                        t["name"],
                        [a["id"] for a in t["artists"]],
                        [a["name"] for a in t["artists"]],
                        t["album"]["name"],
                        t["duration_ms"],
                        added_at,
                        p["owner"],
                        False,
                    )
                )
    api._bulk_insert(con, "playlist_tracks", rows)
    # Public features dataset rows (so tracks resolve exactly or by name) - then rebuild the xref tables.
    for f in data["features"]:
        con.execute(
            "INSERT INTO tracks (track_id, name, primary_artist_name, source) VALUES (?, ?, ?, 'tracks')",
            [f["track_id"], f["name"], f["artist"]],
        )
        con.execute("INSERT INTO track_genres VALUES (?, ?, 'tracks')", [f["track_id"], f["genre"]])
        cols = pl.FEATURES
        con.execute(
            f"INSERT INTO track_features (track_id, {', '.join(cols)}, popularity) "
            f"VALUES (?, {', '.join('?' for _ in cols)}, 50)",
            [f["track_id"], *[f[c] for c in cols]],
        )
    db.build_marts(con)


@pytest.fixture
def loaded(con, fixtures_dir):
    load_fixture(con, fixtures_dir)
    return con


# --------------------------------------------------------------------------------------------- marts


def test_marts_are_private_and_build_on_empty_db(con):
    vis = db.table_visibility(con)
    assert vis["playlists_entries"] == "private"
    assert vis["playlists_summary"] == "private"
    assert pl.guess_me(con) is None
    assert pl.overview(con).empty
    assert pl.owners(con).empty
    assert pl.within_duplicates(con).empty
    assert pl.cross_duplicates(con).empty
    assert pl.pair_overlap(con).empty
    assert pl.feature_profile(con)["n_tracks"] == 0
    assert pl.history_profile(con)["n_tracks"] == 0
    assert all(v.empty for v in pl.doctor(con, None).values())


def test_entries_resolve_and_song_keys(loaded):
    e = loaded.execute(
        "SELECT playlist_id, position, track_id, track_key, song_key, features_track_id, match_method, "
        "release_year, explicit, is_local FROM playlists_entries ORDER BY playlist_id, position"
    ).df()
    assert len(e) == 20
    by = e.set_index(["playlist_id", "position"])
    # Exact features id, and both "Lorem Song" versions resolve by name to the features dataset track.
    assert by.loc[(RUN, 0), "match_method"] == "exact"
    assert by.loc[(CHILL, 0), "features_track_id"] == "featLoremSongAAAAAAAAA"
    assert by.loc[(CHILL, 3), "features_track_id"] == "featLoremSongAAAAAAAAA"
    # The remaster shares the song key with the original but not the track key.
    assert by.loc[(CHILL, 0), "song_key"] == by.loc[(CHILL, 3), "song_key"]
    assert by.loc[(CHILL, 0), "track_key"] != by.loc[(CHILL, 3), "track_key"]
    # Local file: no id, keyed by name, never resolved.
    local = by.loc[(CHILL, 4)]
    assert local["is_local"] and pd.isna(local["track_id"])
    assert local["track_key"] == "name:me myself|home demo"
    assert by.loc[(RUN, 2), "release_year"] == 2021 and by.loc[(RUN, 2), "explicit"]


def test_overview_and_me(loaded):
    assert pl.guess_me(loaded) == "fixture_me"
    ov = pl.overview(loaded, "fixture_me").set_index("playlist_id")
    assert len(ov) == 6
    run = ov.loc[RUN]
    assert run["n_tracks"] == 6 and run["n_unique_tracks"] == 5 and run["n_exact_duplicates"] == 1
    assert run["duration_ms"] == 200000 * 2 + 300000 + 240000 + 180000 + 420000
    assert run["n_resolved"] == 3 and run["pct_resolved"] == pytest.approx(0.5)
    assert run["is_mine"] and not ov.loc[CHILL, "is_mine"]
    assert ov.loc[CHILL, "n_song_duplicates"] == 1 and ov.loc[CHILL, "n_local"] == 1
    assert ov.loc[BROKEN, "n_tracks"] == 0 and ov.loc[BROKEN, "tracks_total"] == 3
    assert pd.Timestamp(run["last_added"]).tz_convert("UTC") == pd.Timestamp("2023-03-15 08:00", tz="UTC")
    mine = pl.overview(loaded, "fixture_me", "mine")
    followed = pl.overview(loaded, "fixture_me", "followed")
    assert set(mine["playlist_id"]) == {RUN, LITE, BROKEN, OLD}
    assert set(followed["playlist_id"]) == {CHILL, HITS}
    with pytest.raises(ValueError):
        pl.overview(loaded, "fixture_me", "nope")
    names = pl.playlist_names(loaded)
    assert names[RUN] == "Morning Run"


def test_playlist_detail(loaded):
    tl = pl.added_timeline(loaded, RUN)
    assert tl["n_added"].tolist() == [2, 2, 2]
    assert [pd.Timestamp(m).month for m in tl["month"]] == [1, 2, 3]
    # 1970 placeholder timestamps are skipped.
    assert pl.added_timeline(loaded, OLD)["n_added"].tolist() == [1]

    ta = pl.top_artists(loaded, RUN).set_index("artist")
    # Repeated entries count; featured artists count too (Dummy Data: 2 tracks + 1 feature).
    assert ta.loc["The Placeholders"].to_dict() == {"n_tracks": 3, "share": 0.5}
    assert ta.loc["Dummy Data", "n_tracks"] == 3
    assert ta.index.tolist() == ["Dummy Data", "The Placeholders", "Mock Orchestra"]

    tg = pl.top_genres(loaded, RUN).set_index("genre")
    assert tg.loc["indie pop", "n_tracks"] == 3
    assert tg.loc["techno", "n_tracks"] == 3
    fg = pl.top_genres(loaded, RUN, source="features").set_index("genre")
    assert fg.loc["indie-pop", "n_tracks"] == 2 and fg.loc["classical", "n_tracks"] == 1

    ry = pl.release_years(loaded, RUN)
    assert dict(zip(ry["release_year"], ry["n_tracks"], strict=True)) == {1998: 1, 2015: 1, 2019: 3, 2021: 1}
    assert len(pl.durations(loaded, RUN)) == 6
    assert pl.explicit_counts(loaded, RUN) == {"explicit": 1, "clean": 5, "unknown": 0}
    assert pl.explicit_counts(loaded, CHILL) == {"explicit": 4, "clean": 0, "unknown": 1}  # local file
    assert len(pl.entries(loaded, CHILL)) == 5


def test_feature_profiles(loaded):
    run = pl.feature_profile(loaded, [RUN])
    assert run["n_tracks"] == 2  # track01 (twice in the playlist, counted once) + track05
    assert run["energy"] == pytest.approx((0.9 + 0.3) / 2)
    lib = pl.feature_profile(loaded)
    assert lib["n_tracks"] == 3
    assert lib["danceability"] == pytest.approx((0.8 + 0.2 + 0.7) / 3)


def test_duplicates(loaded):
    within = pl.within_duplicates(loaded)
    assert set(zip(within["playlist_id"], within["kind"], strict=True)) == {
        (RUN, "same track id"),
        (CHILL, "same song, different id"),
    }
    exact = within[within["kind"] == "same track id"].iloc[0]
    assert exact["title"] == "Fake Sunrise" and list(exact["positions"]) == [0, 4]
    song = within[within["kind"] != "same track id"].iloc[0]
    assert list(song["versions"]) == ["Lorem Song", "Lorem Song - Remastered 2011"]
    assert pl.within_duplicates(loaded, LITE).empty

    cross = pl.cross_duplicates(loaded, "track", min_playlists=3).set_index("title")
    assert cross.loc["Fake Sunrise", "n_playlists"] == 3
    assert list(cross.loc["Fake Sunrise", "playlists"]) == ["Hits Today", "Morning Run", "Run Lite"]
    assert cross.loc["Test Pattern", "n_playlists"] == 3
    assert len(cross) == 2
    sub = pl.cross_duplicates(loaded, "track", playlist_ids=[RUN, CHILL])
    assert sub["title"].tolist() == ["Test Pattern"]
    with pytest.raises(ValueError):
        pl.cross_duplicates(loaded, "isrc")


def test_upset_and_jaccard(loaded):
    ids = [RUN, LITE, CHILL]
    members = pl.membership(loaded, ids, "song")
    inter, sizes, items = pl.upset(members, ids)
    assert dict(zip(sizes["playlist_id"], sizes["size"], strict=True)) == {RUN: 5, LITE: 4, CHILL: 4}
    sig = dict(zip(inter["members"], inter["size"], strict=True))
    assert sig == {(RUN, LITE): 3, (CHILL,): 3, (RUN, LITE, CHILL): 1, (RUN,): 1}
    assert inter["size"].sum() == items["item_key"].nunique() == 8
    # Largest first; equal sizes: lower degree first.
    assert inter["members"].tolist() == [(CHILL,), (RUN, LITE), (RUN,), (RUN, LITE, CHILL)]
    empty_inter, empty_sizes, _ = pl.upset(members.iloc[0:0], ids)
    assert empty_inter.empty and empty_sizes["size"].tolist() == [0, 0, 0]

    pairs = pl.pair_overlap(loaded, "song")
    p = pairs.set_index(["a", "b"])
    assert p.loc[(LITE, RUN), "a_in_b"] == 1.0
    assert p.loc[(RUN, LITE), "jaccard"] == pytest.approx(4 / 5)
    mat = pl.jaccard_matrix(pairs, [RUN, LITE, CHILL, HITS, BROKEN])
    assert mat.shape == (5, 5)
    assert mat.loc[RUN, RUN] == 1.0 and mat.loc[BROKEN, BROKEN] == 0.0
    assert mat.loc[RUN, LITE] == mat.loc[LITE, RUN]
    # Clustering keeps the two run playlists adjacent.
    order = list(mat.index)
    assert abs(order.index(RUN) - order.index(LITE)) == 1


def test_doctor(loaded):
    d = pl.doctor(loaded, "fixture_me", "song", min_playlists=3, threshold=0.8, now=NOW)
    assert d["exact_dupes"]["playlist_id"].tolist() == [RUN]
    # Chill Mix is not yours but collaborative, so its duplicate is fixable.
    assert d["song_dupes"]["playlist_id"].tolist() == [CHILL]
    assert set(d["spread"]["title"]) == {"Fake Sunrise", "Test Pattern"}
    c = d["contained"]
    assert (c["a"] == LITE).any() and c.loc[c["a"] == LITE, "contained_in"].iloc[0] == "Morning Run"
    assert not c.loc[c["a"] == LITE, "identical"].iloc[0]
    assert d["unreadable"]["playlist_id"].tolist() == [BROKEN]
    assert set(d["stale"]["playlist_id"]) == {OLD}  # last add 2015; Morning Run (2023) is fresh in 2025


# --------------------------------------------------------------------------------------------- page


def test_page_renders_with_fixture_data(db_file, fixtures_dir):
    con = db.connect(db_file)
    load_fixture(con, fixtures_dir)
    con.close()
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert len(at.tabs) == 5
    assert len(at.get("plotly_chart")) >= 8  # detail charts + radar + upset + heatmap
    assert at.dataframe
    labels = [m.label for m in at.metric]
    assert "Playlists" in labels

    at.sidebar.radio[0].set_value("mine")
    at.sidebar.radio[1].set_value("track")
    at.run()
    assert not at.exception, [e.value for e in at.exception]


def test_page_without_playlists_shows_hint(db_file):
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception
    assert any("api sync playlists" in i.value for i in at.info)
