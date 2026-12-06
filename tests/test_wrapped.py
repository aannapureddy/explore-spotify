"""Year in Review (page 33): analytics, summary card and page, on tiny hand-written plays (no real data).

Fixture ``tests/fixtures/wrapped/plays.csv`` (UTC end times; music unless noted):

* 2022: Alpha "One" twice (3 min each) -> Alpha is discovered in 2022.
* 2023: One x2 + Two + Three (4 min each, Jan 10-12: a 3-day streak, Jan 12 = biggest day, 8 min),
  Gamma "Long" (6 min, Mar 5), on Mar 6 three short / skipped plays (Two 10 s, Two 50 s flagged
  skipped, One 20 s), Delta "Blip" 15 s (never streamed -> not discovered), and a podcast (ignored).
"""

from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from explore_spotify import db
from explore_spotify.analytics import wrapped as wr

PAGE = Path(__file__).parents[1] / "src" / "explore_spotify" / "app" / "pages" / "33_Year_In_Review.py"
NY = "America/New_York"
MIN_2023 = (4 * 4 + 6) + (10 + 50 + 20 + 15) / 60  # every play counts towards minutes


def _load(con, fixtures_dir, features: bool = True):
    con.execute(
        """
        INSERT INTO plays (play_key, ts, ms_played, content_type, track_id, track_uri, track_name,
                           artist_name, album_name, episode_name, show_name, skipped, conn_country)
        SELECT play_key, ts::TIMESTAMPTZ, ms_played, content_type, track_id,
               CASE WHEN track_id IS NOT NULL THEN 'spotify:track:' || track_id END,
               track_name, artist_name, album_name, episode_name, show_name, skipped, conn_country
        FROM read_csv(?, header = true, all_varchar = false, types = {'ts': 'VARCHAR', 'skipped': 'BOOLEAN'})
        """,
        [str(fixtures_dir / "wrapped" / "plays.csv")],
    )
    if features:  # "One" and "Long" resolve to audio features + genres; the rest don't
        con.execute(
            """
            INSERT INTO track_features (track_id, danceability, energy, valence)
            VALUES ('WrapOne0000000000000a', 0.8, 0.6, 0.5), ('WrapLong000000000000d', 0.2, 0.3, 0.1)
            """
        )
        con.execute(
            """
            INSERT INTO track_genres VALUES ('WrapOne0000000000000a', 'pop', 'tracks'),
                ('WrapLong000000000000d', 'ambient', 'tracks'), ('WrapLong000000000000d', 'pop', 'tracks')
            """
        )
    db.build_marts(con)


@pytest.fixture
def plays(con, fixtures_dir):
    _load(con, fixtures_dir)
    return con


def test_builds_on_empty_db(con):
    w = wr.wrapped(con, "UTC", 2023)
    assert not w.has_data and w.minutes == 0 and w.top_track is None
    fig = wr.summary_figure(w)  # an empty card still renders
    assert fig.layout.width == wr.CARD_WIDTH


def test_headline_numbers(plays):
    w = wr.wrapped(plays, "UTC", 2023)
    assert w.has_data
    assert w.minutes == pytest.approx(MIN_2023)
    assert (w.plays, w.streams) == (9, 6)  # podcast excluded; the 50 s skip is still a stream
    assert w.active_days == 6
    assert w.top_artists["artist"].tolist() == ["Alpha", "Gamma", "Beta", "Delta"]
    assert w.top_artists["minutes"].iloc[0] == pytest.approx(12 + 20 / 60)
    assert w.top_tracks["track"].tolist()[:3] == ["One", "Long", "Two"]
    assert w.top_albums["album"].tolist() == ["First LP", "G LP", "B Side", "Second LP"]  # Blip: no album
    assert w.top_albums.iloc[0][["artist", "tracks"]].tolist() == ["Alpha", 1]


def test_days_hours_streak(plays):
    w = wr.wrapped(plays, "UTC", 2023)
    assert (w.biggest_day, w.biggest_day_streams) == (date(2023, 1, 12), 2)
    assert w.biggest_day_minutes == pytest.approx(8.0)
    assert (w.top_hour, w.top_hour_minutes) == (8, pytest.approx(12.0))
    assert w.top_weekday == "Thu"  # 2023-01-12
    assert (w.streak.days, w.streak.start, w.streak.end) == (3, date(2023, 1, 10), date(2023, 1, 12))


def test_timezone_shifts_hours(plays):
    w = wr.wrapped(plays, NY, 2023)
    assert w.top_hour == 3  # 08:00 UTC = 03:00 EST
    assert w.minutes == pytest.approx(MIN_2023)


def test_discoveries_and_previous_year(plays):
    w = wr.wrapped(plays, "UTC", 2023)
    assert w.new_artists == 2  # Beta, Gamma; Alpha was 2022, Delta was never streamed >= 30 s
    assert set(w.new_artists_top["artist"]) == {"Beta", "Gamma"}
    assert w.new_artists_top["artist"].iloc[0] == "Gamma"  # 6 min > 5 min
    assert not w.first_year
    assert (w.prev_year, w.prev_minutes, w.prev_new_artists) == (2022, pytest.approx(6.0), 1)
    assert w.delta_minutes == pytest.approx(MIN_2023 - 6)
    assert w.delta_new_artists == 1
    w22 = wr.wrapped(plays, "UTC", 2022)
    assert w22.first_year and w22.new_artists == 1
    assert w22.prev_minutes is None and w22.delta_minutes is None
    assert w.by_year["year"].tolist() == [2022, 2023]


def test_most_skipped(plays):
    w = wr.wrapped(plays, "UTC", 2023)
    top = w.most_skipped.iloc[0]
    assert (top["track"], top["artist"], top["skips"], top["plays"]) == ("Two", "Beta", 2, 3)
    assert w.most_skipped["track"].tolist() == ["Two", "Blip", "One"]  # ties: higher skip rate first
    assert w.most_skipped.set_index("track").loc["One", "skips"] == 1


def test_top_song_journey(plays):
    w = wr.wrapped(plays, "UTC", 2023)
    assert (w.top_track, w.top_track_artist) == ("One", "Alpha")
    m = w.top_track_monthly
    assert len(m) == 12 and m["month"].iloc[0] == pd.Timestamp("2023-01-01")
    assert m["streams"].tolist()[:3] == [2, 0, 0]
    assert m["plays"].tolist()[:3] == [2, 0, 1]  # the 20 s play in March is a play, not a stream
    assert m["streams"].sum() == 2


def test_genres_and_sound(plays):
    w = wr.wrapped(plays, "UTC", 2023)
    assert w.top_genres["genre"].tolist() == ["pop", "ambient"]
    one_min, long_min = 8 + 20 / 60, 6.0
    assert w.top_genres["minutes"].tolist() == pytest.approx([one_min + long_min, long_min])
    assert w.genre_coverage == pytest.approx((one_min + long_min) / MIN_2023)
    assert w.feature_coverage == pytest.approx(w.genre_coverage)
    energy = (0.6 * one_min + 0.3 * long_min) / (one_min + long_min)
    assert w.sound["energy"]["year"] == pytest.approx(energy)
    assert w.sound["energy"]["all"] == pytest.approx(
        (0.6 * (one_min + 6) + 0.3 * long_min) / (one_min + 6 + 6)
    )


def test_history_alone(con, fixtures_dir):
    _load(con, fixtures_dir, features=False)
    w = wr.wrapped(con, "UTC", 2023)
    assert w.has_data and w.top_genres.empty and w.sound == {}
    assert w.genre_coverage == 0 and w.top_artists["artist"].iloc[0] == "Alpha"


def test_longest_streak_and_monthly_series():
    assert wr.longest_streak([]).days == 0
    s = wr.longest_streak(
        [date(2024, 1, 5), date(2024, 1, 1), date(2024, 1, 2), date(2024, 1, 2), date(2024, 1, 4)]
    )
    assert (s.days, s.start, s.end) == (2, date(2024, 1, 1), date(2024, 1, 2))
    s = wr.longest_streak(pd.Series(pd.to_datetime(["2024-02-28", "2024-02-29", "2024-03-01"])))
    assert s.days == 3  # across a leap day
    m = wr.monthly_series(pd.DataFrame(columns=["month", "streams", "plays", "minutes"]), 2024)
    assert len(m) == 12 and m["streams"].sum() == 0


def test_change_text():
    assert wr.change_text(120.0, 1000.0, "min", 2023) == "▲ up 120 min (+12%) vs 2023"
    assert wr.change_text(-4.0, 1000.0, "min", 2023) == "▼ down 4 min (-0.4%) vs 2023"
    assert wr.change_text(0, 5, "artists", 2023).startswith("■ same as 2023")
    assert wr.change_text(-1, 1, "artists", 2023) == "▼ down 1 artist (-100%) vs 2023"
    assert wr.change_text(None, None, "min", 2023) == "No listening in 2023 to compare with"
    assert wr.fmt_hour(23) == "23:00–00:00" and wr.fmt_hour(None) == "–"


def test_summary_figure_and_exports(plays, monkeypatch):
    w = wr.wrapped(plays, "UTC", 2023)
    fig = wr.summary_figure(w)
    assert (fig.layout.width, fig.layout.height) == (wr.CARD_WIDTH, wr.CARD_HEIGHT)
    assert fig.layout.paper_bgcolor == wr.CARD_BG
    texts = " ".join(a.text for a in fig.layout.annotations)
    for s in ("My 2023 in music", f"{MIN_2023:,.0f}", "Top artists", "Top songs", "pop", "Jan 12", "3 days"):
        assert s in texts
    assert "▲ up" in texts  # vs 2022
    assert [t.type for t in fig.data] == ["bar", "scatter"]
    assert list(fig.data[0].x) == w.top_artists["minutes"].head(5).tolist()

    html = wr.to_html(fig)
    assert "<html>" in html[:100] and "My 2023 in music" in html

    # PNG export never needs Chrome in tests: failures are caught and reported.
    def boom(*a, **k):
        raise RuntimeError("Kaleido requires Google Chrome to be installed.")

    monkeypatch.setattr(type(fig), "to_image", boom)
    png, err = wr.try_png(fig)
    assert png is None and "Chrome" in err
    monkeypatch.setattr(type(fig), "to_image", lambda self, **k: b"\x89PNG fake")
    assert wr.try_png(fig) == (b"\x89PNG fake", None)


def test_card_escapes_names(con):
    con.execute(
        """
        INSERT INTO plays (play_key, ts, ms_played, content_type, track_name, artist_name)
        VALUES ('x1', '2024-05-01 10:00:00+00'::TIMESTAMPTZ, 200000, 'track', '<b>Loud</b> & Co', '$uicide')
        """
    )
    db.build_marts(con)
    texts = " ".join(a.text for a in wr.summary_figure(wr.wrapped(con, "UTC", 2024)).layout.annotations)
    assert "&lt;b&gt;Loud&lt;/b&gt; &amp; Co" in texts


# --- page ---------------------------------------------------------------------------------------------


def _page_db(db_file, fixtures_dir):
    con = db.connect(db_file)
    _load(con, fixtures_dir)
    con.close()


def test_page_renders(db_file, fixtures_dir, monkeypatch):
    _page_db(db_file, fixtures_dir)
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert [s.label for s in at.selectbox] == ["Year", "Time zone"]
    assert at.selectbox[0].value == 2023 and at.selectbox[1].value == NY  # most plays came from the US
    labels = {m.label: m.value for m in at.metric}
    for label in ("Hours", "Streams", "Biggest listening day", "Peak hour", "Longest streak", "Minutes"):
        assert label in labels
    assert labels["New artists"] == "2"
    assert {"Energy", "Valence", "Danceability"} <= set(labels)
    assert len(at.get("plotly_chart")) == 2  # top song's journey + the summary card
    assert "Data" in {e.label for e in at.expander}
    md = " ".join(m.value for m in at.markdown)
    assert "▲ up" in md and "**Alpha**" in md and "First LP" in md
    assert len(at.get("download_button")) == 1  # HTML only until a PNG is rendered

    # PNG export: success path (kaleido mocked - tests never need Chrome) ...
    monkeypatch.setattr(wr, "to_png", lambda fig, scale=1.0: b"\x89PNG fake")
    at.button[0].click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert len(at.get("download_button")) == 2 and not at.warning

    # ... and the graceful fallback when Chrome is missing.
    def no_chrome(fig, scale=1.0):
        raise RuntimeError("Kaleido requires Google Chrome to be installed.")

    monkeypatch.setattr(wr, "to_png", no_chrome)
    at.selectbox[0].select(2022).run()
    at.button[0].click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("Couldn't render a PNG" in w.value for w in at.warning)
    assert len(at.get("download_button")) == 1
    assert any("every artist counts as new" in c.value for c in at.caption)


def test_page_only_podcasts(db_file):
    con = db.connect(db_file)
    con.execute(
        """
        INSERT INTO plays (play_key, ts, ms_played, content_type, episode_name, show_name)
        VALUES ('p1', '2024-01-01 04:00:00+00'::TIMESTAMPTZ, 1800000, 'episode', 'Ep', 'Show')
        """
    )
    db.build_marts(con)
    con.close()
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("music only" in i.value for i in at.info)
