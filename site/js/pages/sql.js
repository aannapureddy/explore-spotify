// SQL playground: run any DuckDB SQL against the exported datasets, in the browser.
import { getDB, getManifest, queryLimited } from "../db.js";
import { errorBox, h, isoDate, loading } from "../ui.js";

const LIMIT = 500;

export const EXAMPLES = [
  ["Most #1 country-weeks", `-- Tracks that were the weekly #1 in the most (country, week) pairs
SELECT top_track_name, top_track_artist, count(*) AS country_weeks
FROM worldmap_weekly
WHERE country <> 'global'
GROUP BY top_track_name, top_track_artist
ORDER BY country_weeks DESC
LIMIT 20;`],
  ["Longest Global #1 runs", `-- Days at #1 on the Global Top 200
SELECT t.name, t.artists, count(*) AS days_at_1,
       min(g.chart_date) AS first_day, max(g.chart_date) AS last_day
FROM chart_global_daily g
JOIN chart_tracks t USING (track_id)
WHERE g.position = 1
GROUP BY t.name, t.artists
ORDER BY days_at_1 DESC
LIMIT 15;`],
  ["Most widespread Top 10 hits", `-- Tracks that reached the daily Top 10 in the most countries
SELECT t.name, t.artists, count(DISTINCT d.country) AS n_countries
FROM chart_daily_top10 d
JOIN chart_tracks t USING (track_id)
WHERE d.country <> 'global'
GROUP BY t.name, t.artists
ORDER BY n_countries DESC
LIMIT 20;`],
  ["Countries like Germany", `-- Countries whose 2021 Top 200 streams look most like Germany's (cosine)
SELECT c.name, s.n_shared, round(s.jaccard, 3) AS jaccard, round(s.cosine, 3) AS cosine
FROM country_similarity s
JOIN countries c ON c.iso2 = s.country_b
WHERE s.year = '2021' AND s.country_a = 'de'
ORDER BY s.cosine DESC
LIMIT 15;`],
  ["Happiest genres", `-- Genres by mean valence (musical positiveness)
SELECT genre, n_tracks, round(valence, 3) AS valence, round(energy, 3) AS energy,
       round(danceability, 3) AS danceability
FROM genre_fingerprint
ORDER BY valence DESC
LIMIT 15;`],
  ["Local share by region", `-- Share of streams from tracks not on the Global chart, by region and year
SELECT region, year(week) AS yr, round(avg(local_share), 3) AS avg_local_share
FROM worldmap_weekly
WHERE local_share IS NOT NULL
GROUP BY region, yr
ORDER BY region, yr;`],
  ["Summarize a table", "SUMMARIZE feature_tracks;"],
];

function cell(v) {
  if (v == null) return h("span", { class: "muted" }, "NULL");
  if (v instanceof Date) return isoDate(v);
  if (typeof v === "number") return Number.isInteger(v) ? String(v) : String(Math.round(v * 1e6) / 1e6);
  if (typeof v === "object") {
    const plain = typeof v.toJSON === "function" ? v.toJSON() : v;
    return JSON.stringify(plain, (_, x) => (typeof x === "bigint" ? Number(x) : x));
  }
  return String(v);
}

function resultTable({ columns, rows }) {
  const numeric = columns.map((_, c) => rows.length > 0 && rows.every((r) => r[c] == null || typeof r[c] === "number"));
  return h("div", { class: "table-wrap tall" },
    h("table", {},
      h("thead", {}, h("tr", {}, columns.map((col, c) => h("th", { class: numeric[c] ? "num" : null, title: col.type }, col.name)))),
      h("tbody", {}, rows.map((r) => h("tr", {}, r.map((v, c) => h("td", { class: numeric[c] ? "num" : null }, cell(v)))))),
    ),
  );
}

function schemaList(manifest, onPick) {
  return h("div", { class: "schema" },
    manifest.datasets.map((d) =>
      h("details", {},
        h("summary", {}, d.name, h("span", { class: "rows" }, ` · ${d.rows.toLocaleString("en-US")} rows`)),
        h("div", { class: "desc" }, d.description),
        h("ul", {}, d.columns.map((c) => h("li", {}, h("span", {}, c.name), h("span", {}, c.type.toLowerCase())))),
        h("button", { type: "button", class: "linkish small", style: "margin:4px 0 0 12px", onclick: () => onPick(d.name) }, `Preview ${d.name}`),
      ),
    ),
  );
}

export async function mount(root) {
  root.append(
    h("h1", {}, "SQL playground"),
    h("p", { class: "lede" },
      "Every exported dataset is a DuckDB view over a Parquet file. Queries run entirely in your browser; ",
      `results show the first ${LIMIT} rows. Ctrl/⌘ + Enter runs the query.`),
  );
  const manifest = await getManifest();
  const editor = h("textarea", { class: "sql", spellcheck: "false", "aria-label": "SQL query", value: EXAMPLES[0][1] });
  const runBtn = h("button", { type: "button", class: "primary" }, "Run");
  const info = h("span", { class: "muted small", role: "status" });
  const out = h("div");

  async function run() {
    const sql = editor.value.trim();
    if (!sql) return;
    runBtn.disabled = true;
    info.textContent = "";
    out.replaceChildren(loading("Running…"));
    const t0 = performance.now();
    try {
      await getDB();
      const res = await queryLimited(sql, LIMIT);
      const ms = Math.round(performance.now() - t0);
      info.textContent = res.columns.length
        ? `${res.rows.length.toLocaleString("en-US")}${res.truncated ? "+" : ""} rows · ${ms} ms${res.truncated ? ` · showing the first ${LIMIT}` : ""}`
        : `OK · ${ms} ms`;
      out.replaceChildren(res.columns.length ? resultTable(res) : h("p", { class: "note" }, "Statement ran; no result set."));
    } catch (err) {
      info.textContent = "";
      out.replaceChildren(errorBox(err));
    } finally {
      runBtn.disabled = false;
    }
  }

  runBtn.addEventListener("click", run);
  editor.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      run();
    }
  });
  const setQuery = (sql) => { editor.value = sql; run(); };

  root.append(
    h("div", { class: "sql-layout" },
      h("aside", {}, h("div", { class: "chart-title" }, "Tables"), schemaList(manifest, (name) => setQuery(`SELECT * FROM ${name} LIMIT 100;`))),
      h("section", {},
        h("div", { class: "chart-title" }, "Examples"),
        h("div", { class: "examples" }, EXAMPLES.map(([name, sql]) => h("button", { type: "button", onclick: () => setQuery(sql) }, name))),
        editor,
        h("div", { class: "run-row" }, runBtn, info),
        out,
      ),
    ),
  );
  run();
  return {};
}
