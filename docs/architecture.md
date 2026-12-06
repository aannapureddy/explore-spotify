# Architecture

explore-spotify is one local DuckDB file plus three ways to look at it: a CLI, a Streamlit dashboard and
a static DuckDB-WASM site. Everything is SQL-first: loaders bulk-load into tables, *marts* (SQL files) derive
views and pre-aggregated tables, and the UIs only run small queries against those marts.

* Every table and view is listed with its columns in the [data dictionary](data_dictionary.md).
* Coding conventions (file naming, page rules, chart colours) are in [CONTRIBUTING.md](../CONTRIBUTING.md).

## Data flow

```mermaid
flowchart LR
    subgraph sources["Sources"]
        kaggle["Kaggle: Spotify Charts<br/>daily Top 200 + Viral 50<br/>2017–2021, ~70 regions"]
        hf["Hugging Face:<br/>spotify-tracks-dataset<br/>~90k tracks, 114 genres"]
        esh["Your Extended<br/>Streaming History<br/>(privacy export zip)"]
        api["Spotify Web API<br/>(OAuth, your account)"]
    end

    subgraph ingest["Loaders: explore-spotify ..."]
        icharts["ingest charts"]
        itracks["ingest tracks"]
        ihistory["ingest history"]
        iapi["api sync / enrich"]
    end

    subgraph duck["DuckDB: data/explore_spotify.duckdb"]
        schema["sql/schema/*.sql<br/>base tables + table_registry"]
        marts["sql/marts/*.sql<br/>views + materialised aggregates"]
    end

    subgraph out["Consumers"]
        cli["CLI<br/>query · doctor · export table · docs"]
        st["Streamlit dashboard<br/>16 pages + SQL console"]
        exp["export site<br/>allowlisted Parquet + manifest"]
        site["DuckDB-WASM site<br/>GitHub Pages"]
    end

    kaggle --> icharts
    hf --> itracks
    esh --> ihistory
    api --> iapi
    icharts & itracks & ihistory & iapi --> schema
    schema -- "explore-spotify build" --> marts
    schema & marts --> cli
    schema & marts --> st
    marts --> exp
    exp -- "export verify-site" --> site
```

1. **Load.** Each loader (`src/explore_spotify/ingest/<source>.py`) downloads or reads its source and does
   the heavy lifting in DuckDB SQL (`read_csv` / `read_json` → staging → idempotent upserts) inside one
   transaction. Re-running a loader never duplicates rows.
2. **Schema.** `sql/schema/NN_<source>.sql` holds idempotent DDL. It is applied on every `init` and `build`,
   so every base table always exists (possibly empty) and the marts always compile.
3. **Marts.** `sql/marts/NN_<feature>__<name>.sql` are `CREATE OR REPLACE VIEW/TABLE` scripts run in filename
   order by `explore-spotify build`. Cheap joins are views; anything that aggregates the 26M-row
   `chart_entries` is materialised so pages stay fast (< 1 s per query on the full data).
4. **Consume.** Streamlit pages read through a cached, read-only connection (`app/common.py: query_df`).
   The site gets a small, allowlisted, public-only Parquet export (~10 MB) and queries it in the browser.

## The privacy boundary

```mermaid
flowchart TB
    subgraph public["PUBLIC: open datasets"]
        direction LR
        charts_t["chart_entries<br/>charts_load_log"]
        feat_t["track_features"]
        shared["shared dims:<br/>tracks · artists ·<br/>track_artists · track_genres · countries"]
        pubmarts["public marts<br/>chartexp_* · worldmap_* · similarity_* ·<br/>diffusion_* · longevity_* · seasonality_* ·<br/>featurelab_* · countrysound_* · songsim_* ·<br/>mytaste_chart_profile · track_features_resolved · track_xref_public"]
    end

    subgraph private["PRIVATE: stays in data/"]
        direction LR
        hist_t["plays · history_imports"]
        api_t["api_top_items · api_tracks · api_artists ·<br/>recent_plays · playlists · playlist_tracks ·<br/>artist_genres"]
        privmarts["private marts<br/>track_xref · track_xref_private ·<br/>plays_enriched ·<br/>mylistening_* · myhabits_* · mytaste_plays ·<br/>livetop_* · playlists_*"]
    end

    ichart["ingest charts"] --> charts_t & shared
    itrack["ingest tracks"] --> feat_t & shared
    ihist["ingest history"] --> hist_t
    iapi["api sync"] --> api_t
    ihist -. "never writes" .-x shared
    iapi -. "never writes" .-x shared

    public --> pubmarts
    public -- "read-only joins" --> privmarts
    hist_t & api_t --> privmarts

    pubmarts --> export["export site<br/>allowlist: name, SQL, declared sources"]
    export --> verify{"verify-site:<br/>every source<br/>registered public?"}
    verify -- yes --> pages["GitHub Pages"]
    privmarts -. "refused" .-x export
```

The rules that keep personal data out of anything shareable:

* **Registry.** Every table *and view* is registered in `table_registry` as `public` or `private` by the SQL
  file that creates it. `tests/test_db.py` fails on any unregistered object. Anything that reads `plays` or an
  `api_*` table is `private`, transitively.
* **Private loaders don't touch shared tables.** `ingest history` and `api sync` write only their own
  private tables. If they upserted into `tracks` / `artists`, the public dimension would reveal what you
  listen to. Cross-source matching happens in the private `track_xref` mart instead.
* **Export allowlist.** `export site` only knows a fixed list of datasets, each with a SQL query and the
  objects it reads. A declared source that is private or unregistered aborts the export, and the query
  text is scanned for `FROM` / `JOIN` targets so it can't read anything it didn't declare.
* **verify-site.** Before deploy, `export verify-site site/data` re-checks the written folder on its own:
  each dataset's sources must be public *now* and the folder may hold only the manifest and the files it
  lists. The Pages workflow downloads the aggregated export from the `site-data` GitHub Release
  (`scripts/publish_site_data.sh` uploads it) and runs this check before deploying.
* Your data lives in `data/` (gitignored), alongside the OAuth token cache. The history loader never
  reads the identifying fields in the export (`ip_addr`, `user_agent_decrypted`, `username`, ...).

## Mart dependency layers

`build_marts` runs mart files **alphabetically**, so a mart must sort after everything it reads. The `NN_`
prefix encodes the layer: `05_` resolution marts first, then feature marts (`10_`–`41_`, numbered like
their pages). Within a feature, a file that reads another of the same prefix must sort after it
(e.g. `12_similarity__pairs` after `12_similarity__country_tracks`).

```mermaid
flowchart TB
    subgraph L0["Base tables: sql/schema"]
        direction LR
        ce[chart_entries]
        tf["track_features · track_genres"]
        dims["tracks · artists · track_artists · countries"]
        plays[plays]
        apit["api_* · playlists · playlist_tracks · recent_plays"]
    end

    subgraph L1["05_xref: entity resolution"]
        direction LR
        tni[track_name_index] --> tfr[track_features_resolved] --> txp[track_xref_public]
        tfr --> cee[chart_entries_enriched]
        txp --> txpriv["track_xref_private · track_xref"] --> pe[plays_enriched]
    end

    subgraph L2["10–22 + 32: chart & feature marts, public"]
        direction LR
        chartexp["10 chartexp_*"] --> diff["13 diffusion_coverage → _first_seen → _tracks"]
        worldmap["11 worldmap_weekly → worldmap_no1_runs"]
        sim["12 similarity_country_tracks → similarity_pairs"]
        lon["14 longevity_runs → longevity_artists"]
        sea["15 seasonality_*"]
        fl["20 featurelab_*"]
        cs["21 countrysound_*"]
        ss["22 songsim_*"]
        mcp["32 mytaste_chart_profile"]
    end

    subgraph L3["30–41: personal marts, private"]
        direction LR
        ml["30 mylistening_plays"] --> mh["31 myhabits_plays"]
        ml --> mt["32 mytaste_plays"]
        lt["40 livetop_*"]
        pl["41 playlists_entries → playlists_summary"]
    end

    L0 --> L1
    L0 --> L2
    L0 --> L3
    tfr -. "features for chart ids" .-> cs & mcp
    pe -.-> mt
    txpriv -.-> pl
```

Solid arrows: a layer reads the base tables. Dotted arrows: marts that read the resolution layer
(`track_features_resolved` maps any public track id to a row with audio features; `track_xref` does the
same for private history / API ids). Arrows inside a box are reads within that feature, which is why
e.g. `13_diffusion__tracks` sorts after `13_diffusion__first_seen` and after `10_chartexp__track_summary`.

Every mart must also build on an **empty** database (tests and `explore-spotify init` do exactly that), and
should take well under ~30 s on the full charts data because `build` re-runs all of them.

## Where things live

| Layer | Code |
|---|---|
| Settings (`.env`, `EXPLORE_SPOTIFY_*`) | `src/explore_spotify/config.py` |
| Connections, schema/mart runner, registry helpers | `src/explore_spotify/db.py` |
| CLI (sub-commands auto-discovered) | `src/explore_spotify/cli.py`, `commands/`, `ingest/` |
| Track resolution coverage report | `src/explore_spotify/resolve.py` |
| Analytics (pure `f(con, ...) -> DataFrame`) | `src/explore_spotify/analytics/` |
| Streamlit app | `src/explore_spotify/app/Home.py`, `app/pages/NN_*.py`, `app/common.py` |
| Plotly theme and palettes | `src/explore_spotify/viz/theme.py` |
| Site export + verify | `src/explore_spotify/export.py`, `commands/export.py` |
| Static site (no build step) | `site/` (see [site/README.md](../site/README.md)) |
| Data dictionary generator | `src/explore_spotify/docs_gen.py`, `commands/docs.py` |
