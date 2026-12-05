from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from explore_spotify import db

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def fixtures_dir() -> Path:
    return FIXTURES


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    """Fresh in-memory database with the full schema and marts applied."""
    c = db.connect(":memory:")
    db.apply_schema(c)
    db.build_marts(c)
    yield c
    c.close()


@pytest.fixture
def db_file(tmp_path, monkeypatch) -> Path:
    """An initialised on-disk database that the CLI / Streamlit app will pick up via env var."""
    path = tmp_path / "test.duckdb"
    monkeypatch.setenv("EXPLORE_SPOTIFY_DB_PATH", str(path))
    monkeypatch.setenv("EXPLORE_SPOTIFY_DATA_DIR", str(tmp_path))
    db.init_db(path).close()
    return path
