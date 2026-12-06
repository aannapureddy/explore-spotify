// DuckDB-WASM bootstrap: one in-browser database; datasets are fetched and registered on first use.
import * as duckdb from "duckdb";

// Relative to the page, so the site works under any sub-path (e.g. /explore-spotify/ on GitHub Pages).
export const DATA_URL = new URL("data/", document.baseURI);

let manifestPromise;
let dbPromise;

export function getManifest() {
  manifestPromise ??= fetch(new URL("manifest.json", DATA_URL)).then((r) => {
    if (!r.ok) throw new Error(`data/manifest.json: HTTP ${r.status}. Build the data with: explore-spotify export site --out site/data`);
    return r.json();
  });
  return manifestPromise;
}

export function getDB() {
  dbPromise ??= init();
  return dbPromise;
}

async function init() {
  const bundle = await duckdb.selectBundle(duckdb.getJsDelivrBundles());
  // Workers must be same-origin: wrap the CDN worker script in a tiny blob that imports it.
  const workerUrl = URL.createObjectURL(
    new Blob([`importScripts(${JSON.stringify(bundle.mainWorker)});`], { type: "text/javascript" }),
  );
  const worker = new Worker(workerUrl);
  const db = new duckdb.AsyncDuckDB(new duckdb.VoidLogger(), worker);
  await db.instantiate(bundle.mainModule, bundle.pthreadWorker);
  URL.revokeObjectURL(workerUrl);
  await db.open({ query: { castBigIntToDouble: true, castDecimalToDouble: true } });
  const conn = await db.connect();
  const manifest = await getManifest();
  return { db, conn, manifest, version: await db.getVersion() };
}

// Datasets are loaded lazily, the first time a query mentions them. Each file is fetched whole (in
// parallel, through the browser's HTTP cache) and registered as an in-memory buffer: for files this
// small that is ~10x faster than DuckDB's sequential HTTP range requests, and a page only pays for the
// datasets it actually reads (the map needs 0.5 MB of the 10 MB).
const loaded = new Map(); // dataset name -> Promise<void>

function load(d) {
  if (!loaded.has(d.name)) {
    const p = (async () => {
      const r = await fetch(new URL(d.file, DATA_URL));
      if (!r.ok) throw new Error(`data/${d.file}: HTTP ${r.status}`);
      const buf = new Uint8Array(await r.arrayBuffer());
      const { db, conn } = await getDB();
      await db.registerFileBuffer(d.file, buf);
      await conn.query(`CREATE OR REPLACE VIEW "${d.name}" AS SELECT * FROM read_parquet('${d.file}')`);
    })();
    p.catch(() => loaded.delete(d.name)); // allow a retry after a network error
    loaded.set(d.name, p);
  }
  return loaded.get(d.name);
}

// Catalog queries (SHOW TABLES, information_schema, duckdb_tables(), ...) should see every dataset.
const CATALOG = /\b(show|describe|summarize|information_schema|duckdb_\w+|pg_catalog)\b/i;

/** Make sure every dataset referenced in `sql` is registered (all of them for catalog queries). */
export async function ensureFor(sql) {
  const manifest = await getManifest();
  const all = CATALOG.test(sql);
  const needed = manifest.datasets.filter((d) => all || new RegExp(`\\b${d.name}\\b`, "i").test(sql));
  await Promise.all(needed.map(load));
}

// Arrow type ids (apache-arrow `Type` enum).
const DATE = 8;
const TIMESTAMP = 10;

function converter(type) {
  if (type.typeId === DATE || type.typeId === TIMESTAMP) {
    return (v) => (v == null ? null : v instanceof Date ? v : new Date(Number(v)));
  }
  return (v) => (typeof v === "bigint" ? Number(v) : v);
}

/** Convert an Arrow table to plain row objects (numbers, Dates, strings). */
export function toRows(table) {
  const fields = table.schema.fields;
  const cols = fields.map((_, i) => table.getChildAt(i));
  const conv = fields.map((f) => converter(f.type));
  const out = new Array(table.numRows);
  for (let r = 0; r < table.numRows; r++) {
    const o = {};
    for (let c = 0; c < fields.length; c++) o[fields[c].name] = conv[c](cols[c].get(r));
    out[r] = o;
  }
  return out;
}

/** Run a query (optionally with `?` parameters) and return plain rows. */
export async function query(sql, params = []) {
  const [{ conn }] = await Promise.all([getDB(), ensureFor(sql)]);
  if (!params.length) return toRows(await conn.query(sql));
  const stmt = await conn.prepare(sql);
  try {
    return toRows(await stmt.query(...params));
  } finally {
    await stmt.close();
  }
}

/**
 * Stream a free-form statement and keep at most `limit` rows (SQL playground).
 * Returns { columns: [{name, type}], rows, truncated }.
 */
export async function queryLimited(sql, limit) {
  const [{ conn }] = await Promise.all([getDB(), ensureFor(sql)]);
  const reader = await conn.send(sql);
  const rows = [];
  let columns = null;
  let truncated = false;
  for await (const batch of reader) {
    columns ??= batch.schema.fields.map((f) => ({ name: f.name, type: String(f.type), conv: converter(f.type) }));
    const cols = batch.schema.fields.map((_, i) => batch.getChildAt(i));
    for (let r = 0; r < batch.numRows; r++) {
      if (rows.length >= limit) { truncated = true; break; }
      rows.push(cols.map((col, c) => columns[c].conv(col.get(r))));
    }
    if (truncated) break;
  }
  if (truncated) {
    try { await conn.cancelSent(); } catch { /* already finished */ }
  }
  if (!columns && reader.schema) {
    columns = reader.schema.fields.map((f) => ({ name: f.name, type: String(f.type), conv: converter(f.type) }));
  }
  return { columns: columns ?? [], rows, truncated };
}
