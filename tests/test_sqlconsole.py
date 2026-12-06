"""SQL Console (page 90): statement validator, capped execution, schema browser data, auto-chart
selection, downloads and the page itself on tiny fixtures (no real data)."""

from datetime import date
from io import BytesIO
from pathlib import Path

import duckdb
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from explore_spotify import db
from explore_spotify.analytics import sqlconsole as sc
from explore_spotify.ingest import charts
from explore_spotify.viz import theme

PAGE = Path(__file__).parents[1] / "src" / "explore_spotify" / "app" / "pages" / "90_SQL_Console.py"


# ----------------------------------------------------------------------------------------- validator
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "select 1;",
        "  -- a comment\n/* block */ SELECT 42 AS answer",
        "WITH x AS (SELECT 1 AS a) SELECT * FROM x",
        "FROM countries LIMIT 3",
        "VALUES (1, 'a'), (2, 'b')",
        "(SELECT 1) UNION ALL (SELECT 2)",
        "DESCRIBE countries",
        "SHOW TABLES",
        "SUMMARIZE countries",
        "PRAGMA table_info('countries')",
        "EXPLAIN SELECT * FROM countries",
        "EXPLAIN ANALYZE SELECT count(*) FROM countries",
        "SELECT 'DROP TABLE x; --' AS s",
    ],
)
def test_validator_accepts_read_statements(sql):
    v = sc.validate_sql(sql)
    assert v.ok, v.message
    assert not v.statement.endswith(";")


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO countries VALUES ('xx')",
        "update countries set name = 'x'",
        "DELETE FROM plays",
        "DROP TABLE plays",
        "CREATE TABLE t AS SELECT 1",
        "COPY countries TO 'out.csv'",
        "ATTACH 'other.duckdb'",
        "SET threads = 1",
        "PRAGMA threads = 1",
        "INSTALL httpfs",
        "LOAD httpfs",
        "CALL pragma_version()",
        "CHECKPOINT",
        "EXPORT DATABASE 'dump'",
        "WITH x AS (SELECT 1 AS a) INSERT INTO t SELECT * FROM x",
        "EXPLAIN ANALYZE DELETE FROM plays",
        "-- sneaky\nDROP TABLE plays",
    ],
)
def test_validator_rejects_writes_with_friendly_message(sql):
    v = sc.validate_sql(sql)
    assert not v.ok
    assert "read-only" in v.message


@pytest.mark.parametrize(
    ("sql", "fragment"),
    [
        ("", "Type a query"),
        ("   ;  ", "Type a query"),
        ("-- only a comment", "Type a query"),
        ("SELECT 1; SELECT 2", "one statement"),
        ("SELECT 1; DROP TABLE plays", "one statement"),
        ("SELEC 1", "read-only"),  # unknown first keyword
        ("SELECT FROM WHERE", "Syntax error"),
    ],
)
def test_validator_other_messages(sql, fragment):
    v = sc.validate_sql(sql)
    assert not v.ok
    assert fragment in v.message


def test_first_keyword():
    assert sc.first_keyword("/* x */ -- y\n  with a as (select 1) select 1") == "WITH"
    assert sc.first_keyword("(select 1)") == "("
    assert sc.first_keyword("") == ""


# ----------------------------------------------------------------------------------------- execution
def test_run_query_caps_rows(con):
    r = sc.run_query(con, "SELECT * FROM range(25) t(i)", max_rows=10)
    assert r.ok and r.truncated
    assert list(r.df["i"]) == list(range(10))
    exact = sc.run_query(con, "SELECT * FROM range(10)", max_rows=10)
    assert exact.ok and not exact.truncated and len(exact.df) == 10
    assert r.elapsed_s >= 0


def test_run_query_errors_never_raise(con):
    r = sc.run_query(con, "SELECT * FROM no_such_table")
    assert not r.ok and "no_such_table" in r.error
    rejected = sc.run_query(con, "DROP TABLE countries")
    assert not rejected.ok and "read-only" in rejected.error
    assert db.table_exists(con, "countries")  # never executed


def test_run_query_pragma_describe_explain(con):
    assert "column_name" in sc.run_query(con, "DESCRIBE countries").df.columns
    assert len(sc.run_query(con, "PRAGMA table_info('countries')").df) == 8
    assert not sc.run_query(con, "EXPLAIN SELECT 1").df.empty


def test_run_query_on_read_only_connection(db_file):
    ro = db.connect(db_file, read_only=True)
    r = sc.run_query(ro.cursor(), "SELECT count(*) AS n FROM countries")
    assert r.ok and r.df["n"].iloc[0] > 0
    with pytest.raises(duckdb.Error):  # belt and braces: the connection itself refuses writes
        ro.execute("CREATE TABLE t AS SELECT 1")
    ro.close()


def test_fmt_elapsed():
    assert sc.fmt_elapsed(0.0123) == "12 ms"
    assert sc.fmt_elapsed(2.5) == "2.50 s"


# ------------------------------------------------------------------------------------ schema browser
@pytest.fixture
def wcon(con, fixtures_dir, tmp_path):
    charts.load(con, fixtures_dir / "worldmap_charts.csv", extract_dir=tmp_path)
    db.build_marts(con)
    return con


def test_schema_objects(wcon):
    objs = sc.schema_objects(wcon).set_index("table_name")
    assert objs.loc["chart_entries", "visibility"] == "public"
    assert objs.loc["chart_entries", "kind"] == "table"
    assert objs.loc["chart_entries", "source"] == "charts"
    assert objs.loc["chart_entries", "rows"] == db.row_count(wcon, "chart_entries") > 0
    assert objs.loc["plays", "visibility"] == "private"
    assert objs.loc["plays", "rows"] == 0
    assert objs.loc["chart_entries_enriched", "kind"] == "view"
    assert set(objs["visibility"]) <= {"public", "private"}  # everything is registered
    cols = sc.schema_columns(wcon)
    ce = cols[cols["table_name"] == "chart_entries"]
    assert list(ce["column_name"])[:3] == ["chart_date", "country", "chart"]
    assert ce.set_index("column_name").loc["chart_date", "data_type"] == "DATE"


def test_snippets_and_private_detection():
    assert sc.select_snippet("plays") == "SELECT * FROM plays LIMIT 100"
    assert sc.select_snippet("Weird Name") == 'SELECT * FROM "Weird Name" LIMIT 100'
    assert sc.tables_in("select * from PLAYS join tracks using (track_id)", {"plays", "api_tracks"}) == {
        "plays"
    }
    assert sc.tables_in("select 'playsx'", {"plays"}) == set()


# ---------------------------------------------------------------------------------------- auto-chart
def _df(**cols):
    return pd.DataFrame(cols)


def test_column_kinds():
    df = _df(
        d=pd.to_datetime(["2020-01-01", "2020-01-02"]),
        dobj=[date(2020, 1, 1), date(2020, 1, 2)],
        n=[1, 2],
        f=[0.5, 1.5],
        s=["a", "b"],
        b=[True, False],
        lst=[["x"], ["y"]],
        td=pd.to_timedelta([1, 2], unit="s"),
    )
    assert sc.column_kinds(df) == {
        "d": "temporal",
        "dobj": "temporal",
        "n": "numeric",
        "f": "numeric",
        "s": "categorical",
        "b": "categorical",
        "lst": "other",
        "td": "other",
    }


def test_auto_chart_rules():
    days = pd.date_range("2020-01-01", periods=4)
    line = sc.auto_chart(_df(day=days, streams=[1, 2, 3, 4]))
    assert (line.kind, line.x, line.y, line.color) == ("line", "day", "streams", None)

    series = sc.auto_chart(_df(day=days, country=["us", "gb", "us", "gb"], streams=[1, 2, 3, 4]))
    assert (series.kind, series.x, series.y, series.color) == ("line", "day", "streams", "country")

    bar = sc.auto_chart(_df(genre=["pop", "rock"], energy=[0.7, 0.8]))
    assert (bar.kind, bar.x, bar.y) == ("bar", "genre", "energy")

    # category + two numbers: bars while they fit, scatter once there are too many categories
    small = _df(genre=["pop", "rock"], energy=[0.7, 0.8], valence=[0.5, 0.4])
    assert sc.auto_chart(small).kind == "bar"
    n = sc.BAR_MAX + 1
    big = _df(name=[f"t{i}" for i in range(n)], energy=[i / n for i in range(n)], valence=[0.5] * n)
    assert (sc.auto_chart(big).kind, sc.auto_chart(big).x, sc.auto_chart(big).y) == (
        "scatter",
        "energy",
        "valence",
    )

    scatter = sc.auto_chart(_df(energy=[0.1, 0.2], valence=[0.3, 0.4]))
    assert (scatter.kind, scatter.x, scatter.y) == ("scatter", "energy", "valence")

    assert sc.auto_chart(_df(a=["x"], b=["y"])).kind is None
    assert sc.auto_chart(_df(n=[1, 2])).kind is None
    assert sc.auto_chart(pd.DataFrame({"n": pd.Series([], dtype="int64")})).kind is None


def test_chart_options():
    df = _df(
        day=pd.date_range("2020-01-01", periods=2), country=["us", "gb"], streams=[1, 2], share=[0.1, 0.2]
    )
    assert sc.chart_options(df, "line") == {
        "x": ["day", "streams", "share"],
        "y": ["streams", "share"],
        "color": ["country"],
    }
    assert sc.chart_options(df, "bar")["x"] == ["country", "day"]
    assert sc.chart_options(df, "scatter")["x"] == ["streams", "share", "day"]


def test_build_line_folds_series_and_sums_duplicates():
    names = [f"c{i}" for i in range(10)]
    df = pd.DataFrame(
        [(d, c, (i + 1) * 10) for d in pd.date_range("2020-01-01", periods=3) for i, c in enumerate(names)],
        columns=["day", "country", "streams"],
    )
    fig, note = sc.build_chart(df, sc.ChartSpec("line", "day", "streams", "country"))
    traces = [t.name for t in fig.data]
    assert len(traces) == 9 and traces[-1] == sc.OTHER  # 8 named series (largest first) + Other
    assert traces[0] == "c9"
    assert fig.data[0].line.color == theme.CATEGORICAL[0]
    assert fig.data[-1].line.color == theme.OTHER_COLOR
    assert list(fig.data[-1].y) == [30, 30, 30]  # c0 (10) + c1 (20) summed per day
    assert "Other" in note and "summed" in note

    fig, _ = sc.build_chart(
        _df(day=pd.date_range("2020-01-01", periods=2), position=[3, 1]),
        sc.ChartSpec("line", "day", "position"),
    )
    assert fig.layout.yaxis.autorange == "reversed"  # chart positions: #1 at the top


def test_build_bar_keeps_result_order_and_caps():
    n = sc.BAR_MAX + 5
    df = _df(name=[f"t{i}" for i in range(n)], streams=list(range(n, 0, -1)))
    fig, note = sc.build_chart(df, sc.ChartSpec("bar", "name", "streams"))
    assert len(fig.data[0].y) == sc.BAR_MAX
    assert list(fig.layout.yaxis.categoryarray[:2]) == ["t0", "t1"]
    assert str(sc.BAR_MAX) in note
    assert fig.layout.title.text == "streams by name"


def test_build_scatter_caps_hues():
    df = _df(x=list(range(8)), y=list(range(8)), g=list("aaabbcde"), label=list("ABCDEFGH"))
    fig, note = sc.build_chart(df, sc.ChartSpec("scatter", "x", "y", "g"))
    assert [t.name for t in fig.data] == ["a", "b", "c", sc.OTHER]
    assert fig.data[-1].marker.color == theme.OTHER_COLOR
    assert "3" in note
    assert list(fig.data[0].text) == ["A", "B", "C"]  # first other text column labels the points


def test_build_chart_none():
    assert sc.build_chart(_df(a=[1]), sc.ChartSpec(None, reason="nope")) == (None, "nope")
    fig, msg = sc.build_chart(_df(a=[1], b=[2]), sc.ChartSpec("scatter", "a", "missing"))
    assert fig is None and msg


# ----------------------------------------------------------------------------------------- downloads
def test_downloads_round_trip():
    df = _df(day=pd.to_datetime(["2020-01-01", "2020-01-02"]), name=["a", "b"], n=[1, 2])
    assert sc.to_csv_bytes(df).decode().splitlines()[0] == "day,name,n"
    pq = sc.to_parquet_bytes(df)
    assert pq[:4] == b"PAR1"
    back = pd.read_parquet(BytesIO(pq))
    assert list(back["name"]) == ["a", "b"] and list(back["n"]) == [1, 2]


# ------------------------------------------------------------------------------------------ examples
def test_examples_are_valid_and_run_on_empty_db(con):
    assert len(sc.EXAMPLES) >= 10
    assert {e.source for e in sc.EXAMPLES} >= {"charts", "tracks", "history"}
    for ex in sc.EXAMPLES:
        r = sc.run_query(con, ex.sql)
        assert r.ok, (ex.title, r.error)
        assert ex.private == bool(sc.tables_in(ex.sql, db.private_tables(con))), ex.title


def test_example_global_number_ones(wcon):
    ex = next(e for e in sc.EXAMPLES if e.title.startswith("Global #1s"))
    r = sc.run_query(wcon, ex.sql)
    assert r.ok and not r.df.empty
    assert r.df["weeks_at_1"].iloc[0] >= r.df["weeks_at_1"].iloc[-1]
    assert sc.auto_chart(r.df).kind == "bar"


def test_example_most_skipped_artists(con):
    rows = []
    for i in range(30):
        rows.append((f"a{i}", "Skippy", i % 2 == 0, None))  # 15 / 30 skipped
        rows.append((f"b{i}", "Keeper", False, "fwdbtn" if i < 3 else "trackdone"))  # 3 / 30
    rows.append(("c0", "Rare", True, None))  # < 20 plays: excluded
    con.executemany(
        """INSERT INTO plays (play_key, ts, ms_played, content_type, artist_name, track_name, skipped,
                              reason_end)
           VALUES (?, TIMESTAMPTZ '2024-01-01 00:00:00+00', 1000, 'track', ?, 'Song', ?, ?)""",
        rows,
    )
    ex = next(e for e in sc.EXAMPLES if e.title == "My most-skipped artists")
    r = sc.run_query(con, ex.sql)
    assert r.ok, r.error
    assert list(r.df["artist_name"]) == ["Skippy", "Keeper"]
    assert list(r.df["skip_rate"]) == [0.5, 0.1]


# --------------------------------------------------------------------------------------------- page
@pytest.fixture
def page_db(db_file, fixtures_dir, tmp_path):
    con = db.connect(db_file)
    charts.load(con, fixtures_dir / "worldmap_charts.csv", extract_dir=tmp_path)
    db.build_marts(con)
    con.close()
    return db_file


def _run_button(at):
    return next(b for b in at.button if b.label.startswith("Run"))


def test_page_runs_example_query(page_db):
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]

    labels = [e.label for e in at.sidebar.expander]
    assert any("chart_entries" in lbl and "🔓 public" in lbl for lbl in labels)
    assert any(lbl.startswith("**plays**") and "🔒 private" in lbl for lbl in labels)

    # Load the "Global #1s" example and run it.
    at.selectbox(key="sqlc_example").set_value(0).run()
    at.button(key="sqlc_load_example").click().run()
    assert at.text_area(key="sqlc_sql").value == sc.EXAMPLES[0].sql
    _run_button(at).click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert not at.error
    result = at.session_state["sqlc_result"]
    assert result.ok and not result.df.empty
    assert len(at.dataframe) >= 1
    assert at.selectbox(key="sqlc_kind_1").value == "bar"
    assert len(at.get("plotly_chart")) == 1
    assert len(at.get("download_button")) == 2
    assert len(at.session_state["sqlc_history"]) == 1

    # Switch the chart type with the picker.
    at.selectbox(key="sqlc_kind_1").set_value("scatter").run()
    assert not at.exception, [e.value for e in at.exception]


def test_page_rejects_writes_and_truncates(page_db):
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    at.text_area(key="sqlc_sql").set_value("DROP TABLE chart_entries")
    _run_button(at).click().run()
    assert not at.exception
    assert any("read-only" in e.value for e in at.error)

    at.text_area(key="sqlc_sql").set_value("SELECT i, i * 2 AS j FROM range(150) t(i)")
    at.number_input(key="sqlc_cap").set_value(100)
    _run_button(at).click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("first 100 rows" in w.value for w in at.warning)
    assert len(at.session_state["sqlc_result"].df) == 100
    assert len(at.session_state["sqlc_history"]) == 2


def test_page_insert_snippet_from_schema(page_db):
    at = AppTest.from_file(str(PAGE), default_timeout=60).run()
    at.button(key="sqlc_ins_countries").click().run()
    assert at.text_area(key="sqlc_sql").value == "SELECT * FROM countries LIMIT 100"
