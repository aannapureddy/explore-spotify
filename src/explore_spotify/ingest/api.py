"""`explore-spotify api ...` - load your own data from the live Spotify Web API.

Commands: ``login``, ``sync top|recent|playlists|all`` and ``enrich artists``. All tables are private
(``sql/schema/13_api.sql``). The loader never writes to the shared public ``tracks`` / ``artists`` /
``track_artists`` / ``track_genres`` tables; track and artist metadata go to ``api_tracks`` / ``api_artists``.

Every ``sync_*`` / ``enrich_*`` function takes a DuckDB connection and a spotipy-like client ``sp`` so tests
can pass a fake. Only endpoints that still work for new apps are used (no audio-features, recommendations or
related-artists).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime
from typing import Any

import duckdb
import pyarrow as pa
import typer
from rich.console import Console
from spotipy.exceptions import SpotifyException

from explore_spotify import db, spotify_client

CLI_PARENT = "root"
CLI_NAME = "api"

app = typer.Typer(help="Sync your data from the live Spotify Web API (OAuth).", no_args_is_help=True)
sync_app = typer.Typer(help="Pull data from the Web API into private tables.", no_args_is_help=True)
enrich_app = typer.Typer(help="Fetch extra metadata for ids already in the database.", no_args_is_help=True)
app.add_typer(sync_app, name="sync")
app.add_typer(enrich_app, name="enrich")
console = Console()

TERMS = ("short_term", "medium_term", "long_term")
TOP_LIMIT = 50
ARTIST_BATCH = 50  # max ids per GET /artists
PLAYLIST_PAGE = 100  # max items per GET /playlists/{id}/tracks
MAX_PAGES = 1000  # safety net against a misbehaving `next` chain
SPOTIFY_ID = re.compile(r"^[0-9A-Za-z]{22}$")


# --------------------------------------------------------------------------------------------- helpers


def _paginate(sp: Any, page: dict | None, max_pages: int = MAX_PAGES) -> Iterator[dict]:
    """Yield every item of a paging object, following ``next`` with ``sp.next``."""
    pages = 0
    while page:
        yield from page.get("items") or []
        pages += 1
        if not page.get("next") or pages >= max_pages:
            return
        page = sp.next(page)


def _image(obj: dict | None) -> str | None:
    images = (obj or {}).get("images") or []
    return images[0].get("url") if images else None


def _artists(track: dict) -> tuple[list[str], list[str]]:
    artists = track.get("artists") or []
    return [a.get("id") for a in artists if a.get("id")], [a.get("name") for a in artists]


def _now() -> datetime:
    return datetime.now(UTC)


def _bulk_insert(con: duckdb.DuckDBPyConnection, table: str, rows: list[tuple], verb: str = "INSERT") -> None:
    """Insert row tuples (in table column order) via one Arrow scan - far faster than ``executemany``.

    Values are cast to the table's column types, so ISO-8601 strings land in TIMESTAMPTZ columns.
    """
    if not rows:
        return
    cols = con.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_name = ? AND table_schema = 'main' ORDER BY ordinal_position",
        [table],
    ).fetchall()
    arrow = pa.table({name: [r[i] for r in rows] for i, (name, _) in enumerate(cols)})
    select = ", ".join(f'CAST("{name}" AS {dtype})' for name, dtype in cols)
    view = f"_api_rows_{table}"
    con.register(view, arrow)
    try:
        con.execute(f'{verb} INTO "{table}" SELECT {select} FROM {view}')
    finally:
        con.unregister(view)


def upsert_tracks(con: duckdb.DuckDBPyConnection, tracks: Iterable[dict | None]) -> int:
    """Cache full track objects in ``api_tracks`` (local files / episodes without ids are skipped)."""
    rows = {}
    for t in tracks:
        if not t or not t.get("id") or t.get("is_local") or t.get("type", "track") != "track":
            continue
        album = t.get("album") or {}
        ids, names = _artists(t)
        rows[t["id"]] = (
            t["id"],
            t.get("name"),
            ids,
            names,
            album.get("name"),
            album.get("id"),
            album.get("release_date"),
            t.get("duration_ms"),
            t.get("explicit"),
            t.get("popularity"),
            _image(album),
        )
    _bulk_insert(con, "api_tracks", list(rows.values()), "INSERT OR REPLACE")
    return len(rows)


def upsert_artists(
    con: duckdb.DuckDBPyConnection, artists: Iterable[dict | None], fetched_at: datetime | None = None
) -> int:
    """Store full artist objects in ``api_artists`` and their genres in the shared ``artist_genres``."""
    fetched_at = fetched_at or _now()
    rows, genres = {}, []
    for a in artists:
        if not a or not a.get("id"):
            continue
        g = list(a.get("genres") or [])
        rows[a["id"]] = (
            a["id"],
            a.get("name"),
            g,
            (a.get("followers") or {}).get("total"),
            a.get("popularity"),
            _image(a),
            fetched_at,
        )
        genres.extend((a["id"], genre, "api") for genre in g)
    if not rows:
        return 0
    _bulk_insert(con, "api_artists", list(rows.values()), "INSERT OR REPLACE")
    # Replace this source's genres for these artists (genres can be dropped upstream).
    con.execute(
        "DELETE FROM artist_genres WHERE source = 'api' AND list_contains(?, artist_id)", [list(rows)]
    )
    _bulk_insert(con, "artist_genres", sorted(set(genres)), "INSERT OR REPLACE")
    return len(rows)


# --------------------------------------------------------------------------------------------- loaders


def sync_top(
    con: duckdb.DuckDBPyConnection,
    sp: Any,
    snapshot_date: date | None = None,
    limit: int = TOP_LIMIT,
) -> dict[str, int]:
    """Snapshot top artists and tracks for every time range into ``api_top_items``.

    Re-running on the same ``snapshot_date`` replaces that day's snapshot.
    """
    snapshot_date = snapshot_date or date.today()
    fetchers = {
        "artist": sp.current_user_top_artists,
        "track": sp.current_user_top_tracks,
    }
    counts: dict[str, int] = {}
    for kind, fetch in fetchers.items():
        for term in TERMS:
            items = []
            for item in _paginate(sp, fetch(limit=min(limit, 50), time_range=term)):
                items.append(item)
                if len(items) >= limit:
                    break
            con.execute(
                "DELETE FROM api_top_items WHERE snapshot_date = ? AND kind = ? AND term = ?",
                [snapshot_date, kind, term],
            )
            _bulk_insert(
                con,
                "api_top_items",
                [
                    (snapshot_date, kind, term, rank, it["id"], it.get("name"))
                    for rank, it in enumerate(items, start=1)
                    if it and it.get("id")
                ],
            )
            (upsert_artists if kind == "artist" else upsert_tracks)(con, items)
            counts[f"{kind}/{term}"] = len(items)
    return counts


def latest_played_at_ms(con: duckdb.DuckDBPyConnection) -> int | None:
    value = con.execute("SELECT epoch_ms(max(played_at)) FROM recent_plays").fetchone()[0]
    return int(value) if value is not None else None


def sync_recent(con: duckdb.DuckDBPyConnection, sp: Any, limit: int = 50) -> int:
    """Append plays newer than the latest stored ``played_at`` (``after`` cursor). Returns rows added."""
    after = latest_played_at_ms(con)
    page = sp.current_user_recently_played(limit=limit, after=after)
    rows, tracks = {}, []
    # The endpoint only exposes the last 50 plays, so a few pages is always enough.
    for item in _paginate(sp, page, max_pages=10):
        track = item.get("track") or {}
        played_at = item.get("played_at")
        if not played_at:
            continue
        ids, names = _artists(track)
        context = item.get("context") or {}
        rows[played_at] = (
            played_at,
            track.get("id"),
            track.get("name"),
            ids,
            names,
            (track.get("album") or {}).get("name"),
            track.get("duration_ms"),
            context.get("type"),
            context.get("uri"),
        )
        tracks.append(track)
    before = db.row_count(con, "recent_plays")
    _bulk_insert(con, "recent_plays", list(rows.values()), "INSERT OR IGNORE")
    upsert_tracks(con, tracks)
    return db.row_count(con, "recent_plays") - before


def _playlist_total(pl: dict) -> int | None:
    # Newer API payloads call the paging summary `items`; older ones `tracks`.
    summary = pl.get("tracks") or pl.get("items") or {}
    return summary.get("total") if isinstance(summary, dict) else None


def _playlist_rows(sp: Any, playlist_id: str) -> tuple[list[tuple], list[dict]]:
    page = sp.playlist_items(playlist_id, limit=PLAYLIST_PAGE, additional_types=("track",))
    rows, tracks = [], []
    for position, item in enumerate(_paginate(sp, page)):
        track = item.get("track") or item.get("item")
        if not track or track.get("type", "track") != "track":
            continue  # removed/unavailable track or a podcast episode
        ids, names = _artists(track)
        is_local = bool(item.get("is_local") or track.get("is_local"))
        rows.append(
            (
                playlist_id,
                position,
                None if is_local else track.get("id"),
                track.get("name"),
                ids,
                names,
                (track.get("album") or {}).get("name"),
                track.get("duration_ms"),
                item.get("added_at"),
                (item.get("added_by") or {}).get("id"),
                is_local,
            )
        )
        tracks.append(track)
    return rows, tracks


def sync_playlists(con: duckdb.DuckDBPyConnection, sp: Any, force: bool = False) -> dict[str, int]:
    """Mirror your playlists. Tracks are only re-fetched when a playlist's ``snapshot_id`` changed."""
    known = dict(con.execute("SELECT playlist_id, snapshot_id FROM playlists").fetchall())
    synced_at = _now()
    stats = {"playlists": 0, "refreshed": 0, "skipped": 0, "removed": 0, "failed": 0, "tracks": 0}
    seen = set()
    for pl in _paginate(sp, sp.current_user_playlists(limit=50)):
        if not pl or not pl.get("id"):
            continue
        pid = pl["id"]
        seen.add(pid)
        stats["playlists"] += 1
        unchanged = not force and pid in known and known[pid] == pl.get("snapshot_id")
        if unchanged:
            stats["skipped"] += 1
        else:
            try:
                rows, tracks = _playlist_rows(sp, pid)
            except SpotifyException as exc:  # e.g. 403/404 on playlists the app may not read
                console.print(f"[yellow]Skipping playlist {pl.get('name')!r}:[/] {exc.http_status} {exc.msg}")
                stats["failed"] += 1
                if pid in known:
                    continue  # keep the last good copy
                rows, tracks = [], []
                pl = {**pl, "snapshot_id": None}  # force a retry next time
            con.execute("DELETE FROM playlist_tracks WHERE playlist_id = ?", [pid])
            _bulk_insert(con, "playlist_tracks", rows)
            upsert_tracks(con, tracks)
            stats["refreshed"] += 1
            stats["tracks"] += len(rows)
        owner = pl.get("owner") or {}
        con.execute(
            "INSERT OR REPLACE INTO playlists VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                pid,
                pl.get("name"),
                owner.get("id"),
                owner.get("display_name"),
                pl.get("public"),
                pl.get("collaborative"),
                pl.get("description"),
                pl.get("snapshot_id"),
                _playlist_total(pl),
                synced_at,
            ],
        )
    gone = sorted(set(known) - seen)
    if gone:
        con.execute("DELETE FROM playlist_tracks WHERE list_contains(?, playlist_id)", [gone])
        con.execute("DELETE FROM playlists WHERE list_contains(?, playlist_id)", [gone])
    stats["removed"] = len(gone)
    return stats


def known_artist_ids(con: duckdb.DuckDBPyConnection, *, only_missing: bool = True) -> list[str]:
    """Spotify artist ids referenced by the API tables (optionally only those not yet in ``api_artists``)."""
    ids = con.execute(
        """
        WITH ids AS (
            SELECT item_id AS artist_id FROM api_top_items WHERE kind = 'artist'
            UNION SELECT unnest(artist_ids) FROM recent_plays
            UNION SELECT unnest(artist_ids) FROM playlist_tracks
            UNION SELECT unnest(artist_ids) FROM api_tracks
        )
        SELECT DISTINCT artist_id FROM ids
        WHERE artist_id IS NOT NULL
          AND (NOT ? OR artist_id NOT IN (SELECT artist_id FROM api_artists))
        ORDER BY artist_id
        """,
        [only_missing],
    ).fetchall()
    return [r[0] for r in ids if SPOTIFY_ID.match(r[0])]


def enrich_artists(
    con: duckdb.DuckDBPyConnection, sp: Any, refresh: bool = False, batch_size: int = ARTIST_BATCH
) -> int:
    """Fetch genres/followers/popularity/images for known artist ids, ``batch_size`` ids per request."""
    ids = known_artist_ids(con, only_missing=not refresh)
    done = 0
    for i in range(0, len(ids), batch_size):
        batch = ids[i : i + batch_size]
        artists = (sp.artists(batch) or {}).get("artists") or []
        done += upsert_artists(con, artists)
    return done


# --------------------------------------------------------------------------------------------- CLI


def _client() -> Any:
    try:
        return spotify_client.get_client()
    except spotify_client.SpotifyCredentialsMissing as exc:
        console.print(f"[red]{exc}[/]")
        raise typer.Exit(1) from exc


def _run(fn, *args, **kwargs):
    sp = _client()
    con = db.connect()
    try:
        db.apply_schema(con)
        return fn(con, sp, *args, **kwargs)
    finally:
        con.close()


@app.command()
def login() -> None:
    """Authorise this app (opens a browser once) and cache the token in data/.spotify_cache."""
    sp = _client()
    me = sp.current_user() or {}
    console.print(
        f"[green]Logged in[/] as {me.get('display_name') or me.get('id')} "
        f"(token cached in {spotify_client.cache_path()})"
    )


def _print_top(counts: dict[str, int]) -> None:
    console.print("[green]Top items[/] " + ", ".join(f"{k}={v}" for k, v in counts.items()))


@sync_app.command("top")
def top_cmd(
    snapshot_date: datetime | None = typer.Option(
        None, "--date", formats=["%Y-%m-%d"], help="Snapshot date (default: today)."
    ),
) -> None:
    """Snapshot top artists & tracks for short/medium/long term."""
    _print_top(_run(sync_top, snapshot_date.date() if snapshot_date else None))


@sync_app.command("recent")
def recent_cmd() -> None:
    """Append recently played tracks newer than the last sync."""
    console.print(f"[green]Recent plays[/]: {_run(sync_recent)} new")


@sync_app.command("playlists")
def playlists_cmd(
    force: bool = typer.Option(False, "--force", help="Re-fetch tracks even if snapshot_id is unchanged."),
) -> None:
    """Mirror your playlists and their tracks."""
    console.print(f"[green]Playlists[/]: {_run(sync_playlists, force=force)}")


@sync_app.command("all")
def all_cmd(
    enrich: bool = typer.Option(True, "--enrich/--no-enrich", help="Also enrich newly seen artists."),
) -> None:
    """Run sync top, recent and playlists (then enrich new artists)."""
    sp = _client()
    con = db.connect()
    try:
        db.apply_schema(con)
        _print_top(sync_top(con, sp))
        console.print(f"[green]Recent plays[/]: {sync_recent(con, sp)} new")
        console.print(f"[green]Playlists[/]: {sync_playlists(con, sp)}")
        if enrich:
            console.print(f"[green]Artists enriched[/]: {enrich_artists(con, sp)}")
    finally:
        con.close()


@enrich_app.command("artists")
def enrich_artists_cmd(
    refresh: bool = typer.Option(False, "--refresh", help="Re-fetch artists already in api_artists."),
) -> None:
    """Fill api_artists and artist_genres for artist ids already in the API tables (50 per request)."""
    console.print(f"[green]Artists enriched[/]: {_run(enrich_artists, refresh=refresh)}")
