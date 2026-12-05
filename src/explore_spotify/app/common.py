"""Helpers shared by every Streamlit page.

Typical page::

    import streamlit as st
    from explore_spotify.app.common import page_setup, query_df, require_data

    page_setup("Chart Explorer", "Rank trajectories across countries", icon="📈")
    require_data(["chart_entries"], hint="explore-spotify ingest charts PATH")
    df = query_df("SELECT ... WHERE country = ?", [country])
"""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from typing import Any

import duckdb
import pandas as pd
import streamlit as st

from explore_spotify import db
from explore_spotify.config import get_settings
from explore_spotify.viz import theme  # noqa: F401  (registers the Plotly template)


@st.cache_resource(show_spinner=False)
def _connection(path: str) -> duckdb.DuckDBPyConnection:
    return db.connect(path, read_only=True)


def get_con() -> duckdb.DuckDBPyConnection:
    """Read-only connection to the project database (one per database path per server)."""
    return _connection(str(get_settings().database))


@st.cache_data(show_spinner=False, ttl=600)
def _query(path: str, sql: str, params: tuple | None) -> pd.DataFrame:
    con = _connection(path).cursor()
    return con.execute(sql, list(params) if params else None).df()


def query_df(sql: str, params: Sequence[Any] | None = None) -> pd.DataFrame:
    """Cached query -> DataFrame. Use ``?`` placeholders for parameters."""
    return _query(str(get_settings().database), sql, tuple(params) if params else None)


def row_count(table: str) -> int:
    return db.row_count(get_con().cursor(), table)


def page_setup(title: str, subtitle: str = "", icon: str = "🎧") -> None:
    with contextlib.suppress(st.errors.StreamlitAPIException):  # already set, e.g. in tests
        st.set_page_config(page_title=f"{title} · explore-spotify", page_icon=icon, layout="wide")
    st.title(f"{icon} {title}")
    if subtitle:
        st.caption(subtitle)


def require_data(tables: Sequence[str], hint: str) -> None:
    """Stop the page with a friendly message if any required table is empty."""
    missing = [t for t in tables if row_count(t) == 0]
    if missing:
        st.info(
            f"No data yet in {', '.join(f'`{t}`' for t in missing)}. Load it with:\n\n```\n{hint}\n```",
            icon="ℹ️",
        )
        st.stop()


def plot(fig, **kwargs):
    """Render a Plotly figure full-width with the project theme.

    Returns whatever ``st.plotly_chart`` returns, e.g. the selection event when called with
    ``on_select="rerun"`` (pass a ``key`` too).
    """
    kwargs.pop("use_container_width", None)  # deprecated in Streamlit >= 1.4x
    kwargs.setdefault("width", "stretch")
    return st.plotly_chart(fig, **kwargs)
