# Contributing

Work is tracked on the [🗺️ Roadmap](https://github.com/aannapureddy/explore-spotify/issues/31) and the
[project board](https://github.com/users/aannapureddy/projects/1). The public site is deployed from `master`
to <https://aannapureddy.github.io/explore-spotify/>. Read [docs/architecture.md](docs/architecture.md)
first for how the pieces fit together.
**One issue → one branch (`feat/<issue>-<slug>`) → one PR whose body says `Closes #<issue>`.**

```bash
uv sync                      # install
uv run explore-spotify init  # create data/explore_spotify.duckdb
uv run ruff format . && uv run ruff check . && uv run pytest
uv run explore-spotify app   # Streamlit
uv run explore-spotify docs  # regenerate docs/data_dictionary.md after any schema/mart change
```

## Layout

| Path | What lives there |
|---|---|
| `src/explore_spotify/config.py` | Settings from env / `.env` (`get_settings()`) |
| `src/explore_spotify/db.py` | `connect`, `init_db`, `apply_schema`, `build_marts`, `row_count`, `table_registry` helpers |
| `src/explore_spotify/sql/schema/NN_<feature>.sql` | Idempotent DDL. Applied in filename order on every `init`/`build`. |
| `src/explore_spotify/sql/marts/NN_<feature>__<name>.sql` | `CREATE OR REPLACE VIEW/TABLE`. Applied after the schema, in filename order. |
| `src/explore_spotify/ingest/<source>.py` | A loader. Exposes `app = typer.Typer()`; auto-mounted as `explore-spotify ingest <name>` (or top-level with `CLI_PARENT = "root"`). Put the logic in a plain `load(con, ...)` function so tests can call it. |
| `src/explore_spotify/commands/<name>.py` | Extra top-level CLI groups (auto-mounted). |
| `src/explore_spotify/analytics/<feature>.py` | Pure functions `f(con, ...) -> pandas.DataFrame`, unit-tested against fixtures. |
| `src/explore_spotify/app/pages/NN_<Name>.py` | One Streamlit page. Numbering: 10–19 charts, 20–29 audio features, 30–39 history, 40–49 API, 90 tools. |
| `src/explore_spotify/viz/theme.py` | Plotly template, palettes, `color_map`, `invert_rank_axis`, number formatters. |
| `src/explore_spotify/export.py` | Static-site export allowlist and `verify_site`. |
| `src/explore_spotify/docs_gen.py` | Generates `docs/data_dictionary.md` (`explore-spotify docs`). |
| `site/` | The no-build DuckDB-WASM site (see `site/README.md`). |
| `docs/` | Architecture, the generated data dictionary, README screenshots. |
| `tests/fixtures/` | Tiny hand-written sample files. Never commit real personal data. |

## Rules

### Privacy (hard rule)
* Every table **and view** must be registered in `table_registry` as `public` or `private`
  (`INSERT OR REPLACE INTO table_registry VALUES (name, visibility, source, description)` at the end of
  its SQL file). `tests/test_db.py` fails otherwise.
* Anything derived from personal history or the live API is `private`, including marts built on them.
* Private loaders (history, api) **must not insert into the shared `tracks` / `artists` /
  `track_artists` / `track_genres` tables** - that would leak what you listen to into public data. Keep
  their own tables; join via `track_xref`.
* The static-site export refuses private tables.

### Shared tables (`00_core.sql`)
`countries`, `artists`, `tracks`, `track_artists`, `artist_genres` (private), `track_genres`, and the
macros `norm_text(s)` and `artist_key(name)`. Artists from name-only sources use `artist_key(name)` as their
id; Spotify ids are used when known. Upsert with `INSERT OR REPLACE` / `ON CONFLICT DO UPDATE` so loads are
idempotent.

### Marts
* **Order matters.** `build_marts` runs mart files alphabetically, so a mart must sort *after* every mart
  it reads. Use the `NN_` prefix for layers (`05_xref__*` resolution marts come first; feature marts use
  their page number) and, within one feature, name files so dependencies sort first
  (`12_similarity__country_tracks` before `12_similarity__pairs`). The dependency layers are drawn in
  [docs/architecture.md](docs/architecture.md#mart-dependency-layers).
* Every mart must build on an **empty** database, and `build` re-runs all of them, so keep each one
  under ~30 s on the full charts data. Materialise (`CREATE OR REPLACE TABLE`) anything that aggregates
  `chart_entries`; use views for cheap joins.
* Join charts to audio features through `track_features_resolved` (public) and personal ids through
  `track_xref` / `plays_enriched` (private). Don't join on raw `track_id`, which only matches ~29% of streams.
* Column comments help: an inline `-- comment` after a column in `sql/schema` DDL, or a
  `--   column   description` line in a mart's header comment, ends up in the data dictionary.

### Docs
* After adding or changing a table, view or column, run `uv run explore-spotify docs` and commit
  `docs/data_dictionary.md`. `tests/test_docs_gen.py` fails while it's stale. It is generated from a fresh,
  empty database so it never contains row counts or personal data (`--from-db` adds row counts for local
  use, but don't commit that).
* README screenshots live in `docs/screenshots/` (1400 × 1000, palette-quantised PNG, < 100 KB each).
  Personal-data pages must be captured from synthetic data, never a real export.

### Pages
* Start with `page_setup(...)` then `require_data([...tables], hint="explore-spotify ingest ...")`; a page
  must render on an empty database (`tests/test_app_pages.py` checks every page).
* Query with `query_df(sql, params)` (cached, read-only). Keep heavy SQL in marts / `analytics/`.
* Render Plotly with `plot(fig)`. It uses `width="stretch"` (don't pass `use_container_width`) and **returns**
  the `st.plotly_chart` result, so `event = plot(fig, on_select="rerun", key="...")` gives you click and
  selection events.

### Charts
* Colours: `theme.CATEGORICAL` in fixed order; never cycle - fold extra series into "Other"
  (`theme.color_map`). Colour follows the entity, not its rank. Scatter/maps with categorical hue: max 3 hues.
* Magnitude → `SEQUENTIAL_SCALE` (one hue). Polarity → `DIVERGING_SCALE` (grey midpoint).
* Never a dual y-axis. Thin marks, 2px lines, a legend for ≥ 2 series, hover tooltips, chart positions
  with #1 at the top (`invert_rank_axis`). Offer the data as a table (`st.dataframe`) in an expander.

### Libraries
pandas 3 (copy-on-write, Arrow strings), DuckDB ≥ 1.2 (prefer pushing work into SQL), Plotly, scipy,
scikit-learn, networkx, Streamlit ≥ 1.68. If you need a new dependency, `uv add` it and commit `uv.lock`.

### DuckDB 2 gotchas
Local development runs DuckDB 2.x, while `pyproject.toml` still allows older versions. Write SQL that works
on both:
* Don't use arrow-lambda syntax (`list_transform(l, x -> x + 1)`). Use list comprehensions
  (`[x + 1 FOR x IN l]`) or avoid lambdas.
* `ORDER BY <col>` can fail to bind with `GROUP BY ALL` when `<col>` is also a column of an input table.
  Wrap the aggregate in a subquery and order outside it.
* `.df()` returns `DATE` columns as pandas datetimes (`datetime64`), not `datetime.date` objects. Compare
  them with `pd.Timestamp`.
* Timestamps in `plays` are `TIMESTAMPTZ` in UTC. Convert with `timezone('UTC', ts)` (or the user's zone)
  before bucketing by day or hour.
* Always check a new mart or page against the real data (see "Real data" below), because fixtures miss
  binding and performance problems.

### Real data
Tests use tiny hand-written fixtures. To check a change at full scale, load the public datasets
(`ingest tracks`, `ingest charts`, `build`) and time your mart and page queries. For personal-data pages,
generate a synthetic history or API export in a temporary directory. Never commit real or synthetic
personal data.
