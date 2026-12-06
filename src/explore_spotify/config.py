"""Runtime configuration, read from environment variables and an optional ``.env`` file."""

from __future__ import annotations

from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="EXPLORE_SPOTIFY_", extra="ignore", populate_by_name=True
    )

    data_dir: Path = Path("data")
    db_path: Path | None = None
    # Optional DuckDB memory cap, e.g. "6GB" (useful on CI runners); DuckDB spills to disk beyond it.
    duckdb_memory_limit: str | None = None

    spotify_client_id: str | None = Field(
        default=None, validation_alias=AliasChoices("SPOTIPY_CLIENT_ID", "EXPLORE_SPOTIFY_SPOTIFY_CLIENT_ID")
    )
    spotify_client_secret: str | None = Field(
        default=None,
        validation_alias=AliasChoices("SPOTIPY_CLIENT_SECRET", "EXPLORE_SPOTIFY_SPOTIFY_CLIENT_SECRET"),
    )
    spotify_redirect_uri: str = Field(
        default="http://127.0.0.1:8888/callback",
        validation_alias=AliasChoices("SPOTIPY_REDIRECT_URI", "EXPLORE_SPOTIFY_SPOTIFY_REDIRECT_URI"),
    )

    @property
    def database(self) -> Path:
        return self.db_path if self.db_path is not None else self.data_dir / "explore_spotify.duckdb"

    @property
    def raw_dir(self) -> Path:
        """Where loaders cache downloaded source files."""
        return self.data_dir / "raw"

    @property
    def spotify_configured(self) -> bool:
        return bool(self.spotify_client_id and self.spotify_client_secret)


def get_settings() -> Settings:
    """Fresh settings each call so tests and the Streamlit app can change env vars at runtime."""
    return Settings()
