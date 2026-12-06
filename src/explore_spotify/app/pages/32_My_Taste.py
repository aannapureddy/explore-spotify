"""My Taste × Features: your listening joined with audio features, genres and the charts (private).

Mood (valence / energy) over time and by season, genre drift, a mainstream score (were you playing what
was charting at the time?) and your feature profile vs the Top 200's. Analytics live in
``explore_spotify.analytics.mytaste``; data in the private ``mytaste_plays`` mart.
"""

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from plotly.subplots import make_subplots

from explore_spotify.analytics import mytaste as mt
from explore_spotify.app.common import page_setup, plot, query_df, require_data
from explore_spotify.viz import theme

page_setup(
    "My Taste × Features",
    "Your streaming history joined with audio features, genres and the Top 200: mood, genre drift and "
    "how mainstream you are. Private - never exported.",
    icon="🧪",
)
require_data(["plays"], hint="explore-spotify ingest history PATH/TO/my_spotify_data.zip")
require_data(
    ["mytaste_plays"],
    hint="explore-spotify build      # rebuilds the marts (music plays are needed; podcasts are ignored)",
)

YOU, CHART = theme.CATEGORICAL[0], theme.CATEGORICAL[1]


def _data(df: pd.DataFrame, **kwargs) -> None:
    with st.expander("Data"):
        st.dataframe(df, hide_index=True, width="stretch", **kwargs)


def _tint(hex_color: str, alpha: float = 0.15) -> str:
    r, g, b = (int(hex_color[i : i + 2], 16) for i in (1, 3, 5))
    return f"rgba({r}, {g}, {b}, {alpha})"


def _pct(x) -> str:
    return "–" if x is None or pd.isna(x) else f"{x:.0%}"


# --- controls (sidebar) -------------------------------------------------------------------------------

top_country = query_df(*mt.top_country_query())
country = top_country["conn_country"].iloc[0] if len(top_country) else None
detected_tz = mt.guess_timezone(country)
all_zones = query_df("SELECT name FROM pg_timezone_names() WHERE name LIKE '%/%' ORDER BY name")["name"]
zones = ["UTC", *[z for z in all_zones if z != "UTC"]]
if detected_tz not in zones:
    zones.insert(0, detected_tz)

with st.sidebar:
    tz = st.selectbox(
        "Time zone",
        zones,
        index=zones.index(detected_tz),
        help=f"Applied before bucketing by month / season. Guessed from where you streamed most ({country}).",
    )
    all_years = [int(y) for y in query_df(*mt.years_query(tz))["year"]]
    if not all_years:
        st.info("No music plays yet.")
        st.stop()
    if len(all_years) > 1:
        lo, hi = st.select_slider("Years", options=all_years, value=(all_years[0], all_years[-1]))
    else:
        lo = hi = all_years[0]
    southern = st.toggle(
        "Southern-hemisphere seasons",
        value=mt.is_southern(country),
        help="Flip seasons (Dec-Feb = summer). Defaults from your most frequent country.",
    )
years = (lo, hi)
period = str(lo) if lo == hi else f"{lo}–{hi}"

# --- coverage KPIs ------------------------------------------------------------------------------------

cov = query_df(*mt.coverage_query(tz, years)).iloc[0]
k = st.columns(4)
k[0].metric(
    "Feature coverage",
    _pct(cov["feature_share"]),
    help="Share of your listening minutes whose track resolved to the ~90k-track audio-features dataset "
    "(exact id or artist + title match). Every mood / genre / profile chart only sees these minutes.",
)
k[1].metric(
    "Songs with features",
    f"{theme.fmt_int(cov['songs_with_features'])} / {theme.fmt_int(cov['songs'])}",
    help="Distinct songs you streamed (>= 30 s) that have audio features.",
)
k[2].metric(
    "Mainstream score",
    _pct(cov["mainstream"]),
    help="Share of your streams (2017-2021) whose song was on your country's or the Global Top 200 "
    "within ±7 days of the play.",
)
k[3].metric(
    "Streams in chart era",
    _pct(cov["eligible_share"]),
    help="Share of your streams dated 2017-01-01 … 2021-12-31 - the only period with chart data.",
)
feature_share = cov["feature_share"] if pd.notna(cov["feature_share"]) else 0.0
msg = (
    f"{period} · {tz}. **{feature_share:.0%}** of your listening "
    f"({theme.fmt_int(cov['feature_minutes'])} of {theme.fmt_int(cov['minutes'])} minutes) has audio "
    "features: the features dataset covers ~90k tracks, so a personal library is often only partly "
    "covered. Mood, genre and profile charts describe that covered part only."
)
(st.warning if feature_share < 0.5 else st.caption)(msg)
if cov["feature_minutes"] == 0:
    st.info(
        "None of your plays matched the audio-features dataset. Load it with "
        "`explore-spotify ingest tracks` and rebuild (`explore-spotify build`).",
        icon="ℹ️",
    )

tab_mood, tab_genres, tab_main, tab_profile = st.tabs(
    ["🌗 Mood", "🧬 Genre drift", "📈 Mainstream score", "🕸️ You vs the charts"]
)

# --- mood ---------------------------------------------------------------------------------------------

with tab_mood:
    mood = query_df(*mt.monthly_mood_query(tz, years))
    if mood.empty:
        st.info("No feature-covered plays in this period.", icon="ℹ️")
    else:
        mood["month"] = pd.to_datetime(mood["month"])
        fig = make_subplots(
            rows=2, cols=1, shared_xaxes=True, vertical_spacing=0.1, subplot_titles=["Valence", "Energy"]
        )
        for row, col in ((1, "valence"), (2, "energy")):
            fig.add_trace(
                go.Scatter(
                    x=mood["month"],
                    y=mood[col],
                    mode="lines",
                    name=col.title(),
                    line=dict(color=YOU, width=2),
                    customdata=mood[["feature_minutes", "coverage"]].to_numpy(),
                    hovertemplate="%{x|%b %Y}<br>"
                    + col.title()
                    + " %{y:.3f}<br>%{customdata[0]:,.0f} covered min (%{customdata[1]:.0%})<extra></extra>",
                    showlegend=False,
                ),
                row=row,
                col=1,
            )
            fig.update_yaxes(tickformat=".2f", row=row, col=1)
        fig.update_layout(title=f"Monthly mood, minutes-weighted ({period})", height=460, hovermode="x")
        plot(fig)
        st.caption(
            "Valence = musical positiveness, energy = intensity (Spotify audio features, 0–1). Each month "
            "is the minutes-weighted mean over plays with features; hover shows how many minutes that is."
        )

        st.markdown("**Mood quadrant by month**")
        months_num = (mood["month"].dt.year * 12 + mood["month"].dt.month).to_numpy()
        tick_years = sorted(mood["month"].dt.year.unique())
        lo_v = min(mood["valence"].min(), mood["energy"].min(), 0.45) - 0.03
        hi_v = max(mood["valence"].max(), mood["energy"].max(), 0.55) + 0.03
        fig = go.Figure()
        fig.add_trace(
            go.Scatter(
                x=mood["valence"],
                y=mood["energy"],
                mode="lines",
                line=dict(color=theme.AXIS, width=1),
                hoverinfo="skip",
                showlegend=False,
            )
        )
        fig.add_trace(
            go.Scatter(
                x=mood["valence"],
                y=mood["energy"],
                mode="markers",
                marker=dict(
                    color=months_num,
                    colorscale=theme.SEQUENTIAL_SCALE,
                    size=9,
                    line=dict(width=0.5, color="white"),
                    colorbar=dict(
                        title="", thickness=10, tickvals=[y * 12 + 1 for y in tick_years], ticktext=tick_years
                    ),
                ),
                customdata=mood[["month", "feature_minutes"]]
                .assign(month=mood["month"].dt.strftime("%b %Y"))
                .to_numpy(),
                hovertemplate="%{customdata[0]}<br>valence %{x:.3f} · energy %{y:.3f}"
                "<br>%{customdata[1]:,.0f} covered min<extra></extra>",
                showlegend=False,
            )
        )
        fig.add_hline(y=0.5, line=dict(color=theme.AXIS, width=1, dash="dot"))
        fig.add_vline(x=0.5, line=dict(color=theme.AXIS, width=1, dash="dot"))
        for (v_hi, e_hi), label in mt.MOOD_QUADRANTS.items():
            fig.add_annotation(
                x=hi_v if v_hi else lo_v,
                y=hi_v if e_hi else lo_v,
                text=label,
                showarrow=False,
                xanchor="right" if v_hi else "left",
                yanchor="top" if e_hi else "bottom",
                font=dict(color=theme.INK_SECONDARY, size=11),
            )
        fig.update_xaxes(title="valence →", range=[lo_v, hi_v])
        fig.update_yaxes(title="energy →", range=[lo_v, hi_v])
        fig.update_layout(title=f"Valence × energy, one dot per month (darker = later, {period})", height=520)
        plot(fig)
        _data(mood, column_config={"month": st.column_config.DateColumn(format="YYYY-MM")})

        st.markdown("**Mood by season**")
        seas = mt.label_seasons(query_df(*mt.seasonal_mood_query(tz, years, southern)))
        fig = make_subplots(
            rows=2,
            cols=2,
            shared_xaxes=True,
            shared_yaxes=True,
            subplot_titles=mt.SEASONS,
            horizontal_spacing=0.06,
            vertical_spacing=0.12,
        )
        y_min, y_max = int(seas["season_year"].min()), int(seas["season_year"].max())
        for i, season in enumerate(mt.SEASONS):
            s = seas[seas["season"] == season]
            r, c = i // 2 + 1, i % 2 + 1
            fig.add_trace(
                go.Scatter(
                    x=s["valence"],
                    y=s["energy"],
                    mode="lines+markers",
                    line=dict(color=theme.AXIS, width=1),
                    marker=dict(
                        color=s["season_year"],
                        colorscale=theme.SEQUENTIAL_SCALE,
                        cmin=y_min,
                        cmax=max(y_max, y_min + 1),
                        size=10,
                        showscale=i == 0,
                        colorbar=dict(title="", thickness=10, dtick=1),
                    ),
                    customdata=s[["season_year", "feature_minutes"]].to_numpy(),
                    hovertemplate=season
                    + " %{customdata[0]}<br>valence %{x:.3f} · energy %{y:.3f}"
                    + "<br>%{customdata[1]:,.0f} covered min<extra></extra>",
                    showlegend=False,
                ),
                row=r,
                col=c,
            )
            fig.add_hline(y=0.5, line=dict(color=theme.AXIS, width=1, dash="dot"), row=r, col=c)
            fig.add_vline(x=0.5, line=dict(color=theme.AXIS, width=1, dash="dot"), row=r, col=c)
        fig.update_xaxes(range=[lo_v, hi_v])
        fig.update_yaxes(range=[lo_v, hi_v])
        fig.update_xaxes(title_text="valence →", row=2)
        fig.update_yaxes(title_text="energy →", col=1)
        fig.update_layout(
            title=f"Valence × energy per season and year ({'southern' if southern else 'northern'} "
            f"hemisphere, darker = later)",
            height=620,
        )
        plot(fig)
        st.caption(
            "Meteorological seasons; December counts toward the following winter "
            "(Dec 2020 – Feb 2021 = winter 2020)."
        )
        _data(seas, column_config={"season_year": st.column_config.NumberColumn(format="%d")})

# --- genres -------------------------------------------------------------------------------------------

with tab_genres:
    genres = query_df(*mt.genre_monthly_query(tz, years))
    if genres.empty:
        st.info("None of your plays in this period have genres.", icon="ℹ️")
    else:
        genres = mt.complete_genre_grid(genres)
        genres["month"] = pd.to_datetime(genres["month"])
        order = genres[["genre", "genre_rank"]].drop_duplicates().sort_values("genre_rank")["genre"].tolist()
        named = [g for g in order if g != mt.OTHER]
        colors = {**theme.color_map(named, max_series=mt.TOP_GENRES), mt.OTHER: theme.OTHER_COLOR}
        fig = go.Figure()
        for g in order:
            s = genres[genres["genre"] == g]
            fig.add_trace(
                go.Scatter(
                    x=s["month"],
                    y=s["share"],
                    name=g,
                    mode="lines",
                    stackgroup="one",
                    line=dict(width=0.5, color=colors[g]),
                    fillcolor=colors[g],
                    customdata=s["minutes"],
                    hovertemplate=g + " · %{x|%b %Y}<br>%{y:.0%} · %{customdata:,.0f} min<extra></extra>",
                )
            )
        fig.update_yaxes(tickformat=".0%", range=[0, 1])
        fig.update_layout(
            title=f"Genre share of your monthly listening (top {mt.TOP_GENRES} + Other, {period})",
            height=480,
            legend_traceorder="normal",  # stacked areas default to a reversed legend
        )
        plot(fig)
        st.caption(
            f"Genres come from the audio-features dataset ({mt.TOP_GENRES} most-played genres across all "
            "your years; colours stay fixed when you change the period). A track filed under several "
            f"genres splits its minutes between them. Covers {_pct(cov['genre_share'])} of your minutes."
        )
        _data(
            genres.sort_values(["month", "genre_rank"]),
            column_config={
                "month": st.column_config.DateColumn(format="YYYY-MM"),
                "share": st.column_config.NumberColumn(format="percent"),
                "minutes": st.column_config.NumberColumn(format="%.0f"),
            },
        )

# --- mainstream ---------------------------------------------------------------------------------------

with tab_main:
    st.info(
        "Chart data covers **2017-01-01 … 2021-12-31** (daily Top 200 for 70 countries + Global), so the "
        "mainstream score is only computed for streams in 2017–2021. A stream counts as *mainstream* when "
        "its song was on the Top 200 of the country you played it in, or the Global Top 200, within ±7 "
        "days. Songs are matched by track id, the resolved audio-features track, or artist + title.",
        icon="🗓️",
    )
    ms = query_df(*mt.mainstream_monthly_query(tz, years))
    if ms.empty:
        st.info(f"No streams in {period} overlap the chart data (2017–2021).", icon="ℹ️")
    else:
        ms["month"] = pd.to_datetime(ms["month"])
        fig = go.Figure()
        series = [
            ("mainstream", "Either chart", theme.CATEGORICAL[0]),
            ("local_share", "Your country's Top 200", theme.CATEGORICAL[1]),
            ("global_share", "Global Top 200", theme.CATEGORICAL[2]),
        ]
        for col, label, color in series:
            fig.add_trace(
                go.Scatter(
                    x=ms["month"],
                    y=ms[col],
                    name=label,
                    mode="lines",
                    line=dict(color=color, width=2),
                    customdata=ms["streams"],
                    hovertemplate=label
                    + " · %{x|%b %Y}<br>%{y:.1%} of %{customdata:,} streams<extra></extra>",
                )
            )
        fig.update_yaxes(tickformat=".0%", rangemode="tozero")
        fig.update_layout(title="Share of your monthly streams that were charting at the time", height=420)
        plot(fig)
        _data(
            ms,
            column_config={
                "month": st.column_config.DateColumn(format="YYYY-MM"),
                **{c: st.column_config.NumberColumn(format="percent") for c, _, _ in series},
            },
        )

        min_streams = st.slider("Minimum streams per artist (2017–2021)", 1, 200, 20)
        artists = query_df(*mt.artist_mainstream_query(tz, years, min_streams))
        top_main, top_niche = mt.most_mainstream_and_niche(artists, 10)
        if artists.empty:
            st.info("No artist has enough streams in the chart era - lower the minimum.", icon="ℹ️")
        else:
            hover = (
                "%{y}<br>%{customdata[4]:.0%} charting · %{customdata[0]:,} of %{customdata[1]:,} streams"
                "<br>%{customdata[2]} of %{customdata[3]} songs charted<extra></extra>"
            )
            cd_cols = ["charting_streams", "streams", "charting_songs", "songs", "mainstream"]
            c1, c2 = st.columns(2)
            # Mainstream: bar length = share charting. Niche: most are at 0 %, so bar length = streams.
            for col, df, title, x_col, x_title in (
                (c1, top_main, "Most mainstream artists", "mainstream", "share of streams charting"),
                (c2, top_niche, "Most niche artists (most-streamed, least charting)", "streams", "streams"),
            ):
                with col:
                    fig = go.Figure(
                        go.Bar(
                            x=df[x_col],
                            y=df["artist"],
                            orientation="h",
                            marker_color=YOU,
                            customdata=df[cd_cols].to_numpy(),
                            text=[f"{v:.0%}" for v in df["mainstream"]],
                            textposition="auto",
                            hovertemplate=hover,
                        )
                    )
                    fig.update_yaxes(autorange="reversed", showgrid=False)
                    fig.update_xaxes(title=x_title, tickformat=".0%" if x_col == "mainstream" else ",")
                    if x_col == "mainstream":
                        fig.update_xaxes(range=[0, 1])
                    fig.update_layout(title=title, height=160 + 28 * max(len(df), 1))
                    plot(fig)
            st.caption(
                "Bar labels: share of each artist's 2017–2021 streams that were charting. Niche = the lowest "
                "shares, ties broken by most streams - artists you play a lot that (almost) never charted."
            )
            _data(artists, column_config={"mainstream": st.column_config.NumberColumn(format="percent")})

# --- profile radar ------------------------------------------------------------------------------------

with tab_profile:
    chart_countries = query_df(*mt.chart_countries_query())["country"].tolist()
    if not chart_countries:
        st.info("No chart data loaded: `explore-spotify ingest charts PATH`.", icon="ℹ️")
        st.stop()
    own = (country or "").lower()
    options = ["global"] + ([own] if own in chart_countries and own != "global" else [])
    options += [c for c in chart_countries if c not in options]
    chart_country = st.selectbox(
        "Compare with",
        options,
        format_func=lambda c: "Global Top 200" if c == "global" else f"{c.upper()} Top 200",
    )
    chart_label = "Global Top 200" if chart_country == "global" else f"{chart_country.upper()} Top 200"
    mine = query_df(*mt.profile_query(tz, years))
    chart = query_df(*mt.chart_profile_query(tz, years, chart_country))
    same_period = len(chart) and pd.notna(chart["valence"].iloc[0])
    if not same_period:
        # No overlap with the chart era: fall back to the whole chart period, and say so.
        chart = query_df(*mt.chart_profile_query(tz, None, chart_country))
    if mine.empty or pd.isna(mine["valence"].iloc[0]) or pd.isna(chart["valence"].iloc[0]):
        st.info("Not enough feature-covered plays (or chart months) to compare.", icon="ℹ️")
    else:
        prof = mt.profile_long(mine, chart, chart_label)
        labels = prof["label"].tolist()
        fig = go.Figure()
        for name, col, color in (("You", "you", YOU), (chart_label, chart_label, CHART)):
            fig.add_trace(
                go.Scatterpolar(
                    r=[*prof[col], prof[col].iloc[0]],
                    theta=[*labels, labels[0]],
                    name=name,
                    mode="lines+markers",
                    line=dict(color=color, width=2),
                    marker=dict(size=6),
                    fill="toself",
                    fillcolor=_tint(color),
                    hovertemplate=name + "<br>%{theta}: %{r:.3f}<extra></extra>",
                )
            )
        fig.update_layout(
            title=f"Your feature profile vs the {chart_label}",
            polar=dict(
                radialaxis=dict(range=[0, 1], gridcolor=theme.GRID), angularaxis=dict(gridcolor=theme.GRID)
            ),
            height=560,
            margin=dict(l=40, r=40, b=40),
        )
        plot(fig)
        first, last = pd.Timestamp(chart["first_month"].iloc[0]), pd.Timestamp(chart["last_month"].iloc[0])
        st.caption(
            f"You: minutes-weighted over {theme.fmt_int(mine['feature_minutes'].iloc[0])} feature-covered "
            f"minutes ({period}). {chart_label}: stream-weighted over the "
            f"{int(chart['months'].iloc[0])} month(s) {first:%b %Y} – {last:%b %Y}"
            + (
                " in which you also listened"
                if same_period
                else " (none of your months overlap the chart data, so the whole chart period is used)"
            )
            + f"; {chart['covered_streams'].iloc[0] / chart['streams'].iloc[0]:.0%} of its streams "
            "have features."
        )
        _data(
            prof.drop(columns=["feature"]),
            column_config={"difference": st.column_config.NumberColumn(format="%+.3f")},
        )

        st.markdown("**Genres that sound most like you**")
        fingerprint = query_df(*mt.genre_fingerprint_query())
        if fingerprint.empty:
            st.caption("Genre fingerprints need the audio-features dataset.")
        else:
            close = mt.nearest_genres(fingerprint, mine, 8)
            st.dataframe(
                close,
                hide_index=True,
                width="stretch",
                column_config={
                    "distance": st.column_config.NumberColumn(format="%.3f"),
                    **{f: st.column_config.NumberColumn(format="%.2f") for f in mt.PROFILE_FEATURES},
                },
            )
            st.caption(
                "Euclidean distance between your profile and each genre's mean audio features "
                "(Audio Feature Lab fingerprints) over the seven 0–1 features above."
            )
