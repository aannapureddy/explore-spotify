#!/usr/bin/env bash
# Export the public site data from your local database, attach it to the `site-data` GitHub Release
# (created on first use), and trigger the Pages deploy.
#
#   scripts/publish_site_data.sh            # uses EXPLORE_SPOTIFY_* settings / .env for the database
#
# Requires: gh (authenticated with push access), a database built with the public loaders
# (`explore-spotify ingest tracks`, `explore-spotify ingest charts PATH`, `explore-spotify build`).
set -euo pipefail

OUT="$(mktemp -d)/site-data"
uv run explore-spotify export site --out "$OUT"
uv run explore-spotify export verify-site "$OUT"

if ! gh release view site-data >/dev/null 2>&1; then
  gh release create site-data --title "Site data" --notes \
    "Aggregated, public-only Parquet for the DuckDB-WASM site, produced by \`explore-spotify export site\`. Sources: Spotify Charts (Kaggle, dhruvildave, ODbL) and the Spotify Tracks Dataset (Hugging Face, maharshipandya). Refreshed by scripts/publish_site_data.sh."
fi
gh release upload site-data "$OUT"/* --clobber
gh workflow run pages.yml
echo "Uploaded $(ls "$OUT" | wc -l | tr -d ' ') files; Pages deploy triggered."
