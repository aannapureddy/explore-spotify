// DuckDB-WASM bootstrap: one in-browser database whose views read the exported Parquet over HTTP.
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
  const manifest = await getManifest();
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
  for (const d of manifest.datasets) {
    await db.registerFileURL(d.file, new URL(d.file, DATA_URL).href, duckdb.DuckDBDataProtocol.HTTP, false);
    await conn.query(`CREATE OR REPLACE VIEW "${d.name}" AS SELECT * FROM read_parquet('${d.file}')`);
  }
  return { db, conn, manifest, version: await db.getVersion() };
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
  const { conn } = await getDB();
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
  const { conn } = await getDB();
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
