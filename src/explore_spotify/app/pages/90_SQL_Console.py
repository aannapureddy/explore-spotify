"""SQL Console: ad-hoc, read-only SQL against the local DuckDB with a schema browser, saved examples,
a query history, an auto-chart and CSV / Parquet downloads."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

from explore_spotify.analytics import sqlconsole as sc
from explore_spotify.app.common import get_con, page_setup, plot
from explore_spotify.config import get_settings

page_setup(
    "SQL Console",
    "Read-only SQL against your local DuckDB. Browse the schema on the left, start from an example, "
    "press Ctrl/Cmd + Enter to run.",
    icon="🧮",
)

DB = str(get_settings().database)
HISTORY_MAX = 25
BADGE = {"public": "🔓 public", "private": "🔒 private", "unregistered": "⚠️ unregistered"}

ss = st.session_state
ss.setdefault("sqlc_sql", sc.EXAMPLES[0].sql)
ss.setdefault("sqlc_history", [])
ss.setdefault("sqlc_run_id", 0)


@st.cache_data(show_spinner="Reading the schema…", ttl=600)
def load_schema(db_path: str, mtime: float):
    cur = get_con().cursor()
    return sc.schema_objects(cur), sc.schema_columns(cur)


def _set_sql(sql: str) -> None:
    ss.sqlc_sql = sql


def _load_example() -> None:
    _set_sql(sc.EXAMPLES[ss.sqlc_example].sql)


# --------------------------------------------------------------------------------- schema browser
mtime = Path(DB).stat().st_mtime if Path(DB).exists() else 0.0
objects, columns = load_schema(DB, mtime)
cols_by_table = {t: g for t, g in columns.groupby("table_name", sort=False)}
private_names = set(objects.loc[objects["visibility"] == "private", "table_name"])

with st.sidebar:
    st.header("Schema")
    needle = st.text_input("Filter", key="sqlc_filter", placeholder="table or column name").strip().lower()
    show = st.radio("Show", ["All", "Public", "Private"], horizontal=True, key="sqlc_vis")
    shown = objects
    if show != "All":
        shown = shown[shown["visibility"] == show.lower()]
    if needle:
        col_hits = set(
            columns.loc[columns["column_name"].str.lower().str.contains(needle, regex=False), "table_name"]
        )
        shown = shown[
            shown["table_name"].str.lower().str.contains(needle, regex=False)
            | shown["table_name"].isin(col_hits)
        ]
    st.caption(
        f"{len(shown)} of {len(objects)} tables & views. 🔓 public = derived from public datasets; "
        "🔒 private = your personal history / API data."
    )
    for row in shown.itertuples(index=False):
        rows = "?" if pd.isna(row.rows) else f"{int(row.rows):,}"
        with st.expander(f"**{row.table_name}** · {BADGE.get(row.visibility, row.visibility)} · {rows} rows"):
            st.caption(
                f"{row.kind} · source: {row.source or '–'}"
                + (f" — {row.description}" if row.description else "")
            )
            cols = cols_by_table.get(row.table_name)
            if cols is not None:
                st.markdown(
                    "\n".join(
                        f"- `{c}` {t}" for c, t in zip(cols["column_name"], cols["data_type"], strict=True)
                    )
                )
            st.button(
                "Insert SELECT * … LIMIT 100",
                key=f"sqlc_ins_{row.table_name}",
                on_click=_set_sql,
                args=(sc.select_snippet(row.table_name),),
            )

# ------------------------------------------------------------------------------ examples + history
c1, c2 = st.columns([5, 1], vertical_alignment="bottom")
c1.selectbox(
    "Example queries",
    range(len(sc.EXAMPLES)),
    format_func=lambda i: (
        f"{sc.EXAMPLES[i].title} · {sc.EXAMPLES[i].source}"
        + (" · 🔒 private" if sc.EXAMPLES[i].private else "")
    ),
    key="sqlc_example",
)
c2.button("Load example", key="sqlc_load_example", on_click=_load_example, width="stretch")

if ss.sqlc_history:
    with st.expander(f"History ({len(ss.sqlc_history)})"):
        for i, h in enumerate(ss.sqlc_history):
            hc1, hc2 = st.columns([6, 1], vertical_alignment="center")
            status = f"{h['rows']:,} rows" if h["ok"] else "failed"
            first = h["sql"].strip().splitlines()
            preview = next((ln for ln in first if not ln.strip().startswith("--")), first[0] if first else "")
            hc1.markdown(f"`{h['at']}` · {status} · {sc.fmt_elapsed(h['elapsed'])}  \n`{preview[:120]}`")
            hc2.button("Load", key=f"sqlc_hist_{i}", on_click=_set_sql, args=(h["sql"],))

# ----------------------------------------------------------------------------------------- editor
with st.form("sqlc_form", border=False):
    st.text_area(
        "SQL",
        key="sqlc_sql",
        height=240,
        help="Ctrl/Cmd + Enter runs the query. One read-only statement at a time.",
    )
    f1, f2, _ = st.columns([1, 1, 4], vertical_alignment="bottom")
    submitted = f1.form_submit_button("Run ▶", type="primary", width="stretch")
    max_rows = f2.number_input(
        "Row cap", min_value=100, max_value=1_000_000, value=sc.DEFAULT_MAX_ROWS, step=1_000, key="sqlc_cap"
    )
st.caption(
    "Read-only: " + ", ".join(sc.ALLOWED_KEYWORDS) + " statements only, on a read-only connection. "
    "Use `explore-spotify export table NAME --format csv|parquet` to export a whole table."
)

if submitted:
    with st.spinner("Running…"):
        result = sc.run_query(get_con().cursor(), ss.sqlc_sql, int(max_rows))
    ss.sqlc_result = result
    ss.sqlc_run_id += 1
    entry = {
        "sql": result.sql,
        "ok": result.ok,
        "rows": len(result.df),
        "elapsed": result.elapsed_s,
        "at": datetime.now().strftime("%H:%M:%S"),
    }
    hist = [h for h in ss.sqlc_history if h["sql"] != result.sql]
    ss.sqlc_history = [entry, *hist][:HISTORY_MAX]

# ----------------------------------------------------------------------------------------- result
result: sc.QueryResult | None = ss.get("sqlc_result")
if result is None:
    st.info("Write a query (or load an example) and press **Run** / Ctrl+Enter.", icon="ℹ️")
    st.stop()

if not result.ok:
    timing = f" after {sc.fmt_elapsed(result.elapsed_s)}" if result.elapsed_s else ""
    st.error(f"**Query failed{timing}.**\n\n{result.error}", icon="🚫")
    st.stop()

df = result.df
touched = sc.tables_in(result.sql, private_names)
st.caption(
    f"{len(df):,} rows × {len(df.columns)} columns · {sc.fmt_elapsed(result.elapsed_s)}"
    + (f" · 🔒 includes private data ({', '.join(sorted(touched))}) - don't share it" if touched else "")
)
if result.truncated:
    st.warning(
        f"Showing the first {result.max_rows:,} rows - the query returned more. Add a `LIMIT` or aggregate, "
        "or raise the row cap.",
        icon="✂️",
    )
if df.columns.empty:
    st.success("The statement ran and returned no columns.")
    st.stop()

st.dataframe(df, hide_index=True, height=min(420, 38 + 35 * max(len(df), 1)))

d1, d2, _ = st.columns([1, 1, 4])
d1.download_button(
    "⬇️ CSV",
    sc.to_csv_bytes(df),
    file_name="query_result.csv",
    mime="text/csv",
    key="sqlc_dl_csv",
    width="stretch",
)
try:
    parquet = sc.to_parquet_bytes(df)
except Exception as exc:  # noqa: BLE001 - e.g. a column type Parquet can't hold
    d2.caption(f"Parquet unavailable: {exc}")
else:
    d2.download_button(
        "⬇️ Parquet",
        parquet,
        file_name="query_result.parquet",
        mime="application/vnd.apache.parquet",
        key="sqlc_dl_parquet",
        width="stretch",
    )

# ------------------------------------------------------------------------------------------ chart
st.subheader("Chart")
auto = sc.auto_chart(df)
rid = ss.sqlc_run_id
kinds = [*sc.CHART_KINDS, "none"]
p1, p2, p3, p4 = st.columns(4)
kind = p1.selectbox(
    "Chart", kinds, index=kinds.index(auto.kind or "none"), key=f"sqlc_kind_{rid}", help=auto.reason or None
)
if kind == "none":
    st.caption(auto.reason if auto.kind is None else "Chart hidden.")
    st.stop()

opts = sc.chart_options(df, kind)
if not opts["x"] or not opts["y"]:
    st.caption(f"No suitable columns for a {kind} chart.")
    st.stop()


def _index(options: list, preferred) -> int:
    return options.index(preferred) if preferred in options else 0


same = kind == auto.kind
x = p2.selectbox(
    "X", opts["x"], index=_index(opts["x"], auto.x if same else None), key=f"sqlc_x_{rid}_{kind}"
)
y_opts = [c for c in opts["y"] if c != x] or opts["y"]
y = p3.selectbox("Y", y_opts, index=_index(y_opts, auto.y if same else None), key=f"sqlc_y_{rid}_{kind}")
color_opts = [None, *[c for c in opts["color"] if c not in (x, y)]]
color = p4.selectbox(
    "Colour by",
    color_opts,
    index=_index(color_opts, auto.color if same else None),
    format_func=lambda c: "(none)" if c is None else c,
    key=f"sqlc_color_{rid}_{kind}",
)

fig, note = sc.build_chart(df, sc.ChartSpec(kind, x, y, color))
if fig is None:
    st.caption(note or "Nothing to chart.")
else:
    plot(fig, key=f"sqlc_fig_{rid}")
    if note:
        st.caption(note)
    with st.expander("Data"):
        st.dataframe(df[[c for c in dict.fromkeys([x, y, color]) if c]], hide_index=True)
