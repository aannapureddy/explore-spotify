"""Spotify Web API loader, against a fake spotipy client built from a hand-written fixture (no network)."""

from __future__ import annotations

import copy
import json
from datetime import UTC, date, datetime
from urllib.parse import parse_qs, urlparse

import pytest
from spotipy.exceptions import SpotifyException
from typer.testing import CliRunner

from explore_spotify import db, spotify_client
from explore_spotify.cli import app
from explore_spotify.config import Settings
from explore_spotify.ingest import api

API_TABLES = ["api_top_items", "recent_plays", "playlists", "playlist_tracks", "api_tracks", "api_artists"]
SHARED_PUBLIC = ["tracks", "artists", "track_artists", "track_genres"]
SNAP = date(2024, 3, 2)


class FakeSpotify:
    """Just enough of ``spotipy.Spotify`` for the loader. ``page_size`` caps every page to force paging."""

    def __init__(self, data: dict, page_size: int = 2):
        self.data = data
        self.page_size = page_size
        self.calls: list[tuple] = []

    # -- paging -------------------------------------------------------------------------------------
    def _page(self, key: str, items: list, limit: int, offset: int = 0) -> dict:
        limit = min(limit, self.page_size)
        end = offset + limit
        return {
            "items": items[offset:end],
            "total": len(items),
            "limit": limit,
            "offset": offset,
            "next": f"fake://{key}?offset={end}&limit={limit}" if end < len(items) else None,
        }

    def next(self, result: dict) -> dict | None:
        self.calls.append(("next", result["next"]))
        url = urlparse(result["next"])
        q = parse_qs(url.query)
        key = url.netloc + url.path
        return self._page(key, self._items(key), int(q["limit"][0]), int(q["offset"][0]))

    def _items(self, key: str) -> list:
        kind, _, rest = key.partition("/")
        if kind == "top":
            what, term = rest.split("/")
            source = self.data["artists"] if what == "artist" else self.data["tracks"]
            return [source[i] for i in self.data["top"][what][term]]
        if kind == "recent":
            after = int(rest) if rest else None
            items = []
            for r in self.data["recent"]:
                ms = int(datetime.fromisoformat(r["played_at"]).timestamp() * 1000)
                if after is None or ms > after:
                    items.append(
                        {
                            "played_at": r["played_at"],
                            "track": self.data["tracks"][r["track"]],
                            "context": r["context"],
                        }
                    )
            return items
        if kind == "playlists":
            return [
                {**{k: v for k, v in p.items() if k != "items"}, "tracks": {"total": len(p["items"])}}
                for p in self.data["playlists"]
            ]
        if kind == "playlist":
            pl = next(p for p in self.data["playlists"] if p["id"] == rest)
            out = []
            for it in pl["items"]:
                track = it.get("local") or (self.data["tracks"][it["track"]] if it.get("track") else None)
                out.append(
                    {
                        "added_at": it["added_at"],
                        "added_by": {"id": it["added_by"]},
                        "is_local": bool(it.get("local")),
                        "track": track,
                    }
                )
            return out
        raise KeyError(key)

    # -- endpoints ----------------------------------------------------------------------------------
    def current_user(self):
        return self.data["user"]

    def current_user_top_artists(self, limit=20, offset=0, time_range="medium_term"):
        self.calls.append(("top_artists", time_range, limit))
        return self._page(f"top/artist/{time_range}", self._items(f"top/artist/{time_range}"), limit, offset)

    def current_user_top_tracks(self, limit=20, offset=0, time_range="medium_term"):
        self.calls.append(("top_tracks", time_range, limit))
        return self._page(f"top/track/{time_range}", self._items(f"top/track/{time_range}"), limit, offset)

    def current_user_recently_played(self, limit=50, after=None, before=None):
        self.calls.append(("recent", after))
        key = f"recent/{after or ''}"
        return self._page(key, self._items(key), limit)

    def current_user_playlists(self, limit=50, offset=0):
        self.calls.append(("playlists",))
        return self._page("playlists/", self._items("playlists/"), limit, offset)

    def playlist_items(self, playlist_id, fields=None, limit=50, offset=0, market=None, additional_types=()):
        self.calls.append(("playlist_items", playlist_id))
        if playlist_id in self.data.get("forbidden", []):
            raise SpotifyException(403, -1, "Forbidden")
        key = f"playlist/{playlist_id}"
        return self._page(key, self._items(key), limit, offset)

    def artists(self, artists):
        assert len(artists) <= 50, "GET /artists accepts at most 50 ids"
        self.calls.append(("artists", tuple(artists)))
        return {"artists": [self.data["artists"].get(a) for a in artists]}


@pytest.fixture
def data(fixtures_dir) -> dict:
    return json.loads((fixtures_dir / "spotify_api" / "account.json").read_text())


@pytest.fixture
def sp(data) -> FakeSpotify:
    return FakeSpotify(copy.deepcopy(data))


def _calls(sp: FakeSpotify, name: str) -> list[tuple]:
    return [c for c in sp.calls if c[0] == name]


# --------------------------------------------------------------------------------------------- schema


def test_api_tables_are_private(con):
    vis = con.execute(
        "SELECT table_name, visibility, source FROM table_registry WHERE table_name IN "
        "(SELECT unnest(?::VARCHAR[]))",
        [API_TABLES],
    ).fetchall()
    assert sorted(vis) == sorted((t, "private", "api") for t in API_TABLES)
    assert "artist_genres" in db.private_tables(con)


# --------------------------------------------------------------------------------------------- top


def test_sync_top_snapshots_every_term(con, sp, data):
    counts = api.sync_top(con, sp, snapshot_date=SNAP)
    assert counts == {
        "artist/short_term": 3,
        "artist/medium_term": 2,
        "artist/long_term": 1,
        "track/short_term": 3,
        "track/medium_term": 2,
        "track/long_term": 2,
    }
    # limit 50 is requested; the fake's 2-item pages force `sp.next` to be followed.
    assert {c[2] for c in _calls(sp, "top_artists") + _calls(sp, "top_tracks")} == {50}
    assert _calls(sp, "next")
    rows = con.execute(
        "SELECT rank, item_id, name FROM api_top_items WHERE kind='track' AND term='short_term' ORDER BY rank"
    ).fetchall()
    assert rows == [
        (1, "trackBBBBBBBBBBBBBBBB2", "Test Pattern"),
        (2, "trackCCCCCCCCCCCCCCCC3", "Null Hypothesis"),
        (3, "trackAAAAAAAAAAAAAAAA1", "Sample Song"),
    ]


def test_sync_top_is_idempotent_per_day_and_joinable(con, sp):
    api.sync_top(con, sp, snapshot_date=SNAP)
    api.sync_top(con, sp, snapshot_date=SNAP)
    assert db.row_count(con, "api_top_items") == 13
    api.sync_top(con, sp, snapshot_date=date(2024, 3, 3))
    assert db.row_count(con, "api_top_items") == 26

    # Every top item joins to the metadata caches.
    unmatched = con.execute(
        """
        SELECT count(*) FROM api_top_items t
        LEFT JOIN api_tracks tr ON t.kind = 'track' AND tr.track_id = t.item_id
        LEFT JOIN api_artists ar ON t.kind = 'artist' AND ar.artist_id = t.item_id
        WHERE tr.track_id IS NULL AND ar.artist_id IS NULL
        """
    ).fetchone()[0]
    assert unmatched == 0
    assert con.execute(
        "SELECT album_name, release_date, image_url, explicit FROM api_tracks WHERE track_id = ?",
        ["trackBBBBBBBBBBBBBBBB2"],
    ).fetchone() == ("Stubs", "2019", None, True)
    # Top artists come back as full objects, so their genres land in artist_genres immediately.
    assert con.execute(
        "SELECT genres, followers FROM api_artists WHERE artist_id = 'artistAAAAAAAAAAAAAAA1'"
    ).fetchone() == (["indie pop", "bedroom pop"], 12000)


def test_top_limit_truncates(con, sp):
    counts = api.sync_top(con, sp, snapshot_date=SNAP, limit=1)
    assert set(counts.values()) == {1}


# --------------------------------------------------------------------------------------------- recent


def test_sync_recent_is_incremental(con, sp, data):
    assert api.sync_recent(con, sp) == 3
    assert _calls(sp, "recent")[0] == ("recent", None)
    row = con.execute(
        "SELECT track_id, artist_ids, artist_names, album_name, duration_ms, context_type, context_uri "
        "FROM recent_plays ORDER BY played_at DESC LIMIT 1"
    ).fetchone()
    assert row == (
        "trackBBBBBBBBBBBBBBBB2",
        ["artistBBBBBBBBBBBBBBB2", "artistAAAAAAAAAAAAAAA1"],
        ["Dummy Data", "The Placeholders"],
        "Stubs",
        333000,
        "playlist",
        "spotify:playlist:playlistAAAAAAAAAAAAA1",
    )
    latest_ms = int(datetime(2024, 3, 2, 9, 15, 0, 500000, tzinfo=UTC).timestamp() * 1000)
    assert api.latest_played_at_ms(con) == latest_ms

    # Nothing new: the `after` cursor is the latest played_at.
    assert api.sync_recent(con, sp) == 0
    assert _calls(sp, "recent")[-1] == ("recent", latest_ms)

    # A new play arrives.
    sp.data["recent"].insert(
        0, {"played_at": "2024-03-02T10:00:00Z", "track": "trackDDDDDDDDDDDDDDDD4", "context": None}
    )
    assert api.sync_recent(con, sp) == 1
    assert db.row_count(con, "recent_plays") == 4
    assert db.row_count(con, "api_tracks") == 4


# --------------------------------------------------------------------------------------------- playlists


def test_sync_playlists(con, sp):
    stats = api.sync_playlists(con, sp)
    assert stats == {"playlists": 2, "refreshed": 2, "skipped": 0, "removed": 0, "failed": 0, "tracks": 5}
    assert con.execute(
        "SELECT name, owner_id, owner_name, public, collaborative, snapshot_id, tracks_total "
        "FROM playlists ORDER BY playlist_id"
    ).fetchall() == [
        ("Fixture Mix", "fixture_user", "Fixture User", False, False, "snapA1", 5),
        ("Shared Stubs", "friend_user", "Friend", True, True, "snapB1", 1),
    ]
    rows = con.execute(
        "SELECT position, track_id, track_name, is_local, added_by, added_at "
        "FROM playlist_tracks WHERE playlist_id = 'playlistAAAAAAAAAAAAA1' ORDER BY position"
    ).fetchall()
    # Position 3 (an unavailable track) is skipped; positions keep the playlist order.
    assert [(r[0], r[1], r[3], r[4]) for r in rows] == [
        (0, "trackAAAAAAAAAAAAAAAA1", False, "fixture_user"),
        (1, "trackDDDDDDDDDDDDDDDD4", False, "fixture_user"),
        (2, None, True, "fixture_user"),
        (4, "trackEEEEEEEEEEEEEEEE5", False, "friend_user"),
    ]
    assert rows[2][2] == "My Demo.mp3"
    assert rows[0][5] == datetime(2023, 1, 1, tzinfo=UTC)
    # Local files never reach the track cache.
    assert con.execute("SELECT count(*) FROM api_tracks WHERE name = 'My Demo.mp3'").fetchone()[0] == 0


def test_sync_playlists_skips_unchanged_snapshot(con, sp):
    api.sync_playlists(con, sp)
    n_items = len(_calls(sp, "playlist_items"))
    stats = api.sync_playlists(con, sp)
    assert stats["skipped"] == 2 and stats["refreshed"] == 0
    assert len(_calls(sp, "playlist_items")) == n_items
    assert db.row_count(con, "playlist_tracks") == 5

    # Change one playlist: only that one is re-fetched.
    pl = sp.data["playlists"][1]
    pl["snapshot_id"] = "snapB2"
    pl["items"].append(
        {"track": "trackCCCCCCCCCCCCCCCC3", "added_at": "2024-01-01T00:00:00Z", "added_by": "x"}
    )
    stats = api.sync_playlists(con, sp)
    assert stats["refreshed"] == 1 and stats["skipped"] == 1
    assert _calls(sp, "playlist_items")[-1] == ("playlist_items", "playlistBBBBBBBBBBBBB2")
    assert db.row_count(con, "playlist_tracks") == 6

    # --force re-fetches everything.
    assert api.sync_playlists(con, sp, force=True)["refreshed"] == 2


def test_sync_playlists_removes_deleted_and_tolerates_forbidden(con, sp):
    api.sync_playlists(con, sp)
    sp.data["playlists"].pop(0)
    stats = api.sync_playlists(con, sp)
    assert stats["removed"] == 1
    assert con.execute("SELECT DISTINCT playlist_id FROM playlist_tracks").fetchall() == [
        ("playlistBBBBBBBBBBBBB2",)
    ]

    sp.data["playlists"][0]["snapshot_id"] = "changed"
    sp.data["forbidden"] = ["playlistBBBBBBBBBBBBB2"]
    stats = api.sync_playlists(con, sp)
    assert stats["failed"] == 1
    assert db.row_count(con, "playlist_tracks") == 1  # last good copy kept


# --------------------------------------------------------------------------------------------- enrich


def test_enrich_artists(con, sp):
    api.sync_recent(con, sp)
    api.sync_playlists(con, sp)
    ids = api.known_artist_ids(con)
    assert "artistZZZZZZZZZZZZZZZ9" in ids and len(ids) == 5

    assert api.enrich_artists(con, sp) == 4  # the unknown id comes back as null and is skipped
    assert len(_calls(sp, "artists")) == 1
    assert con.execute(
        "SELECT name, genres, followers, popularity, image_url FROM api_artists "
        "WHERE artist_id = 'artistDDDDDDDDDDDDDDD4'"
    ).fetchone() == ("Mock Orchestra", ["classical"], 99000, 70, "https://img.example/d4.jpg")
    assert con.execute(
        "SELECT artist_id, genre FROM artist_genres WHERE source = 'api' ORDER BY ALL"
    ).fetchall() == [
        ("artistAAAAAAAAAAAAAAA1", "bedroom pop"),
        ("artistAAAAAAAAAAAAAAA1", "indie pop"),
        ("artistBBBBBBBBBBBBBBB2", "techno"),
        ("artistDDDDDDDDDDDDDDD4", "classical"),
    ]
    # Second run only asks for what is still missing; --refresh re-fetches and replaces genres.
    api.enrich_artists(con, sp)
    assert _calls(sp, "artists")[-1] == ("artists", ("artistZZZZZZZZZZZZZZZ9",))
    sp.data["artists"]["artistAAAAAAAAAAAAAAA1"]["genres"] = ["indie pop"]
    api.enrich_artists(con, sp, refresh=True)
    assert con.execute(
        "SELECT list(genre) FROM artist_genres WHERE artist_id = 'artistAAAAAAAAAAAAAAA1'"
    ).fetchone()[0] == ["indie pop"]


def test_enrich_artists_batches_50(con):
    ids = [f"artist{i:016d}" for i in range(120)]  # synthetic ids
    con.executemany(
        "INSERT INTO api_top_items VALUES (?, 'artist', 'long_term', ?, ?, NULL)",
        [(SNAP, rank, i) for rank, i in enumerate(ids, start=1)],
    )
    fake = FakeSpotify(
        {"artists": {i: {"id": i, "name": i, "genres": ["g"], "followers": {"total": 1}} for i in ids}}
    )
    assert api.enrich_artists(con, fake) == 120
    assert [len(c[1]) for c in _calls(fake, "artists")] == [50, 50, 20]


def test_api_never_writes_shared_public_tables(con, sp):
    api.sync_top(con, sp, snapshot_date=SNAP)
    api.sync_recent(con, sp)
    api.sync_playlists(con, sp)
    api.enrich_artists(con, sp)
    for t in API_TABLES:
        assert db.row_count(con, t) > 0, t
    for t in SHARED_PUBLIC:
        assert db.row_count(con, t) == 0, t


# --------------------------------------------------------------------------------------------- client


def test_client_requires_credentials(tmp_path):
    settings = Settings(data_dir=tmp_path, spotify_client_id=None, spotify_client_secret=None)
    with pytest.raises(spotify_client.SpotifyCredentialsMissing, match=r"\.env\.example"):
        spotify_client.make_auth_manager(settings)


def test_client_oauth_settings(tmp_path):
    settings = Settings(data_dir=tmp_path, spotify_client_id="id", spotify_client_secret="secret")
    auth = spotify_client.make_auth_manager(settings, open_browser=False)
    assert auth.redirect_uri == "http://127.0.0.1:8888/callback"
    assert set(auth.scope.split()) == set(spotify_client.SCOPES)
    assert auth.cache_handler.cache_path == str(tmp_path / ".spotify_cache")
    sp = spotify_client.make_client(settings, open_browser=False)
    assert sp.auth_manager is not None


def test_override_client(sp):
    with spotify_client.override_client(sp):
        assert spotify_client.get_client() is sp
    assert spotify_client._override is None


# --------------------------------------------------------------------------------------------- CLI

runner = CliRunner()


def test_cli_without_credentials(db_file, monkeypatch):
    monkeypatch.setenv("SPOTIPY_CLIENT_ID", "")
    monkeypatch.setenv("SPOTIPY_CLIENT_SECRET", "")
    monkeypatch.chdir(db_file.parent)  # no stray .env
    result = runner.invoke(app, ["api", "sync", "top"])
    assert result.exit_code == 1
    assert ".env.example" in result.output


def test_cli_sync_all_and_login(db_file, sp):
    with spotify_client.override_client(sp):
        result = runner.invoke(app, ["api", "login"])
        assert result.exit_code == 0, result.output
        assert "Fixture User" in result.output
        result = runner.invoke(app, ["api", "sync", "all"])
        assert result.exit_code == 0, result.output
        for args in (["api", "sync", "recent"], ["api", "sync", "playlists"], ["api", "enrich", "artists"]):
            assert runner.invoke(app, args).exit_code == 0
        result = runner.invoke(app, ["api", "sync", "top", "--date", "2024-01-01"])
        assert result.exit_code == 0, result.output
    con = db.connect(db_file, read_only=True)
    try:
        for t in API_TABLES:
            assert db.row_count(con, t) > 0, t
        assert con.execute("SELECT count(DISTINCT snapshot_date) FROM api_top_items").fetchone()[0] == 2
    finally:
        con.close()
