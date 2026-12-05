"""Streamlit entry point: `explore-spotify app` or `streamlit run src/explore_spotify/app/Home.py`."""

import streamlit as st

from explore_spotify import db
from explore_spotify.app.common import get_con, page_setup
from explore_spotify.viz.theme import fmt_int

page_setup("explore-spotify", "Charts, audio features and your own listening history, on DuckDB.", icon="🎧")

con = get_con().cursor()
rows = con.execute(
    "SELECT table_name, visibility, source FROM table_registry ORDER BY source, table_name"
).fetchall()

SOURCES = {
    "charts": ("Historical charts", "explore-spotify ingest charts PATH"),
    "tracks": ("Audio features", "explore-spotify ingest tracks"),
    "history": ("Your streaming history", "explore-spotify ingest history PATH"),
    "api": ("Live Spotify API", "explore-spotify api sync top"),
}

st.subheader("Data sources")
cols = st.columns(len(SOURCES))
for col, (source, (label, cmd)) in zip(cols, SOURCES.items(), strict=True):
    tables = [t for t, _, s in rows if s == source]
    total = sum(db.row_count(con, t) for t in tables)
    with col:
        st.metric(label, fmt_int(total) + " rows")
        if total == 0:
            st.caption(f"Load with `{cmd}`")

st.subheader("Pages")
st.markdown(
    """
Use the sidebar to explore. Pages are grouped by source:
**10–19** charts · **20–29** audio features · **30–39** your listening history ·
**40–49** live API · **90** SQL console.
"""
)
