"""SQL Console (page 90): read-only statement validation, capped execution, schema browser data,
auto-chart selection and result downloads.

Everything here is a plain function so it can be unit-tested without Streamlit.

Safety model
------------
The page runs queries on the app's **read-only** DuckDB connection, so nothing can be written even if
a statement slipped through. On top of that :func:`validate_sql` only lets read statements through
(``SELECT`` / ``WITH`` / ``FROM`` / ``VALUES`` / ``TABLE`` / ``DESCRIBE`` / ``SHOW`` / ``SUMMARIZE`` /
``PRAGMA`` / ``EXPLAIN``), one statement at a time, using DuckDB's own parser to classify it (so e.g.
``WITH x AS (...) INSERT ...`` or ``PRAGMA threads = 1`` are rejected) and gives a friendly message
otherwise.
"""

from __future__ import annotations

import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import duckdb
import pandas as pd
import plotly.graph_objects as go

from explore_spotify.commands.export import export_table
from explore_spotify.viz import theme

DEFAULT_MAX_ROWS = 10_000
BAR_MAX = 50  # more categories than this read badly as bars
LINE_MAX_SERIES = 8  # theme.CATEGORICAL size; extra series fold into "Other"
SCATTER_MAX_HUES = 3  # CONTRIBUTING: scatter with a categorical hue -> at most 3 hues
OTHER = "Other"

ALLOWED_KEYWORDS = (
    "SELECT",
    "WITH",
    "FROM",  # DuckDB FROM-first SELECT
    "VALUES",
    "TABLE",
    "DESCRIBE",
    "SHOW",
    "SUMMARIZE",
    "PRAGMA",
    "EXPLAIN",
)
_ALLOWED_TYPES = {"SELECT", "PRAGMA", "EXPLAIN"}
_LEADING_COMMENTS = re.compile(r"\A(?:\s+|--[^\n]*(?:\n|\Z)|/\*.*?\*/)*", re.S)
_FIRST_WORD = re.compile(r"[A-Za-z_]+")
_EXPLAIN_PREFIX = re.compile(r"\A\s*EXPLAIN(?:\s+ANALY[SZ]E)?\b", re.I)
_RANK_NAME = re.compile(r"(?:^|_)(?:position|pos|rank|peak)(?:_|$)", re.I)


# ----------------------------------------------------------------------------------------- validation
@dataclass(frozen=True)
class Validation:
    ok: bool
    message: str = ""
    statement: str = ""  # the single statement to run (trailing semicolon removed)


def _strip_leading_comments(sql: str) -> str:
    return sql[_LEADING_COMMENTS.match(sql).end() :]


def first_keyword(sql: str) -> str:
    """Upper-cased first word of the statement, ignoring leading comments ('(' for ``(SELECT ...)``)."""
    body = _strip_leading_comments(sql)
    if body.startswith("("):
        return "("
    m = _FIRST_WORD.match(body)
    return m.group(0).upper() if m else ""


def _readonly_message(keyword: str) -> str:
    allowed = ", ".join(ALLOWED_KEYWORDS)
    what = f"`{keyword}` statements are" if keyword else "This statement is"
    return (
        f"{what} not allowed here - the SQL console is read-only. Start your query with one of: "
        f"{allowed}. To change data use the CLI (`explore-spotify ingest ...` / `build`)."
    )


def validate_sql(sql: str) -> Validation:
    """Accept exactly one read-only statement; return a friendly message otherwise."""
    if not sql or not _strip_leading_comments(sql).strip().strip(";").strip():
        return Validation(False, "Type a query first.")
    kw = first_keyword(sql)
    if kw != "(" and kw not in ALLOWED_KEYWORDS:
        return Validation(False, _readonly_message(kw))
    try:
        with duckdb.connect(":memory:") as parser:
            statements = parser.extract_statements(sql)
    except duckdb.Error as exc:
        return Validation(False, f"Syntax error: {exc}")
    if len(statements) != 1:
        return Validation(False, "Run one statement at a time (remove the extra `;`-separated statements).")
    stmt = statements[0]
    stype = stmt.type.name if hasattr(stmt.type, "name") else str(stmt.type).rsplit(".", 1)[-1]
    if stype not in _ALLOWED_TYPES:
        return Validation(False, _readonly_message(kw if kw != "(" else ""))
    text = stmt.query.strip().rstrip(";").strip()
    if stype == "EXPLAIN":
        # EXPLAIN ANALYZE executes its statement: the inner statement must be read-only too.
        inner = _EXPLAIN_PREFIX.sub("", _strip_leading_comments(text), count=1)
        check = validate_sql(inner)
        if not check.ok:
            return Validation(False, check.message)
    return Validation(True, statement=text)


# ------------------------------------------------------------------------------------------ execution
@dataclass
class QueryResult:
    sql: str
    df: pd.DataFrame = field(default_factory=pd.DataFrame)
    error: str | None = None
    elapsed_s: float = 0.0
    truncated: bool = False
    max_rows: int = DEFAULT_MAX_ROWS

    @property
    def ok(self) -> bool:
        return self.error is None


def run_query(con: duckdb.DuckDBPyConnection, sql: str, max_rows: int = DEFAULT_MAX_ROWS) -> QueryResult:
    """Validate and run ``sql``, returning at most ``max_rows`` rows (``truncated`` says if there were more).

    ``con`` should be a read-only connection (cursor). Errors never raise; they come back in ``error``.
    """
    max_rows = max(1, int(max_rows))
    check = validate_sql(sql)
    if not check.ok:
        return QueryResult(sql=sql, error=check.message, max_rows=max_rows)
    t0 = time.perf_counter()
    try:
        rel = con.sql(check.statement)
        df = pd.DataFrame() if rel is None else rel.limit(max_rows + 1).df()
    except duckdb.Error as exc:
        return QueryResult(sql=sql, error=str(exc), elapsed_s=time.perf_counter() - t0, max_rows=max_rows)
    elapsed = time.perf_counter() - t0
    truncated = len(df) > max_rows
    if truncated:
        df = df.iloc[:max_rows]
    return QueryResult(sql=sql, df=df, elapsed_s=elapsed, truncated=truncated, max_rows=max_rows)


def fmt_elapsed(seconds: float) -> str:
    return f"{seconds * 1000:,.0f} ms" if seconds < 1 else f"{seconds:,.2f} s"


# ------------------------------------------------------------------------------------- schema browser
def schema_objects(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Every table and view in ``main`` with its privacy level, source, description and row count.

    Objects missing from ``table_registry`` show ``visibility = 'unregistered'``.
    """
    df = con.execute(
        """
        SELECT t.table_name,
               CASE WHEN t.table_type = 'VIEW' THEN 'view' ELSE 'table' END AS kind,
               coalesce(r.visibility, 'unregistered')                    AS visibility,
               coalesce(r.source, '')                                    AS source,
               coalesce(r.description, '')                               AS description
        FROM information_schema.tables t
        LEFT JOIN table_registry r ON r.table_name = t.table_name
        WHERE t.table_schema = 'main'
        ORDER BY t.table_name
        """
    ).df()
    rows = []
    for name in df["table_name"]:
        try:
            rows.append(int(con.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0]))
        except duckdb.Error:  # e.g. a view over a missing extension
            rows.append(None)
    return df.assign(rows=pd.array(rows, dtype="Int64"))


def schema_columns(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """(table_name, column_name, data_type) for every column of every table/view in ``main``."""
    return con.execute(
        """
        SELECT table_name, column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = 'main'
        ORDER BY table_name, ordinal_position
        """
    ).df()


def quote_ident(name: str) -> str:
    """Quote an identifier only when needed (so inserted snippets stay readable)."""
    if re.fullmatch(r"[a-z_][a-z0-9_]*", name):
        return name
    return '"' + name.replace('"', '""') + '"'


def tables_in(sql: str, names: set[str] | list[str]) -> set[str]:
    """Which of ``names`` appear as whole words in ``sql`` (used to flag results with private data)."""
    words = {w.lower() for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", sql or "")}
    return {n for n in names if n.lower() in words}


def select_snippet(table: str, limit: int = 100) -> str:
    return f"SELECT * FROM {quote_ident(table)} LIMIT {limit}"


# ------------------------------------------------------------------------------------------ auto-chart
TEMPORAL, NUMERIC, CATEGORICAL, OTHER_KIND = "temporal", "numeric", "categorical", "other"


def column_kind(s: pd.Series) -> str:
    """temporal | numeric | categorical | other (lists, structs, blobs, intervals, all-null...)."""
    if pd.api.types.is_bool_dtype(s):
        return CATEGORICAL
    if pd.api.types.is_datetime64_any_dtype(s):
        return TEMPORAL
    if pd.api.types.is_timedelta64_dtype(s):
        return OTHER_KIND
    if pd.api.types.is_numeric_dtype(s):
        return NUMERIC
    if isinstance(s.dtype, pd.CategoricalDtype) or pd.api.types.is_string_dtype(s.dtype):
        sample = s.dropna()
        if sample.empty:
            return CATEGORICAL if pd.api.types.is_string_dtype(s.dtype) else OTHER_KIND
        v = sample.iloc[0]
        if isinstance(v, str | bool):
            return CATEGORICAL
        if hasattr(v, "year") and hasattr(v, "month"):  # datetime.date / datetime.datetime objects
            return TEMPORAL
    return OTHER_KIND


def column_kinds(df: pd.DataFrame) -> dict[str, str]:
    return {str(c): column_kind(df[c]) for c in df.columns}


@dataclass(frozen=True)
class ChartSpec:
    kind: str | None  # 'line' | 'bar' | 'scatter' | None
    x: str | None = None
    y: str | None = None
    color: str | None = None
    reason: str = ""


CHART_KINDS = ("line", "bar", "scatter")


def auto_chart(df: pd.DataFrame) -> ChartSpec:
    """Pick a sensible default chart from the column types.

    * a temporal + a numeric column        -> line (x = time; a low-cardinality text column -> series)
    * a categorical + a numeric column     -> bar (unless there are > BAR_MAX rows and 2+ numerics)
    * two numeric columns                  -> scatter
    """
    if df.empty:
        return ChartSpec(None, reason="No rows to chart.")
    kinds = column_kinds(df)
    temporal = [c for c, k in kinds.items() if k == TEMPORAL]
    numeric = [c for c, k in kinds.items() if k == NUMERIC]
    categorical = [c for c, k in kinds.items() if k == CATEGORICAL]
    if temporal and numeric:
        series = next((c for c in categorical if 1 < df[c].nunique() <= LINE_MAX_SERIES), None)
        return ChartSpec("line", temporal[0], numeric[0], series, "time + number -> line")
    if len(numeric) >= 2 and (not categorical or len(df) > BAR_MAX):
        return ChartSpec("scatter", numeric[0], numeric[1], None, "two numbers -> scatter")
    if categorical and numeric:
        return ChartSpec("bar", categorical[0], numeric[0], None, "category + number -> bar")
    return ChartSpec(
        None,
        reason="No automatic chart: needs a time + a number, a category + a number, or two numbers.",
    )


def chart_options(df: pd.DataFrame, kind: str) -> dict[str, list[str]]:
    """Columns that make sense for each role of a chart kind (for the pickers)."""
    kinds = column_kinds(df)
    by = {k: [c for c, kk in kinds.items() if kk == k] for k in (TEMPORAL, NUMERIC, CATEGORICAL)}
    if kind == "line":
        return {"x": by[TEMPORAL] + by[NUMERIC], "y": by[NUMERIC], "color": by[CATEGORICAL]}
    if kind == "bar":
        return {"x": by[CATEGORICAL] + by[TEMPORAL], "y": by[NUMERIC], "color": by[CATEGORICAL]}
    if kind == "scatter":
        return {"x": by[NUMERIC] + by[TEMPORAL], "y": by[NUMERIC], "color": by[CATEGORICAL]}
    return {"x": [], "y": [], "color": []}


def is_rank_column(name: str | None) -> bool:
    return bool(name) and bool(_RANK_NAME.search(name))


def _fold(keys: pd.Series, weights: pd.Series, keep: int) -> tuple[pd.Series, list[str]]:
    """Keep the ``keep`` keys with the largest total |weight|; the rest become 'Other'."""
    labels = keys.astype("string").fillna("(null)")
    order = weights.abs().groupby(labels).sum().sort_values(ascending=False, kind="stable").index.tolist()
    top = order[:keep] if len(order) > keep else order
    folded = labels.where(labels.isin(top), OTHER)
    return folded, [*top, *([OTHER] if len(order) > keep else [])]


def _colors(keys: list[str]) -> dict[str, str]:
    named = [k for k in keys if k != OTHER]
    cmap = theme.color_map(named)
    cmap[OTHER] = theme.OTHER_COLOR
    return cmap


def build_chart(df: pd.DataFrame, spec: ChartSpec) -> tuple[go.Figure | None, str]:
    """Plotly figure for ``spec`` plus a note about any aggregation / folding that was applied."""
    if spec.kind not in CHART_KINDS or not spec.x or not spec.y or df.empty:
        return None, spec.reason
    if spec.x not in df.columns or spec.y not in df.columns:
        return None, "Pick columns for the chart."
    notes: list[str] = []
    color = spec.color if spec.color and spec.color not in (spec.x, spec.y) else None
    cols = [spec.x, spec.y, *([color] if color else [])]
    d = df[cols].copy()
    d[spec.y] = pd.to_numeric(d[spec.y], errors="coerce")
    d = d.dropna(subset=[spec.x, spec.y])
    if d.empty:
        return None, "The chosen columns have no non-null values."
    fig = go.Figure()

    if spec.kind == "line":
        keys = [None]
        if color:
            d[color], keys = _fold(d[color], d[spec.y], LINE_MAX_SERIES)
            if OTHER in keys:
                notes.append(f"Series beyond the top {LINE_MAX_SERIES} are folded into 'Other'.")
        group = [spec.x, *([color] if color else [])]
        if d.duplicated(group).any():
            d = d.groupby(group, as_index=False, sort=False, observed=True)[spec.y].sum()
            notes.append(f"Repeated {spec.x} values are summed.")
        d = d.sort_values(spec.x, kind="stable")
        cmap = _colors([k for k in keys if k is not None]) if color else {}
        for k in keys:
            part = d if k is None else d[d[color] == k]
            fig.add_trace(
                go.Scatter(
                    x=part[spec.x],
                    y=part[spec.y],
                    mode="lines" if len(part) > 1 else "markers",
                    name=str(k) if k is not None else spec.y,
                    line=dict(width=2, color=cmap.get(k, theme.CATEGORICAL[0])),
                    marker=dict(color=cmap.get(k, theme.CATEGORICAL[0])),
                    hovertemplate=f"{spec.x}: %{{x}}<br>{spec.y}: %{{y:,.4~g}}"
                    + (f"<br>{color}: {k}" if k is not None else "")
                    + "<extra></extra>",
                )
            )
        title = f"{spec.y} over {spec.x}" + (f" by {color}" if color else "")
        if is_rank_column(spec.y):
            theme.invert_rank_axis(fig)

    elif spec.kind == "bar":
        d[spec.x] = d[spec.x].astype("string")
        group = [spec.x, *([color] if color else [])]
        if d.duplicated(group).any():
            d = d.groupby(group, as_index=False, sort=False, observed=True)[spec.y].sum()
            notes.append(f"Repeated {spec.x} values are summed.")
        cats = list(dict.fromkeys(d[spec.x]))
        if len(cats) > BAR_MAX:
            cats = cats[:BAR_MAX]
            d = d[d[spec.x].isin(cats)]
            notes.append(f"Showing the first {BAR_MAX} {spec.x} values in result order.")
        keys = [None]
        if color:
            d[color], keys = _fold(d[color], d[spec.y], LINE_MAX_SERIES)
        cmap = _colors([k for k in keys if k is not None]) if color else {}
        for k in keys:
            part = d if k is None else d[d[color] == k]
            fig.add_trace(
                go.Bar(
                    y=part[spec.x],
                    x=part[spec.y],
                    orientation="h",
                    name=str(k) if k is not None else spec.y,
                    marker_color=cmap.get(k, theme.CATEGORICAL[0]),
                    hovertemplate=f"{spec.x}: %{{y}}<br>{spec.y}: %{{x:,.4~g}}"
                    + (f"<br>{color}: {k}" if k is not None else "")
                    + "<extra></extra>",
                )
            )
        fig.update_layout(barmode="group" if color else "relative", showlegend=bool(color))
        # Result order top -> bottom (so ORDER BY ... DESC puts the biggest first).
        fig.update_yaxes(categoryorder="array", categoryarray=cats, autorange="reversed", title=spec.x)
        fig.update_xaxes(title=spec.y)
        title = f"{spec.y} by {spec.x}"
        height = max(360, min(1200, 26 * len(cats) + 140))
        fig.update_layout(title=title, height=height)
        return fig, " ".join(notes)

    else:  # scatter
        keys = [None]
        if color:
            d[color], keys = _fold(d[color], pd.Series(1, index=d.index), SCATTER_MAX_HUES)
            if OTHER in keys:
                notes.append(f"Only the {SCATTER_MAX_HUES} most frequent {color} values get a colour.")
        label = next(
            (c for c, k in column_kinds(df).items() if k == CATEGORICAL and c not in (spec.x, color)), None
        )
        cmap = _colors([k for k in keys if k is not None]) if color else {}
        for k in keys:
            part = d if k is None else d[d[color] == k]
            text = df.loc[part.index, label].astype("string") if label else None
            fig.add_trace(
                go.Scatter(
                    x=part[spec.x],
                    y=part[spec.y],
                    mode="markers",
                    name=str(k) if k is not None else spec.y,
                    text=text,
                    marker=dict(
                        size=7 if len(d) < 2000 else 4,
                        opacity=0.75,
                        color=cmap.get(k, theme.CATEGORICAL[0]),
                        line=dict(width=0),
                    ),
                    hovertemplate=("%{text}<br>" if label else "")
                    + f"{spec.x}: %{{x:,.4~g}}<br>{spec.y}: %{{y:,.4~g}}"
                    + (f"<br>{color}: {k}" if k is not None else "")
                    + "<extra></extra>",
                )
            )
        title = f"{spec.y} vs {spec.x}" + (f" by {color}" if color else "")
        if is_rank_column(spec.y):
            theme.invert_rank_axis(fig)

    fig.update_layout(title=title, showlegend=bool(color), height=440)
    fig.update_xaxes(title=spec.x)
    fig.update_yaxes(title=spec.y)
    return fig, " ".join(notes)


# ------------------------------------------------------------------------------------------ downloads
def to_csv_bytes(df: pd.DataFrame) -> bytes:
    return df.to_csv(index=False).encode("utf-8")


def to_parquet_bytes(df: pd.DataFrame) -> bytes:
    """Parquet bytes of ``df``, written by DuckDB's COPY via the shared ``export_table`` helper."""
    with tempfile.TemporaryDirectory() as tmp, duckdb.connect(":memory:") as mem:
        mem.register("result_df", df)
        mem.execute("CREATE TABLE result AS SELECT * FROM result_df")
        out = export_table(mem, "result", Path(tmp) / "result.parquet", "parquet")
        return out.read_bytes()


# ----------------------------------------------------------------------------------- example queries
@dataclass(frozen=True)
class Example:
    title: str
    sql: str
    source: str  # charts | tracks | history | api | registry
    private: bool = False


EXAMPLES: list[Example] = [
    Example(
        "Global #1s by weeks at the top",
        """-- Tracks with the most ISO weeks as the worldwide #1 (by weekly Top 200 streams)
SELECT top_track_name || ' - ' || top_track_artist AS track,
       count(*)                                  AS weeks_at_1,
       sum(top_track_streams)                    AS streams_in_those_weeks
FROM worldmap_weekly
WHERE country = 'global' AND top_track_id IS NOT NULL
GROUP BY ALL
ORDER BY weeks_at_1 DESC, streams_in_those_weeks DESC
LIMIT 20""",
        "charts",
    ),
    Example(
        "Saddest countries by valence",
        """-- Stream-weighted mean valence (0 = sad, 1 = happy) of each country's Top 200, 2017-2021.
-- Only chart tracks resolved to audio features count; `coverage` is the share of streams covered.
SELECT c.name                                                 AS country,
       sum(e.streams * f.valence) / sum(e.streams) FILTER (WHERE f.valence IS NOT NULL)
                                                              AS valence,
       sum(e.streams) FILTER (WHERE f.valence IS NOT NULL) / sum(e.streams) AS coverage
FROM chart_entries e
JOIN countries c ON c.iso2 = e.country
LEFT JOIN track_features_resolved f ON f.track_id = e.track_id
WHERE e.chart = 'top200' AND e.country <> 'global'
GROUP BY c.name
ORDER BY valence
LIMIT 20""",
        "charts",
    ),
    Example(
        "Global Top 200 streams per day",
        """-- Total streams of the worldwide daily Top 200 (watch the Christmas spikes)
SELECT chart_date, sum(streams) AS streams
FROM chart_entries
WHERE chart = 'top200' AND country = 'global'
GROUP BY chart_date
ORDER BY chart_date""",
        "charts",
    ),
    Example(
        "Weekly streams: US vs UK vs Brazil vs Mexico",
        """-- Average daily Top 200 streams per ISO week for four big markets
SELECT week, country_name, streams_per_day
FROM worldmap_weekly
WHERE country IN ('us', 'gb', 'br', 'mx')
ORDER BY week, country_name""",
        "charts",
    ),
    Example(
        "Longest #1 runs",
        """-- Most consecutive weeks at #1 in one country
SELECT track_name || ' (' || country_name || ')'            AS run,
       artist_name,
       weeks,
       strftime(start_week, '%Y-%m-%d') || ' to ' || strftime(end_week, '%Y-%m-%d') AS period
FROM worldmap_no1_runs
ORDER BY weeks DESC, streams DESC
LIMIT 25""",
        "charts",
    ),
    Example(
        "Biggest one-hit wonders",
        """-- Artists with exactly one charting title anywhere, ranked by its Top 200 streams
SELECT artist_name, top_track_name, streams, countries, longest_run_days
FROM longevity_artists
WHERE scope = 'all' AND titles = 1
ORDER BY streams DESC
LIMIT 25""",
        "charts",
    ),
    Example(
        "Most similar country pairs",
        """-- Cosine similarity of Top 200 stream vectors over all years
SELECT a.name || ' & ' || b.name AS pair, p.cosine, p.jaccard, p.n_shared
FROM similarity_pairs p
JOIN countries a ON a.iso2 = p.country_a
JOIN countries b ON b.iso2 = p.country_b
WHERE p.grain = 'all' AND p.country_a < p.country_b
ORDER BY p.cosine DESC
LIMIT 25""",
        "charts",
    ),
    Example(
        "Most danceable genres",
        """-- Genre fingerprints from the audio-features dataset
SELECT genre, danceability, energy, valence, n_tracks
FROM featurelab_genre_fingerprint
ORDER BY danceability DESC
LIMIT 25""",
        "tracks",
    ),
    Example(
        "Energy vs valence of popular tracks",
        """-- Every track with popularity >= 75: is happy music energetic?
SELECT energy, valence, name, artist, popularity
FROM featurelab_tracks
WHERE popularity >= 75""",
        "tracks",
    ),
    Example(
        "Summarize the audio features",
        "SUMMARIZE track_features",
        "tracks",
    ),
    Example(
        "My most-skipped artists",
        """-- Artists you skip most often (skipped flag or ended with the forward button), min. 20 plays
SELECT artist_name,
       round(count_if(coalesce(skipped, false) OR reason_end = 'fwdbtn') / count(*), 3) AS skip_rate,
       count_if(coalesce(skipped, false) OR reason_end = 'fwdbtn')         AS skips,
       count(*)                                                            AS n_plays
FROM plays
WHERE content_type = 'track' AND artist_name IS NOT NULL
GROUP BY artist_name
HAVING count(*) >= 20
ORDER BY skip_rate DESC, n_plays DESC
LIMIT 25""",
        "history",
        private=True,
    ),
    Example(
        "My listening hours per month",
        """-- Hours of everything you played, per calendar month (UTC)
SELECT CAST(date_trunc('month', timezone('UTC', started_at)) AS DATE) AS month,
       sum(ms_played) / 3.6e6                                          AS hours
FROM mylistening_plays
GROUP BY ALL
ORDER BY month""",
        "history",
        private=True,
    ),
    Example(
        "Tables by privacy level",
        """-- Every registered table / view and whether it holds personal data
SELECT source || ' (' || visibility || ')'                     AS source_visibility,
       count(*)                                                 AS objects,
       string_agg(table_name, ', ' ORDER BY table_name)         AS names
FROM table_registry
GROUP BY ALL
ORDER BY objects DESC""",
        "registry",
    ),
]
