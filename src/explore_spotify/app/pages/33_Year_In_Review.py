"""Year in Review: a Wrapped-style story of one year of your streaming history (private).

Story cards with big numbers - minutes, top artists / songs / albums, top genre, biggest day, peak hour,
new artists, most-skipped song, longest streak, your top song's journey and the change vs the year
before - plus a shareable summary card (PNG via kaleido, or standalone HTML).
Analytics in ``explore_spotify.analytics.wrapped``; data in the private ``mylistening_plays`` mart and
(for genres / audio features) the private ``plays_enriched`` view.
"""

import html
import re

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from explore_spotify.analytics import mylistening as ml
from explore_spotify.analytics import wrapped as wr
from explore_spotify.app.common import page_setup, plot, query_df, require_data
from explore_spotify.viz import theme

page_setup(
    "Year in Review",
    "Your year in music, Wrapped-style - for any year in your history. Private - never exported.",
    icon="🎁",
)
require_data(["plays"], hint="explore-spotify ingest history PATH/TO/my_spotify_data.zip")

# --- controls (one row) -------------------------------------------------------------------------------

top_country = query_df(*ml.top_country_query())
detected_tz = ml.guess_timezone(top_country["conn_country"].iloc[0] if len(top_country) else None)
all_zones = query_df("SELECT name FROM pg_timezone_names() WHERE name LIKE '%/%' ORDER BY name")["name"]
zones = ["UTC", *[z for z in all_zones if z != "UTC"]]
if detected_tz not in zones:
    zones.insert(0, detected_tz)

c1, c2 = st.columns([1, 2])
with c2:
    tz = st.selectbox(
        "Time zone",
        zones,
        index=zones.index(detected_tz),
        help="Days, hours and years are counted in this zone. Default guessed from where you streamed most.",
    )
years = [int(y) for y in query_df(*ml.years_query(tz, False))["year"]]
if not years:
    st.info("No music plays yet - Year in Review covers music only (no podcasts).", icon="ℹ️")
    st.stop()
with c1:
    year = int(st.selectbox("Year", list(reversed(years))))

frames = {name: query_df(sql, params) for name, (sql, params) in wr.queries(tz, year).items()}
w = wr.assemble(frames, year, tz)
MIN = st.column_config.NumberColumn(format="%.0f")


def md(s) -> str:
    """Escape a name for st.markdown (track names like "$uicideboy$" or "*NSYNC" must not format)."""
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|$<>~])", r"\\\1", str(s))


def hero(value: str, label: str = "", bold: str = "") -> None:
    """A big number in the system sans with its label underneath (``bold`` is appended in bold)."""
    label_html = html.escape(label) + (f" <b>{html.escape(bold)}</b>" if bold else "")
    st.markdown(
        f"<div style='font-family:{theme.FONT};font-size:4.5rem;font-weight:700;line-height:1.05'>"
        f"{html.escape(value)}</div><div style='opacity:.7'>{label_html}</div>",
        unsafe_allow_html=True,
    )


def ranked_list(df: pd.DataFrame, name: str, sub: str | None = None) -> None:
    if df.empty:
        st.caption("Nothing yet.")
        return
    lines = []
    for i, r in enumerate(df.itertuples(), start=1):
        extra = f" · {md(getattr(r, sub))}" if sub and pd.notna(getattr(r, sub)) else ""
        lines.append(f"{i}. **{md(getattr(r, name))}**{extra} — {r.minutes:,.0f} min")
    st.markdown("\n".join(lines))


# --- 1. minutes ---------------------------------------------------------------------------------------

with st.container(border=True):
    st.markdown(f"#### In {year} you listened for")
    hero(f"{w.minutes:,.0f}", "minutes of music")
    m = st.columns(4)
    m[0].metric("Hours", f"{w.hours:,.0f}")
    m[1].metric("Streams", f"{w.streams:,}", help="Plays of at least 30 s (Spotify's convention).")
    m[2].metric("Different songs", f"{w.unique_tracks:,}")
    m[3].metric("Active days", f"{w.active_days}")

# --- 2. top artists / songs / albums ------------------------------------------------------------------

cols = st.columns(3)
with cols[0], st.container(border=True):
    st.markdown("#### Top artists")
    ranked_list(w.top_artists, "artist")
with cols[1], st.container(border=True):
    st.markdown("#### Top songs")
    ranked_list(w.top_tracks, "track", "artist")
with cols[2], st.container(border=True):
    st.markdown("#### Top albums")
    ranked_list(w.top_albums, "album", "artist")
st.caption("Ranked by minutes listened.")

# --- 3. genre & sound ---------------------------------------------------------------------------------

with st.container(border=True):
    st.markdown("#### Your top genre")
    if len(w.top_genres):
        hero(w.top_genres["genre"].iloc[0], f"{w.top_genres['minutes'].iloc[0]:,.0f} minutes")
        if len(w.top_genres) > 1:
            st.markdown("Then: " + " · ".join(f"**{md(g)}**" for g in w.top_genres["genre"].iloc[1:]))
        st.caption(
            f"Genres are known for {w.genre_coverage:.0%} of the year's minutes (songs matched to the "
            "audio-features dataset); a song with several genres counts towards each."
        )
    else:
        st.caption(
            "No genres for this year - songs are matched to the audio-features dataset for genres. "
            "Load it with `explore-spotify ingest tracks PATH` and run `explore-spotify build`."
        )
    if w.sound:
        sc = st.columns(len(w.sound))
        for col, (feat, v) in zip(sc, w.sound.items(), strict=True):
            if v["year"] is None:
                continue
            diff = None if v["all"] is None else round((v["year"] - v["all"]) * 100)
            delta = f"{diff:+d} pts vs all-time" if diff else None  # no arrow for "no change"
            col.metric(
                feat.capitalize(),
                f"{v['year'] * 100:.0f} / 100",
                delta=delta,
                delta_color="off",
                help=f"Minute-weighted average Spotify '{feat}' (0-100) over matched songs.",
            )

# --- 4. when you listened -----------------------------------------------------------------------------

cols = st.columns(4)
with cols[0], st.container(border=True):
    st.metric(
        "Biggest listening day",
        f"{w.biggest_day:%a %b} {w.biggest_day.day}" if w.biggest_day else "–",
        help="The day with the most minutes.",
    )
    st.caption(f"{w.biggest_day_minutes:,.0f} min · {w.biggest_day_streams:,} streams")
with cols[1], st.container(border=True):
    st.metric("Peak hour", "–" if w.top_hour is None else f"{w.top_hour:02d}:00")
    st.caption(f"{wr.fmt_hour(w.top_hour)} · {w.top_hour_minutes:,.0f} min across the year ({tz})")
with cols[2], st.container(border=True):
    st.metric("Favourite weekday", w.top_weekday or "–")
    st.caption(f"{w.top_weekday_minutes:,.0f} min")
with cols[3], st.container(border=True):
    st.metric("Longest streak", f"{w.streak.days} days")
    if w.streak.start:
        st.caption(f"{w.streak.start:%b} {w.streak.start.day} → {w.streak.end:%b} {w.streak.end.day}")

# --- 5. discoveries & skips ---------------------------------------------------------------------------

cols = st.columns(2)
with cols[0], st.container(border=True):
    st.markdown("#### New artists discovered")
    hero(f"{w.new_artists:,}", "artists you streamed for the first time ever")
    if w.first_year:
        st.caption(f"Your history starts in {year}, so every artist counts as new.")
    if len(w.new_artists_top):
        st.markdown("Favourite finds: " + " · ".join(f"**{md(a)}**" for a in w.new_artists_top["artist"]))
with cols[1], st.container(border=True):
    st.markdown("#### Most-skipped song")
    if len(w.most_skipped):
        s = w.most_skipped.iloc[0]
        hero(f"{int(s['skips']):,}", "skips of", s["track"])
        by = f"by {md(s['artist'])} · " if pd.notna(s["artist"]) else ""
        st.caption(f"{by}skipped {int(s['skips']):,} of {int(s['plays']):,} plays")
    else:
        st.caption("You didn't skip anything this year.")
    st.caption("A skip is a play shorter than 30 s, or one Spotify marked as skipped.")

# --- 6. top song's journey ----------------------------------------------------------------------------

if w.top_track:
    with st.container(border=True):
        st.markdown("#### Your top song's journey")
        tm = w.top_track_monthly
        by_artist = f" by {w.top_track_artist}" if w.top_track_artist else ""
        fig = go.Figure(
            go.Scatter(
                x=tm["month"],
                y=tm["streams"],
                mode="lines+markers",
                line=dict(color=theme.CATEGORICAL[0], width=2),
                marker=dict(size=8),
                customdata=tm[["plays", "minutes"]].to_numpy(),
                hovertemplate=(
                    "%{x|%B}: %{y} streams<br>"
                    "%{customdata[0]} plays · %{customdata[1]:,.0f} min<extra></extra>"
                ),
            )
        )
        fig.update_layout(
            title=f"“{w.top_track}”{by_artist}: streams per month",
            height=260,
        )
        fig.update_xaxes(tickformat="%b", dtick="M1", showgrid=False)
        fig.update_yaxes(title="Streams", rangemode="tozero")
        plot(fig)
        with st.expander("Data"):
            st.dataframe(tm, hide_index=True, column_config={"minutes": MIN})

# --- 7. vs the previous year --------------------------------------------------------------------------

with st.container(border=True):
    st.markdown(f"#### {year} vs {year - 1}")
    cols = st.columns(2)
    cols[0].metric(
        "Minutes",
        f"{w.minutes:,.0f}",
        delta=None if w.delta_minutes is None else f"{w.delta_minutes:+,.0f} min",
    )
    cols[0].markdown(wr.change_text(w.delta_minutes, w.prev_minutes, "min", w.prev_year))
    cols[1].metric(
        "New artists",
        f"{w.new_artists:,}",
        delta=None if w.delta_new_artists is None else f"{w.delta_new_artists:+,}",
    )
    cols[1].markdown(wr.change_text(w.delta_new_artists, w.prev_new_artists, "artists", w.prev_year))
    with st.expander("Data"):
        st.dataframe(
            w.by_year,
            hide_index=True,
            column_config={"year": st.column_config.NumberColumn(format="%d"), "minutes": MIN},
        )

with st.expander("All the numbers"):
    for label, df in (
        ("Top artists", w.top_artists),
        ("Top songs", w.top_tracks),
        ("Top albums", w.top_albums),
        ("Top genres", w.top_genres),
        ("New artists (top 5)", w.new_artists_top),
        ("Most skipped", w.most_skipped),
    ):
        st.markdown(f"**{label}**")
        st.dataframe(df, hide_index=True, column_config={"minutes": MIN})

# --- 8. share -----------------------------------------------------------------------------------------

st.subheader("Share")
card = wr.summary_figure(w)
st.caption("A single summary card (1080 × 1350). Hover works here; the PNG is a static image.")
plot(card, width="content", config={"displayModeBar": False})

png_key = f"wrapped_png::{tz}::{year}"
dl = st.columns(3)
with dl[0]:
    if st.button("Render PNG", help="Renders the card with kaleido (needs a Chrome/Chromium binary)."):
        with st.spinner("Rendering…"):
            st.session_state[png_key] = wr.try_png(card, scale=1)
png, err = st.session_state.get(png_key, (None, None))
with dl[1]:
    if png:
        st.download_button("Download PNG", png, file_name=f"year-in-review-{year}.png", mime="image/png")
with dl[2]:
    st.download_button(
        "Download HTML",
        lambda: wr.to_html(card),  # built only when clicked (plotly.js inlined: ~5 MB)
        file_name=f"year-in-review-{year}.html",
        mime="text/html",
        help="A standalone page of the card - works without kaleido; open it and screenshot or print.",
    )
if err:
    st.warning(
        "Couldn't render a PNG - kaleido needs a Chrome/Chromium browser. Install one for kaleido with "
        "`uv run plotly_get_chrome` (or `uv run kaleido_get_chrome`), then try again; meanwhile use "
        f"**Download HTML**.\n\n`{err[:300]}`",
        icon="⚠️",
    )
