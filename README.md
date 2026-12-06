# explore-spotify

Explore Spotify on **DuckDB**: five years of daily charts from ~70 countries, audio features for ~90k
tracks, your own Extended Streaming History and the live Spotify Web API, all in one local database
file. On top of it you get a CLI, a 16-page **Streamlit** dashboard with a SQL console, and a public
**DuckDB-WASM** site that runs entirely in the browser.

[![World Map page: the #1 song in every country for one ISO week](docs/screenshots/world_map.png)](docs/screenshots/world_map.png)

* **Live site** (public chart and feature data only): <https://aannapureddy.github.io/explore-spotify/>
* **Roadmap:** [issue #31](https://github.com/aannapureddy/explore-spotify/issues/31) ·
  **Project board:** <https://github.com/users/aannapureddy/projects/1>
* **Docs:** [architecture](docs/architecture.md) · [data dictionary](docs/data_dictionary.md) ·
  [contributing](CONTRIBUTING.md) · [static site](site/README.md)

## Contents

* [Quickstart](#quickstart)
* [Data sources](#data-sources): [charts](#1-historical-charts-kaggle) ·
  [audio features](#2-audio-features-hugging-face) · [streaming history](#3-your-extended-streaming-history) ·
  [Web API](#4-the-spotify-web-api)
* [Feature tour](#feature-tour)
* [CLI reference](#cli-reference)
* [Privacy model](#privacy-model)
* [Data caveats](#data-caveats)
* [Credits](#credits)

## Quickstart

You need [uv](https://docs.astral.sh/uv/) and Python 3.11+ (uv installs it if missing).

```bash
git clone https://github.com/aannapureddy/explore-spotify.git && cd explore-spotify
uv sync                                  # install
uv run explore-spotify init              # create data/explore_spotify.duckdb (schema + empty marts)
uv run explore-spotify ingest tracks     # audio features: public download, no account
uv run explore-spotify ingest charts path/to/archive.zip   # charts: see below
uv run explore-spotify build             # rebuild the derived marts
uv run explore-spotify doctor            # what's loaded, public/private, row counts, match coverage
uv run explore-spotify app               # open the dashboard at http://localhost:8501
```

Every page renders on an empty database and tells you which command loads the data it needs, so you can
start with any one source. Settings come from environment variables or a `.env` file
(`cp .env.example .env`):

| Variable | Default | Purpose |
|---|---|---|
| `EXPLORE_SPOTIFY_DATA_DIR` | `data` | Database, raw downloads, OAuth token cache |
| `EXPLORE_SPOTIFY_DB_PATH` | `<data dir>/explore_spotify.duckdb` | Use a different database file |
| `EXPLORE_SPOTIFY_DUCKDB_MEMORY_LIMIT` | DuckDB default | e.g. `6GB`; DuckDB spills to disk beyond it |
| `SPOTIPY_CLIENT_ID`, `SPOTIPY_CLIENT_SECRET` | unset | Spotify Web API app credentials |
| `SPOTIPY_REDIRECT_URI` | `http://127.0.0.1:8888/callback` | Must match the URI registered for your app |

## Data sources

Run `uv run explore-spotify build` after loading anything, so the marts pick up the new data.

### 1. Historical charts (Kaggle)

Daily **Top 200** and **Viral 50** charts for ~70 regions (including Global), 2017-01-01 to 2021-12-31:
~26.2M rows from the Kaggle dataset [Spotify Charts](https://www.kaggle.com/datasets/dhruvildave/spotify-charts)
by Dhruvil Dave. The archive is ~1 GB (a 3.5 GB CSV inside), and the load itself takes under a minute.

You need a free Kaggle account. Pick one of these:

* **Manual download.** Sign in, click *Download* on the
  [dataset page](https://www.kaggle.com/datasets/dhruvildave/spotify-charts) and load the zip as-is:

  ```bash
  uv run explore-spotify ingest charts ~/Downloads/archive.zip
  ```

* **Kaggle API.** Create a token under *Kaggle → Settings → API* and either save it as
  `~/.kaggle/kaggle.json` or export `KAGGLE_USERNAME` and `KAGGLE_KEY`. Then:

  ```bash
  uv sync --extra kaggle
  uv run explore-spotify ingest charts --kaggle
  ```

Useful options: `--sample 200000` (the first N rows, for a quick try), `--since 2021-01-01` /
`--until ...` (a date range), `--url URL` (any other mirror of the CSV/zip) and `--refresh` (re-download).

### 2. Audio features (Hugging Face)

Danceability, energy, valence, tempo and the other audio features, plus genre labels, for ~90k tracks in
114 genres, from [maharshipandya/spotify-tracks-dataset](https://huggingface.co/datasets/maharshipandya/spotify-tracks-dataset).
It's a public download with no account needed:

```bash
uv run explore-spotify ingest tracks                 # downloads once into data/raw/, then works offline
uv run explore-spotify ingest tracks --path file.csv # or a local CSV/Parquet copy
```

### 3. Your Extended Streaming History

Spotify will send you every stream you've ever played (timestamp, ms played, track/episode, platform,
shuffle, skip, start and end reasons) as a privacy export.

1. Open <https://www.spotify.com/account/privacy/> while logged in.
2. Under *Download your data*, tick **Extended streaming history** (the "Account data" export only covers
   one year and has no track URIs) and click *Request data*.
3. Confirm the request from the email Spotify sends you. **It can take up to 30 days** (often a few days)
   before a second email arrives with a link to `my_spotify_data.zip`.
4. Load the zip, the extracted folder or a single JSON file. Re-importing the same or an overlapping export
   only adds new plays.

```bash
uv run explore-spotify ingest history ~/Downloads/my_spotify_data.zip
uv run explore-spotify build
```

All of it goes into **private** tables (see [privacy model](#privacy-model)). Identifying fields in the
export (`ip_addr`, `user_agent_decrypted`, `username`, ...) are never read.

### 4. The Spotify Web API

This covers your current top artists and tracks (short, medium and long term), recently played tracks,
playlists and artist genres.

1. Go to the [Spotify developer dashboard](https://developer.spotify.com/dashboard) and click **Create app**.
   Tick *Web API* and add the redirect URI **`http://127.0.0.1:8888/callback`** exactly (Spotify no longer
   accepts `localhost`).
2. Copy the app's *Client ID* and *Client secret* into `.env`:

   ```bash
   cp .env.example .env
   # SPOTIPY_CLIENT_ID=...
   # SPOTIPY_CLIENT_SECRET=...
   # SPOTIPY_REDIRECT_URI=http://127.0.0.1:8888/callback
   ```

3. Authorise once. A browser opens, and the token is cached in `data/.spotify_cache`, which is gitignored.
   Then sync:

   ```bash
   uv run explore-spotify api login
   uv run explore-spotify api sync all        # top items + recent plays + playlists, then enrich artists
   uv run explore-spotify build
   ```

Run `api sync top` regularly (e.g. weekly) to build up snapshots for the rank-change views. New apps run
in *development mode*, which only works for Spotify accounts you add under the app's *User Management*
(your own account is fine).

## Feature tour

Click a thumbnail for the full-size screenshot. Chart and audio-feature pages show the real public
datasets. **The personal-data pages (30–41) show synthetic data**: a generated listening history and fake
API snapshots, not anyone's real listening.

| | | |
|---|---|---|
| [<img src="docs/screenshots/home.png" width="290" alt="Home">](docs/screenshots/home.png)<br>**Home**<br>Row counts per data source and how to load what's missing. | [<img src="docs/screenshots/chart_explorer.png" width="290" alt="Chart Explorer">](docs/screenshots/chart_explorer.png)<br>**10 Chart Explorer**<br>Search a track or artist, follow its daily/weekly rank across countries, and see weekly top-10 bump charts. | [<img src="docs/screenshots/world_map.png" width="290" alt="World Map">](docs/screenshots/world_map.png)<br>**11 World Map**<br>The number-one song and top artist in every country, week by week, with an animated timeline and local-hit views. |
| [<img src="docs/screenshots/country_similarity.png" width="290" alt="Country Similarity">](docs/screenshots/country_similarity.png)<br>**12 Country Similarity**<br>Which countries share taste: Jaccard/cosine overlap of Top 200s, clustered heatmap, dendrogram and drift over time. | [<img src="docs/screenshots/hit_diffusion.png" width="290" alt="Hit Diffusion">](docs/screenshots/hit_diffusion.png)<br>**13 Hit Diffusion**<br>How a hit travels from country to country, and which countries chart songs first. | [<img src="docs/screenshots/longevity.png" width="290" alt="Longevity">](docs/screenshots/longevity.png)<br>**14 Longevity & Dominance**<br>Chart-run survival curves, one-hit wonders and market concentration (Gini, HHI, top-10 artist share). |
| [<img src="docs/screenshots/seasonality.png" width="290" alt="Seasonality">](docs/screenshots/seasonality.png)<br>**15 Seasonality**<br>Calendar heatmaps, Christmas comebacks, weekday effects and year-over-year curves. | [<img src="docs/screenshots/audio_feature_lab.png" width="290" alt="Audio Feature Lab">](docs/screenshots/audio_feature_lab.png)<br>**20 Audio Feature Lab**<br>Feature distributions by genre, correlations, radar comparisons and a PCA map of ~90k tracks. | [<img src="docs/screenshots/sound_of_a_country.png" width="290" alt="Sound of a Country">](docs/screenshots/sound_of_a_country.png)<br>**21 Sound of a Country**<br>Stream-weighted moods of each country's Top 200: maps, trends, key/mode and fingerprints. |
| [<img src="docs/screenshots/song_similarity.png" width="290" alt="Song Similarity">](docs/screenshots/song_similarity.png)<br>**22 Song Similarity**<br>"Songs like X": nearest neighbours by cosine similarity over standardised audio features, with explanations. | [<img src="docs/screenshots/my_listening.png" width="290" alt="My Listening">](docs/screenshots/my_listening.png)<br>**30 My Listening** *(synthetic data)*<br>Your history at a glance: KPIs, a GitHub-style calendar, hour × weekday clock, sessions and top artists over time. | [<img src="docs/screenshots/my_habits.png" width="290" alt="My Habits">](docs/screenshots/my_habits.png)<br>**31 My Habits** *(synthetic data)*<br>Skips, how plays start and end, shuffle vs intentional, streaks, discovery, artist loyalty and diversity. |
| [<img src="docs/screenshots/my_taste.png" width="290" alt="My Taste">](docs/screenshots/my_taste.png)<br>**32 My Taste × Features** *(synthetic data)*<br>Your plays joined with audio features and the charts: mood over time, genre drift, a mainstream score. | [<img src="docs/screenshots/year_in_review.png" width="290" alt="Year in Review">](docs/screenshots/year_in_review.png)<br>**33 Year in Review** *(synthetic data)*<br>Wrapped-style story cards for any year, plus a shareable summary card (PNG or HTML download). | [<img src="docs/screenshots/live_top_and_genres.png" width="290" alt="Live Top & Genres">](docs/screenshots/live_top_and_genres.png)<br>**40 Live Top & Genres** *(synthetic data)*<br>Your Web API top artists/tracks per term, snapshot diffs, a genre map, artist-genre network and taste drift. |
| [<img src="docs/screenshots/playlist_analyzer.png" width="290" alt="Playlist Analyzer">](docs/screenshots/playlist_analyzer.png)<br>**41 Playlist Analyzer** *(synthetic data)*<br>Playlist composition, duplicates, overlap (UpSet + Jaccard) and "playlist doctor" clean-up suggestions. | [<img src="docs/screenshots/sql_console.png" width="290" alt="SQL Console">](docs/screenshots/sql_console.png)<br>**90 SQL Console**<br>Read-only SQL with a schema browser (public/private badges), examples, history, auto-chart and downloads. |  |

### The static site

The [public site](https://aannapureddy.github.io/explore-spotify/) is a no-build DuckDB-WASM app over a
~10 MB allowlisted Parquet export of the public marts. It has four routes: map, charts, audio features and a
SQL playground. See [site/README.md](site/README.md) to build and serve it locally.

| | | | |
|---|---|---|---|
| [<img src="docs/screenshots/site_map.png" width="200" alt="Site: world map">](docs/screenshots/site_map.png) | [<img src="docs/screenshots/site_charts.png" width="200" alt="Site: chart explorer">](docs/screenshots/site_charts.png) | [<img src="docs/screenshots/site_features.png" width="200" alt="Site: audio features">](docs/screenshots/site_features.png) | [<img src="docs/screenshots/site_sql.png" width="200" alt="Site: SQL playground">](docs/screenshots/site_sql.png) |
| `#/map` | `#/charts` | `#/features` | `#/sql` |

## CLI reference

Prefix everything with `uv run` (or activate `.venv`). `--help` works on every command.

| Command | What it does |
|---|---|
| `explore-spotify init` | Create the database and apply the schema and marts (idempotent). |
| `explore-spotify build` | Re-apply the schema and rebuild every mart. Run after each load. |
| `explore-spotify doctor` | Config, every table with its visibility and row count, and track-resolution coverage per source. |
| `explore-spotify query "SQL" [--limit 50]` | Run SQL against the database and print the result. |
| `explore-spotify app [--port 8501]` | Launch the Streamlit dashboard. |
| `explore-spotify ingest charts [PATH] [--kaggle] [--url URL] [--sample N] [--since D] [--until D] [--refresh]` | Load the Kaggle charts from a local zip/CSV, or download them. |
| `explore-spotify ingest tracks [--path FILE] [--url URL] [--refresh]` | Load audio features + genres from Hugging Face (or a local file). |
| `explore-spotify ingest history PATH` | Import your Extended Streaming History (zip, folder or JSON). |
| `explore-spotify api login` | Authorise the app with Spotify (opens a browser once). |
| `explore-spotify api sync top [--date D]` | Snapshot top artists and tracks for the short, medium and long term. |
| `explore-spotify api sync recent` | Append recently played tracks newer than the last sync. |
| `explore-spotify api sync playlists [--force]` | Mirror your playlists and their tracks. |
| `explore-spotify api sync all [--no-enrich]` | All of the above, then enrich new artists. |
| `explore-spotify api enrich artists [--refresh]` | Fetch genres, followers and images for artists already in the API tables. |
| `explore-spotify export table NAME [-f csv\|parquet] [-o PATH]` | Write one table or view to a file (default `data/exports/`). |
| `explore-spotify export site [-o site/data] [--budget-mb 50]` | Export the public, allowlisted datasets for the static site. |
| `explore-spotify export verify-site [site/data]` | Exit 1 if the exported folder contains anything not provably public. |
| `explore-spotify docs [-o docs/data_dictionary.md] [--from-db] [--check]` | Regenerate the [data dictionary](docs/data_dictionary.md); `--check` fails if it's stale. |

## Privacy model

Your listening history and API data never leave `data/`, which is gitignored together with `.env` and the
OAuth token cache. The [architecture doc](docs/architecture.md#the-privacy-boundary) has the diagram. The
rules are enforced in code and tests:

* **Public/private registry.** Every table and view is registered in `table_registry` as `public` or
  `private` by the SQL file that creates it, and a test fails on anything unregistered. Anything derived
  from `plays` or the `api_*` tables is private. `explore-spotify doctor`, the SQL console and the
  [data dictionary](docs/data_dictionary.md) all show the visibility.
* **Private loaders never write shared tables.** `ingest history` and `api sync` write only their own
  private tables, never the shared `tracks` / `artists` / `track_artists` / `track_genres` dimensions.
  Otherwise the public data would reveal what you listen to. Matching your plays to audio features
  happens in the private `track_xref` / `plays_enriched` marts.
* **Allowlisted export.** `export site` only writes a fixed list of datasets, each with a query and its
  declared sources. A private or unregistered source aborts the export, and the query text is scanned so it
  can't read anything undeclared.
* **`verify-site`.** It independently re-checks an exported folder before deploy: every source must be
  public and there must be no unexpected files. The GitHub Pages workflow deploys only the aggregated
  export attached to the `site-data` release (published with `scripts/publish_site_data.sh`) and runs
  this check before publishing. Raw Kaggle data is never redistributed.

## Data caveats

* **Charts stop at the end of 2021.** The Kaggle dump covers 2017-01-01 to 2021-12-31 (the Global Top 200
  ends 2021-12-20), and some countries join late or have gaps. The pages flag partial windows. Your own
  history can run past 2021, so chart comparisons (e.g. the mainstream score) only cover the overlap.
* **Audio-feature coverage is partial.** The features dataset has ~90k tracks, so only ~29% of Top 200
  streams match by exact track id. With name-based matching (`track_features_resolved`), coverage rises to
  **~44% of Top 200 streams**. Feature-weighted chart views show their coverage and skew towards tracks
  that are in the dataset. `explore-spotify doctor` prints coverage for your own data too.
* **Spotify Web API deprecations.** Since November 2024, apps created after that date can't call
  `audio-features`, `audio-analysis`, `recommendations` or `related-artists`, or read Spotify-owned
  algorithmic and editorial playlists. That's why features come from the Hugging Face dataset and this
  project never calls those endpoints. Development-mode apps only work for users you add to the app.
* **Top items are snapshots.** Spotify only returns your *current* top 50 per term, so history builds up
  only as often as you run `api sync top`. Recently-played only returns the last 50 plays.
* **Popularity and genres are snapshots too.** Track popularity comes from the features dataset at the
  time it was scraped, and artist genres come from the API at sync time.

## Credits

* **[Spotify Charts](https://www.kaggle.com/datasets/dhruvildave/spotify-charts)** by Dhruvil Dave on
  Kaggle. Licence: [ODbL](https://opendatacommons.org/licenses/odbl/1-0/) (Database); the contents are ©
  their original authors. Compiled from Spotify's public charts.
* **[Spotify Tracks Dataset](https://huggingface.co/datasets/maharshipandya/spotify-tracks-dataset)** by
  Maharshi Pandya on Hugging Face. Licence: BSD, per its dataset card. Audio features originally from the
  Spotify Web API.
* Built with [DuckDB](https://duckdb.org/), [Streamlit](https://streamlit.io/), [Plotly](https://plotly.com/python/),
  [DuckDB-WASM](https://duckdb.org/docs/api/wasm/overview), [Observable Plot](https://observablehq.com/plot/)
  and [world-atlas](https://github.com/topojson/world-atlas) (Natural Earth).
* This project is not affiliated with or endorsed by Spotify. Spotify is a trademark of Spotify AB.

Code licence: MIT (see `pyproject.toml`). See [CONTRIBUTING.md](CONTRIBUTING.md) to add a loader, mart or page.
