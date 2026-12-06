"""Generate ``docs/data_dictionary.md`` from the live database catalogue.

The dictionary lists every table and view in ``information_schema``, grouped by the ``source`` recorded in
``table_registry``, with its visibility, description, the SQL file that defines it and its columns
(name, type and a description). Column descriptions come from, in order of preference:

1. a DuckDB ``COMMENT ON COLUMN`` (``duckdb_columns().comment``), if any;
2. an inline ``-- comment`` after the column in a ``sql/schema`` ``CREATE TABLE`` statement;
3. a ``--   column   description`` line in a mart file's header comment.

By default it is generated from a fresh, empty in-memory database (schema + marts applied), so the output
is deterministic and never reflects anyone's data. Pass a connection to a populated database together with
``row_counts=True`` to include row counts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

import duckdb

from explore_spotify import db

DEFAULT_OUT = Path("docs/data_dictionary.md")
SOURCE_ORDER = ("core", "charts", "tracks", "history", "api", "derived")
SOURCE_TITLES = {
    "core": "Core (shared dimensions)",
    "charts": "Charts (Kaggle Spotify Charts)",
    "tracks": "Tracks & audio features (Hugging Face)",
    "history": "Extended Streaming History (personal)",
    "api": "Spotify Web API (personal)",
    "derived": "Derived marts",
}
UNREGISTERED = "unregistered"

_CREATE_RE = re.compile(
    r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:TABLE|VIEW)\s+(?:IF\s+NOT\s+EXISTS\s+)?\"?(\w+)\"?",
    re.IGNORECASE,
)
_SCHEMA_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?\"?(\w+)\"?\s*\((.*?)\n\);", re.IGNORECASE | re.DOTALL
)
_INLINE_COL_RE = re.compile(r"^\s*\"?(\w+)\"?\s+[A-Za-z].*?--\s*(.+?)\s*$")
# "--   column  description" or "-- column     description" (an indent or a gap of 2+ spaces).
_HEADER_COL_RE = re.compile(
    r"^--(?:\s{2,}([\w\"]+(?:\s*/\s*[\w\"]+)*)\s+|\s([\w\"]+(?:\s*/\s*[\w\"]+)*)\s{2,})(\S.*?)\s*$"
)


@dataclass
class Column:
    name: str
    type: str
    description: str = ""


@dataclass
class Relation:
    name: str
    kind: str  # "table" | "view"
    visibility: str
    source: str
    description: str
    defined_in: str
    columns: list[Column] = field(default_factory=list)
    rows: int | None = None


def _sql_texts() -> dict[str, str]:
    """``{"schema/00_core.sql": text, "marts/10_x__y.sql": text, ...}``."""
    out: dict[str, str] = {}
    for sub in ("schema", "marts"):
        root = resources.files(db.SQL_PACKAGE).joinpath(sub)
        for p in sorted(root.iterdir(), key=lambda p: p.name):
            if p.name.endswith(".sql"):
                out[f"{sub}/{p.name}"] = p.read_text(encoding="utf-8")
    return out


def _definitions(texts: dict[str, str]) -> dict[str, str]:
    """Object name -> the SQL file that creates it (first file wins)."""
    defs: dict[str, str] = {}
    for path, text in texts.items():
        for m in _CREATE_RE.finditer(_strip_comments(text)):
            defs.setdefault(m.group(1), path)
    return defs


def _strip_comments(sql: str) -> str:
    return "\n".join(line.split("--", 1)[0] for line in sql.splitlines())


def _column_notes(texts: dict[str, str], defs: dict[str, str]) -> dict[tuple[str, str], str]:
    """``(object, column) -> description`` harvested from SQL comments."""
    notes: dict[tuple[str, str], str] = {}
    for path, text in texts.items():
        if path.startswith("schema/"):
            for m in _SCHEMA_TABLE_RE.finditer(text):
                table = m.group(1)
                for line in m.group(2).splitlines():
                    cm = _INLINE_COL_RE.match(line)
                    if cm and cm.group(1).upper() not in {"PRIMARY", "UNIQUE", "CHECK", "FOREIGN"}:
                        notes.setdefault((table, cm.group(1)), cm.group(2))
        else:
            objects = [name for name, p in defs.items() if p == path]
            header = []
            for line in text.splitlines():
                if not line.startswith("--"):
                    break
                header.append(line)
            for line in header:
                hm = _HEADER_COL_RE.match(line)
                if not hm:
                    continue
                names = hm.group(1) or hm.group(2)
                for col in (c.strip().strip('"') for c in names.split("/")):
                    for obj in objects:
                        notes.setdefault((obj, col), hm.group(3))
    return notes


def collect(con: duckdb.DuckDBPyConnection, *, row_counts: bool = False) -> list[Relation]:
    """Every table/view in ``main`` with its registry entry and columns, sorted by name."""
    texts = _sql_texts()
    defs = _definitions(texts)
    notes = _column_notes(texts, defs)
    registry = {
        r[0]: r[1:]
        for r in con.execute(
            "SELECT table_name, visibility, source, coalesce(description, '') FROM table_registry"
        ).fetchall()
    }
    comments = {
        (r[0], r[1]): r[2]
        for r in con.execute(
            "SELECT table_name, column_name, comment FROM duckdb_columns() "
            "WHERE schema_name = 'main' AND comment IS NOT NULL AND comment <> ''"
        ).fetchall()
    }
    table_comments = {
        r[0]: r[1]
        for r in con.execute(
            "SELECT table_name, comment FROM duckdb_tables() WHERE schema_name = 'main' AND comment <> '' "
            "UNION ALL "
            "SELECT view_name, comment FROM duckdb_views() WHERE schema_name = 'main' AND comment <> ''"
        ).fetchall()
    }
    rels: list[Relation] = []
    for name, ttype in con.execute(
        "SELECT table_name, table_type FROM information_schema.tables "
        "WHERE table_schema = 'main' ORDER BY table_name"
    ).fetchall():
        vis, source, desc = registry.get(name, (UNREGISTERED, UNREGISTERED, ""))
        cols = [
            Column(c, t, comments.get((name, c)) or notes.get((name, c), ""))
            for c, t in con.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_schema = 'main' AND table_name = ? ORDER BY ordinal_position",
                [name],
            ).fetchall()
        ]
        rels.append(
            Relation(
                name=name,
                kind="view" if ttype == "VIEW" else "table",
                visibility=vis,
                source=source,
                description=desc or table_comments.get(name, ""),
                defined_in=defs.get(name, ""),
                columns=cols,
                rows=db.row_count(con, name) if row_counts else None,
            )
        )
    return rels


def _md(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _link(rel: Relation) -> str:
    return f"[`{rel.name}`](#{rel.name})"


def _page_names() -> dict[str, str]:
    """Page number prefix -> page title, e.g. ``{"10": "Chart Explorer"}``."""
    pages = Path(__file__).parent / "app" / "pages"
    out = {}
    for p in sorted(pages.glob("[0-9][0-9]_*.py")):
        num, _, rest = p.stem.partition("_")
        out[num] = rest.replace("_", " ")
    return out


def _feature(defined_in: str) -> str:
    """``marts/10_chartexp__track_summary.sql`` -> ``10 Chart Explorer (`chartexp`)``."""
    m = re.match(r"marts/(\d+)_(\w+?)__", defined_in)
    if not m:
        return "other"
    num, key = m.groups()
    page = _page_names().get(num, "entity resolution" if key == "xref" else "")
    return f"{page} (`{key}`)" if page else f"`{key}`"


def _group_key(rel: Relation) -> tuple[int, str]:
    order = SOURCE_ORDER.index(rel.source) if rel.source in SOURCE_ORDER else len(SOURCE_ORDER)
    return order, rel.source


def render(rels: list[Relation]) -> str:
    """Markdown for the data dictionary."""
    n_tables = sum(r.kind == "table" for r in rels)
    n_views = len(rels) - n_tables
    n_private = sum(r.visibility == "private" for r in rels)
    lines = [
        "# Data dictionary",
        "",
        "<!-- Generated by `explore-spotify docs` (src/explore_spotify/docs_gen.py). Do not edit. -->",
        "",
        f"{len(rels)} relations ({n_tables} tables, {n_views} views); {len(rels) - n_private} public, "
        f"{n_private} private. Every object is registered in `table_registry`; **private** objects hold or "
        "derive from your personal listening data and are never exported to the static site. See "
        "[architecture.md](architecture.md) for how they fit together.",
        "",
        "Regenerate with `uv run explore-spotify docs` (a test fails when this file is stale).",
        "",
    ]
    groups: dict[str, list[Relation]] = {}
    for rel in sorted(rels, key=lambda r: (_group_key(r), r.name)):
        groups.setdefault(rel.source, []).append(rel)

    lines += ["## Contents", ""]
    for source, members in groups.items():
        title = SOURCE_TITLES.get(source, source)
        if source != "derived":
            lines.append(f"* **{title}**: " + ", ".join(_link(r) for r in members))
            continue
        lines.append(f"* **{title}**, by the feature that builds them:")
        by_feature: dict[str, list[Relation]] = {}
        for r in sorted(members, key=lambda r: (r.defined_in, r.name)):
            by_feature.setdefault(_feature(r.defined_in), []).append(r)
        for feature, rs in by_feature.items():
            lines.append(f"  * {feature}: " + ", ".join(_link(r) for r in rs))
    lines.append("")

    for source, members in groups.items():
        lines += [f"## {SOURCE_TITLES.get(source, source)}", ""]
        for rel in members:
            lines += [f'<a id="{rel.name}"></a>', "", f"### `{rel.name}`", ""]
            if rel.description:
                lines += [_md(rel.description), ""]
            lines += ["| | |", "|---|---|"]
            lines.append(f"| **Kind** | {rel.kind} |")
            lines.append(f"| **Visibility** | {rel.visibility} |")
            if rel.defined_in:
                lines.append(
                    f"| **Defined in** | [`{rel.defined_in}`](../src/explore_spotify/sql/{rel.defined_in}) |"
                )
            if rel.rows is not None:
                lines.append(f"| **Rows** | {rel.rows:,} |")
            lines += ["", "| Column | Type | Description |", "|---|---|---|"]
            for c in rel.columns:
                lines.append(f"| `{c.name}` | `{_md(c.type)}` | {_md(c.description)} |")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def empty_database() -> duckdb.DuckDBPyConnection:
    """A fresh in-memory database with the schema and all marts applied (no data)."""
    con = db.connect(":memory:")
    db.apply_schema(con)
    db.build_marts(con)
    return con


def generate(con: duckdb.DuckDBPyConnection | None = None, *, row_counts: bool = False) -> str:
    """Render the dictionary for ``con`` (default: a fresh empty database)."""
    own = con is None
    con = con or empty_database()
    try:
        return render(collect(con, row_counts=row_counts))
    finally:
        if own:
            con.close()


def strip_row_counts(markdown: str) -> str:
    """Drop the per-relation row-count lines so two dictionaries can be compared."""
    return re.sub(r"^\| \*\*Rows\*\* \|.*\n", "", markdown, flags=re.MULTILINE)
