"""Authenticated Spotify Web API client (spotipy, authorization-code OAuth).

Credentials come from ``.env`` (see ``.env.example``): ``SPOTIPY_CLIENT_ID``, ``SPOTIPY_CLIENT_SECRET`` and
optionally ``SPOTIPY_REDIRECT_URI`` (default ``http://127.0.0.1:8888/callback`` - Spotify no longer accepts
``localhost`` redirect URIs, so register exactly this loopback URI in your app's dashboard).
The OAuth token is cached in ``<data_dir>/.spotify_cache`` (gitignored).

The client is injectable: loaders take an ``sp`` argument, and the CLI resolves it through
:func:`get_client`, which returns the client installed with :func:`override_client` if there is one.
Tests use that to pass a fake - nothing here touches the network until a request is made.

Note: ``audio-features``, ``audio-analysis``, ``recommendations`` and ``related-artists`` are not available to
apps created after Nov 2024, so this project never calls them.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import spotipy
from spotipy.oauth2 import CacheFileHandler, SpotifyOAuth

from explore_spotify.config import Settings, get_settings

SCOPES = (
    "user-top-read",
    "user-read-recently-played",
    "playlist-read-private",
    "playlist-read-collaborative",
    "user-library-read",
)
SCOPE = " ".join(SCOPES)
CACHE_FILENAME = ".spotify_cache"

_override: Any | None = None


class SpotifyCredentialsMissing(RuntimeError):
    """Raised when SPOTIPY_CLIENT_ID / SPOTIPY_CLIENT_SECRET are not configured."""


def cache_path(settings: Settings | None = None) -> Path:
    settings = settings or get_settings()
    return settings.data_dir / CACHE_FILENAME


def make_auth_manager(settings: Settings | None = None, *, open_browser: bool = True) -> SpotifyOAuth:
    """Build the authorization-code OAuth manager. Raises :class:`SpotifyCredentialsMissing` if unset."""
    settings = settings or get_settings()
    if not settings.spotify_configured:
        raise SpotifyCredentialsMissing(
            "Spotify API credentials are not set. Copy .env.example to .env and fill in "
            "SPOTIPY_CLIENT_ID and SPOTIPY_CLIENT_SECRET (create an app at "
            "https://developer.spotify.com/dashboard and add the redirect URI "
            f"{settings.spotify_redirect_uri})."
        )
    path = cache_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    return SpotifyOAuth(
        client_id=settings.spotify_client_id,
        client_secret=settings.spotify_client_secret,
        redirect_uri=settings.spotify_redirect_uri,
        scope=SCOPE,
        cache_handler=CacheFileHandler(cache_path=str(path)),
        open_browser=open_browser,
    )


def make_client(settings: Settings | None = None, *, open_browser: bool = True) -> spotipy.Spotify:
    """A real ``spotipy.Spotify``. spotipy retries 429/5xx itself, honouring ``Retry-After``."""
    return spotipy.Spotify(
        auth_manager=make_auth_manager(settings, open_browser=open_browser),
        requests_timeout=20,
        retries=5,
        status_retries=5,
        backoff_factor=0.5,
    )


def get_client(settings: Settings | None = None) -> Any:
    """The client to use: an injected one (tests) or a freshly authenticated ``spotipy.Spotify``."""
    if _override is not None:
        return _override
    return make_client(settings)


@contextlib.contextmanager
def override_client(sp: Any) -> Iterator[Any]:
    """Temporarily make :func:`get_client` return ``sp`` (e.g. a fake in tests)."""
    global _override
    previous, _override = _override, sp
    try:
        yield sp
    finally:
        _override = previous
