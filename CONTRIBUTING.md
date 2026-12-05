# Contributing

Work is tracked on the [🗺️ Roadmap](https://github.com/aannapureddy/explore-spotify/issues/31).
**One issue → one branch (`feat/<issue>-<slug>`) → one PR whose body says `Closes #<issue>`.**

```bash
uv sync                      # install
uv run explore-spotify init  # create data/explore_spotify.duckdb
uv run ruff format . && uv run ruff check . && uv run pytest
uv run explore-spotify app   # Streamlit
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

### Pages
* Start with `page_setup(...)` then `require_data([...tables], hint="explore-spotify ingest ...")`; a page
  must render on an empty database (`tests/test_app_pages.py` checks every page).
* Query with `query_df(sql, params)` (cached, read-only). Keep heavy SQL in marts / `analytics/`.
* Render Plotly with `plot(fig)`.

### Charts
* Colours: `theme.CATEGORICAL` in fixed order; never cycle - fold extra series into "Other"
  (`theme.color_map`). Colour follows the entity, not its rank. Scatter/maps with categorical hue: max 3 hues.
* Magnitude → `SEQUENTIAL_SCALE` (one hue). Polarity → `DIVERGING_SCALE` (grey midpoint).
* Never a dual y-axis. Thin marks, 2px lines, a legend for ≥ 2 series, hover tooltips, chart positions
  with #1 at the top (`invert_rank_axis`). Offer the data as a table (`st.dataframe`) in an expander.

### Libraries
pandas 3 (copy-on-write, Arrow strings), DuckDB ≥ 1.1 (prefer pushing work into SQL), Plotly, scipy,
scikit-learn, networkx. If you need a new dependency, `uv add` it and commit `uv.lock`.
