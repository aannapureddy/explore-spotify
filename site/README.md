# explore-spotify static site

A no-build static site that queries the exported Parquet files **in the browser** with
[DuckDB-WASM](https://duckdb.org/docs/api/wasm/overview) and draws charts with
[Observable Plot](https://observablehq.com/plot/). No Node and no bundler: `index.html` plus ES modules,
with third-party code loaded from jsdelivr at exact versions (see the import map in `index.html`).

| Page | What it shows | Datasets |
|---|---|---|
| `#/map` | #1 Top 200 track per country for a chosen ISO week (slider) | `worldmap_weekly`, `countries` + world-atlas 110m TopoJSON |
| `#/charts` | Track search, daily position over time (#1 on top), weekly Top 10 per country | `chart_tracks`, `chart_global_daily`, `chart_daily_top10`, `chart_weekly_top10` |
| `#/features` | Genre fingerprint heatmap, one genre vs. all genres, scatter of a 15k-track sample | `genre_fingerprint`, `feature_tracks` |
| `#/sql` | SQL playground over every dataset (first 500 rows) with examples and a table list | all |

## Build the data

The site reads `site/data/*.parquet` and `site/data/manifest.json` (gitignored). These come from the
public, allowlisted export (private tables are refused):

```bash
uv run explore-spotify ingest charts path/to/archive.zip   # Kaggle Spotify Charts (or --kaggle with an API token)
uv run explore-spotify ingest tracks    # HF spotify-tracks-dataset
uv run explore-spotify build            # marts
uv run explore-spotify export site --out site/data   # ~10 MB
```

## Publish

GitHub Pages deploys `site/` plus the data attached to the `site-data` release. To refresh that data
from your local database (public tables only; `verify-site` runs first):

```bash
scripts/publish_site_data.sh   # export → verify → upload to the site-data release → trigger pages.yml
```

## Serve locally

```bash
cd site && python -m http.server 8000
# open http://localhost:8000/
```

All paths are relative (`./data/...`, `./js/...`), so the site also works from a sub-path such as
`https://<user>.github.io/explore-spotify/`. To try that locally, serve the parent of a directory
named `explore-spotify` that contains (or links to) this folder.

## Files

```
index.html          import map (pinned CDN versions), header, theme bootstrap
css/style.css       palette/chrome from src/explore_spotify/viz/theme.py as CSS custom properties (light + dark)
js/app.js           hash router, theme toggle (auto -> light -> dark), footer with attributions
js/db.js            DuckDB-WASM bootstrap; one view per dataset over HTTP Parquet; query helpers
js/geo.js           world TopoJSON URL + ISO3 -> ISO numeric lookup for the chart countries
js/ui.js            palette, DOM/format helpers, loading/error states, tables
js/pages/*.js       one module per page, each exporting mount(root) -> { rerender }
```

Colour rules follow CONTRIBUTING: categorical hues in fixed order (max 3 on the map, the rest grey),
the single-hue sequential scale for magnitudes, chart positions with #1 at the top.
