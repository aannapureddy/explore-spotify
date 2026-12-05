# explore-spotify

Explore Spotify on **DuckDB**: historical charts from ~70 countries, audio features for ~100k tracks,
your own Extended Streaming History, and the live Spotify Web API. You get a CLI, a multi-page
**Streamlit** dashboard and a public **DuckDB-WASM** site.

> 🚧 Under active construction. Follow the [🗺️ Roadmap](https://github.com/aannapureddy/explore-spotify/issues/31).

## Quickstart

```bash
uv sync
cp .env.example .env            # add Spotify API credentials (only needed for `api` commands)
uv run explore-spotify init     # creates data/explore_spotify.duckdb
uv run explore-spotify doctor   # what's loaded?
uv run explore-spotify app      # open the dashboard
```

| Command | What it does |
|---|---|
| `explore-spotify init` | Create the DuckDB database and schema (idempotent) |
| `explore-spotify ingest …` | Load a data source (charts, tracks, history) |
| `explore-spotify build` | Rebuild derived SQL marts |
| `explore-spotify query "SQL"` | Ad-hoc SQL |
| `explore-spotify export table NAME` | Write a table to Parquet/CSV |
| `explore-spotify doctor` | Tables, privacy levels and row counts |
| `explore-spotify app` | Launch Streamlit |

## Privacy

Your listening history and API data stay in your local `data/` directory (gitignored). Every table is
tagged `public` or `private`; the static-site export refuses private ones.

See [CONTRIBUTING.md](CONTRIBUTING.md) for the architecture and conventions.
