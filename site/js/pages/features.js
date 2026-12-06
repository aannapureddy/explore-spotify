// Audio feature explorer: genre fingerprints (heatmap + one-genre bars) and a scatter of a track sample.
import * as Plot from "plot";
import { query } from "../db.js";
import {
  CATEGORICAL, OTHER, cssVar, errorBox, fmtNum, h, loading, plotBase, renderInto, select, sequentialInterpolator,
  widthOf,
} from "../ui.js";

// 0-1 features shared by the fingerprint heatmap and the bars.
const UNIT = [
  ["danceability", "Danceability"], ["energy", "Energy"], ["valence", "Valence"],
  ["acousticness", "Acousticness"], ["instrumentalness", "Instrumentalness"], ["speechiness", "Speechiness"],
  ["liveness", "Liveness"], ["share_major", "Major key share"], ["share_explicit", "Explicit share"],
];
const SCATTER = [
  ["danceability", "Danceability"], ["energy", "Energy"], ["valence", "Valence"], ["acousticness", "Acousticness"],
  ["instrumentalness", "Instrumentalness"], ["speechiness", "Speechiness"], ["liveness", "Liveness"],
  ["loudness", "Loudness (dB)"], ["tempo", "Tempo (BPM)"], ["popularity", "Popularity"], ["duration_min", "Duration (min)"],
];
const label = Object.fromEntries([...UNIT, ...SCATTER]);

let dataPromise;
function loadData() {
  dataPromise ??= Promise.all([
    query("SELECT * FROM genre_fingerprint ORDER BY genre"),
    query(`SELECT track_id, name, artist, genre, ${SCATTER.map(([k]) => k).join(", ")} FROM feature_tracks`),
  ]).then(([genres, tracks]) => ({ genres, tracks }));
  return dataPromise;
}

function pearson(rows, x, y) {
  let n = 0, sx = 0, sy = 0, sxx = 0, syy = 0, sxy = 0;
  for (const r of rows) {
    const a = r[x], b = r[y];
    if (a == null || b == null) continue;
    n++; sx += a; sy += b; sxx += a * a; syy += b * b; sxy += a * b;
  }
  const cov = sxy - (sx * sy) / n;
  const den = Math.sqrt((sxx - (sx * sx) / n) * (syy - (sy * sy) / n));
  return n > 2 && den > 0 ? cov / den : null;
}

function heatmap(genres, state, width) {
  const sorted = [...genres].sort((a, b) => b[state.sortBy] - a[state.sortBy] || (a.genre < b.genre ? -1 : 1));
  const shown = state.show === "top" ? sorted.slice(0, 30) : state.show === "bottom" ? sorted.slice(-30) : sorted;
  const cells = shown.flatMap((g) => UNIT.map(([k]) => ({ genre: g.genre, feature: k, value: g[k], n: g.n_tracks })));
  return Plot.plot({
    ...plotBase(width),
    height: shown.length * 17 + 110,
    marginLeft: Math.min(150, Math.max(90, width * 0.28)),
    marginTop: 96,
    padding: 0.04,
    x: { domain: UNIT.map(([k]) => k), axis: "top", tickRotate: -40, tickFormat: (k) => label[k], label: null },
    y: { domain: shown.map((g) => g.genre), label: null, tickSize: 0 },
    color: { type: "linear", domain: [0, 1], interpolate: sequentialInterpolator(), legend: true, label: "Genre mean (0–1)" },
    marks: [
      Plot.cell(cells, { x: "feature", y: "genre", fill: "value", inset: 0.5 }),
      // Cells are wide: let the pointer reach a cell's centre from anywhere inside it.
      Plot.tip(cells, Plot.pointer({
        x: "feature", y: "genre", maxRadius: Math.max(40, width / UNIT.length),
        title: (d) => `${d.genre}\n${label[d.feature]}: ${fmtNum(d.value, 3)}\n${fmtNum(d.n)} tracks`,
      })),
    ],
  });
}

function genreBars(genres, genre, width) {
  const g = genres.find((x) => x.genre === genre);
  const mean = Object.fromEntries(UNIT.map(([k]) => [k, genres.reduce((s, x) => s + x[k], 0) / genres.length]));
  const rows = UNIT.map(([k]) => ({ feature: k, value: g[k], mean: mean[k] }));
  return Plot.plot({
    ...plotBase(width),
    height: UNIT.length * 30 + 50,
    marginLeft: 130,
    marginTop: 12,
    x: { domain: [0, 1], grid: true, label: null },
    y: { domain: UNIT.map(([k]) => k), tickFormat: (k) => label[k], label: null },
    marks: [
      Plot.barX(rows, { x: "value", y: "feature", fill: CATEGORICAL[0], insetTop: 4, insetBottom: 4 }),
      Plot.tickX(rows, { x: "mean", y: "feature", stroke: cssVar("--ink"), strokeWidth: 2 }),
      Plot.tip(rows, Plot.pointerY({
        x: "value", y: "feature",
        title: (d) => `${label[d.feature]}\n${genre}: ${fmtNum(d.value, 3)}\nAll genres: ${fmtNum(d.mean, 3)}`,
      })),
    ],
  });
}

function scatter(tracks, state, width) {
  const hi = state.highlight;
  const base = hi ? tracks.filter((t) => t.genre !== hi) : tracks;
  const top = hi ? tracks.filter((t) => t.genre === hi) : [];
  const x = state.x;
  const y = state.y;
  return Plot.plot({
    ...plotBase(width),
    height: Math.min(560, Math.max(320, Math.round(width * 0.62))),
    marginLeft: 48,
    marginTop: 28,
    grid: true,
    x: { label: label[x], nice: true },
    y: { label: label[y], nice: true },
    color: hi ? { domain: [hi, "Other genres"], range: [CATEGORICAL[0], OTHER], legend: true } : undefined,
    marks: [
      Plot.dot(base, { x, y, r: 1.6, fill: hi ? () => "Other genres" : CATEGORICAL[0], fillOpacity: hi ? 0.25 : 0.35 }),
      Plot.dot(top, { x, y, r: 2.4, fill: () => hi, fillOpacity: 0.85 }),
      Plot.tip(tracks, Plot.pointer({
        x, y,
        title: (t) => `${t.name} — ${t.artist}\n${t.genre}\n${label[x]}: ${fmtNum(t[x], 2)}\n${label[y]}: ${fmtNum(t[y], 2)}`,
      })),
    ],
  });
}

export async function mount(root) {
  root.append(
    h("h1", {}, "Audio features"),
    h("p", { class: "lede" },
      "Spotify's audio features for ~114 genres, from the Hugging Face tracks dataset. ",
      "The scatter shows a fixed sample of ~15k tracks (about 130 per genre)."),
  );
  const body = h("div", {}, loading("Loading genre fingerprints and track sample…"));
  root.append(body);
  let data;
  try {
    data = await loadData();
  } catch (err) {
    body.replaceChildren(errorBox(err));
    return {};
  }
  if (!data.genres.length) {
    body.replaceChildren(h("p", { class: "note" }, "No audio-feature data in this export."));
    return {};
  }

  const genreNames = data.genres.map((g) => g.genre);
  const state = {
    sortBy: "danceability", show: "top", genre: genreNames.includes("k-pop") ? "k-pop" : genreNames[0],
    x: "energy", y: "valence", highlight: "",
  };
  const heat = h("div", { class: "chart" });
  const bars = h("div", { class: "chart" });
  const scat = h("div", { class: "chart" });
  const scatSub = h("p", { class: "chart-sub" });

  const heatControls = h("div", { class: "controls" },
    h("label", {}, "Sort genres by", select(UNIT, state.sortBy, (v) => { state.sortBy = v; drawHeat(); }, { "aria-label": "Sort genres by" })),
    h("label", {}, "Show", select([["top", "Top 30"], ["bottom", "Bottom 30"], ["all", `All ${genreNames.length}`]], state.show, (v) => { state.show = v; drawHeat(); }, { "aria-label": "Show" })),
  );
  const barControls = h("div", { class: "controls" },
    h("label", {}, "Genre", select(genreNames.map((g) => [g, g]), state.genre, (v) => { state.genre = v; drawBars(); }, { "aria-label": "Genre" })),
  );
  const scatControls = h("div", { class: "controls" },
    h("label", {}, "X axis", select(SCATTER, state.x, (v) => { state.x = v; drawScatter(); }, { "aria-label": "X axis" })),
    h("label", {}, "Y axis", select(SCATTER, state.y, (v) => { state.y = v; drawScatter(); }, { "aria-label": "Y axis" })),
    h("label", {}, "Highlight genre", select([["", "(none)"], ...genreNames.map((g) => [g, g])], state.highlight, (v) => { state.highlight = v; drawScatter(); }, { "aria-label": "Highlight genre" })),
  );

  body.replaceChildren(
    h("div", { class: "chart-title" }, "Genre fingerprints"),
    h("p", { class: "chart-sub" }, "Mean of each 0–1 audio feature per genre; darker = higher. Hover a cell for the value."),
    heatControls,
    heat,
    h("div", { class: "chart-title" }, "One genre against the rest"),
    h("p", { class: "chart-sub" }, "Bars: the genre's mean. Ticks: the mean over all genres."),
    barControls,
    bars,
    h("div", { class: "chart-title" }, "Track sample"),
    scatSub,
    scatControls,
    scat,
  );

  function drawHeat() { renderInto(heat, () => heatmap(data.genres, state, widthOf(heat))); }
  function drawBars() { renderInto(bars, () => genreBars(data.genres, state.genre, widthOf(bars))); }
  function drawScatter() {
    const r = pearson(data.tracks, state.x, state.y);
    scatSub.textContent = `${data.tracks.length.toLocaleString("en-US")} tracks. Pearson r = ${r == null ? "–" : r.toFixed(2)}.`;
    renderInto(scat, () => scatter(data.tracks, state, widthOf(scat)));
  }
  const drawAll = () => { drawHeat(); drawBars(); drawScatter(); };
  drawAll();
  return { rerender: drawAll };
}
