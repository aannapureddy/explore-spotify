// World map: the #1 Top 200 track in every country for a chosen ISO week.
import * as Plot from "plot";
import { query } from "../db.js";
import { getWorld, ISO3_TO_NUMERIC } from "../geo.js";
import {
  CATEGORICAL, OTHER, cssVar, debounce, errorBox, fmtInt, fmtPct, h, loading, plotBase, renderInto, table, widthOf,
} from "../ui.js";

const MAX_HUES = 3; // maps with a categorical hue: at most 3 hues, the rest fold into "Other"

let dataPromise;
function loadData() {
  dataPromise ??= Promise.all([
    query(`
      SELECT strftime(w.week, '%Y-%m-%d') AS week, w.iso_week, w.country, w.iso3, w.country_name, w.days,
             w.total_streams, w.top_track_id, w.top_track_name, w.top_track_artist, w.top_track_streams,
             w.top_track_share, w.top_track_days_at_1, w.top_artist_name, w.local_share, c.lat, c.lon
      FROM worldmap_weekly w LEFT JOIN countries c ON c.iso2 = w.country
      ORDER BY week, country`),
    getWorld(),
  ]).then(([rows, world]) => {
    const byWeek = new Map();
    for (const r of rows) {
      if (!byWeek.has(r.week)) byWeek.set(r.week, []);
      byWeek.get(r.week).push(r);
    }
    const weeks = [...byWeek.keys()];
    // Default: the latest week in which ~all countries have a complete 7-day chart (the source thins out
    // and has partial weeks at the end).
    const most = Math.max(...weeks.map((w) => byWeek.get(w).length));
    let def = weeks.length - 1;
    for (let i = weeks.length - 1; i >= 0; i--) {
      const rows = byWeek.get(weeks[i]);
      if (rows.filter((r) => r.days === 7).length >= 0.9 * most) { def = i; break; }
    }
    return { byWeek, weeks, world, defaultIndex: def };
  });
  return dataPromise;
}

function trackLabel(r) {
  return `${r.top_track_name} — ${r.top_track_artist ?? "?"}`;
}

/** Per-week colour assignment: the 3 tracks that are #1 in the most countries get a hue, the rest grey. */
function weekColours(rows) {
  const counts = new Map();
  for (const r of rows) {
    if (r.country === "global" || !r.top_track_id) continue;
    const c = counts.get(r.top_track_id) ?? { id: r.top_track_id, label: trackLabel(r), n: 0, streams: 0 };
    c.n += 1;
    c.streams += r.top_track_streams ?? 0;
    counts.set(r.top_track_id, c);
  }
  const ranked = [...counts.values()].sort((a, b) => b.n - a.n || b.streams - a.streams || (a.id < b.id ? -1 : 1));
  const colour = new Map(ranked.slice(0, MAX_HUES).map((c, i) => [c.id, CATEGORICAL[i]]));
  const others = ranked.slice(MAX_HUES);
  return {
    colourOf: (r) => (r ? colour.get(r.top_track_id) ?? OTHER : cssVar("--nodata")),
    legend: [
      ...ranked.slice(0, MAX_HUES).map((c, i) => ({ colour: CATEGORICAL[i], label: c.label, n: c.n })),
      ...(others.length ? [{ colour: OTHER, label: `${others.length} other #1 tracks`, n: others.reduce((s, c) => s + c.n, 0) }] : []),
      { colour: cssVar("--nodata"), label: "No chart data", n: null },
    ],
  };
}

function tipText(r) {
  return [
    r.country_name,
    `#1: ${trackLabel(r)}`,
    `${fmtPct(r.top_track_share)} of the week's Top 200 streams (${fmtInt(r.top_track_streams)})`,
    `${r.top_track_days_at_1 ?? 0} of ${r.days} chart days at #1`,
  ].join("\n");
}

function legendEl(items) {
  return h(
    "div",
    { class: "small", style: "display:flex;flex-wrap:wrap;gap:6px 16px;margin:4px 0 6px", "aria-label": "Legend" },
    items.map((it) =>
      h("span", { style: "display:inline-flex;align-items:center;gap:6px;min-width:0" },
        h("span", { style: `width:12px;height:12px;border-radius:3px;flex:none;background:${it.colour}` }),
        h("span", {}, it.label, it.n != null ? h("span", { class: "muted" }, ` · ${it.n} ${it.n === 1 ? "country" : "countries"}`) : null),
      ),
    ),
  );
}

function mapPlot(world, rows, colourOf, width) {
  const byNumeric = new Map();
  for (const r of rows) {
    const id = r.iso3 ? ISO3_TO_NUMERIC[r.iso3] : null;
    if (id) byNumeric.set(id, r);
  }
  const ids = new Set(world.map((f) => f.id));
  const charted = world.filter((f) => byNumeric.has(f.id));
  const dots = rows.filter((r) => r.iso3 && !ids.has(ISO3_TO_NUMERIC[r.iso3]) && r.lat != null);
  const bg = cssVar("--bg");
  return Plot.plot({
    ...plotBase(width),
    projection: { type: "equal-earth", domain: { type: "FeatureCollection", features: world } },
    marks: [
      Plot.geo(world, { fill: (f) => colourOf(byNumeric.get(f.id)), stroke: bg, strokeWidth: 0.6 }),
      Plot.tip(charted, Plot.pointer(Plot.centroid({ title: (f) => tipText(byNumeric.get(f.id)) }))),
      Plot.dot(dots, { x: "lon", y: "lat", r: 4.5, fill: (r) => colourOf(r), stroke: bg, strokeWidth: 1 }),
      Plot.tip(dots, Plot.pointer({ x: "lon", y: "lat", title: tipText })),
    ],
  });
}

export async function mount(root) {
  root.append(
    h("h1", {}, "#1 song by country"),
    h("p", { class: "lede" },
      "The most-streamed track of each ISO week on every country's Spotify Top 200 (2017–2021). ",
      "The three tracks that top the most countries in the chosen week get a colour; hover a country for details."),
  );
  const body = h("div", {}, loading("Loading weekly charts and world map…"));
  root.append(body);

  let data;
  try {
    data = await loadData();
  } catch (err) {
    body.replaceChildren(errorBox(err));
    return {};
  }
  if (!data.weeks.length) {
    body.replaceChildren(h("p", { class: "note" }, "No weekly chart data in this export."));
    return {};
  }

  let i = data.defaultIndex;
  const label = h("strong", { class: "mono" });
  const slider = h("input", { type: "range", min: 0, max: data.weeks.length - 1, step: 1, value: i, "aria-label": "Week" });
  const prev = h("button", { type: "button", "aria-label": "Previous week" }, "‹");
  const next = h("button", { type: "button", "aria-label": "Next week" }, "›");
  const globalLine = h("p", { class: "chart-sub" });
  const legend = h("div");
  const chart = h("div", { class: "chart" });
  const tableBox = h("div");

  body.replaceChildren(
    h("div", { class: "controls" },
      h("label", { class: "grow" }, h("span", {}, "Week ", label), h("div", { class: "slider-row" }, prev, slider, next))),
    globalLine,
    legend,
    chart,
    h("h2", {}, "All countries this week"),
    tableBox,
  );

  const drawTable = debounce((rows) => {
    const sorted = rows.filter((r) => r.country !== "global").sort((a, b) => b.total_streams - a.total_streams);
    renderInto(tableBox, () =>
      table(sorted, [
        { label: "Country", value: (r) => r.country_name },
        { label: "#1 track", render: (r) => h("div", {}, r.top_track_name, h("div", { class: "sub" }, r.top_track_artist ?? "")) },
        { label: "Share of streams", num: true, value: (r) => fmtPct(r.top_track_share) },
        { label: "Days at #1", num: true, value: (r) => `${r.top_track_days_at_1 ?? 0}/${r.days}` },
        { label: "Top 200 streams", num: true, value: (r) => fmtInt(r.total_streams) },
        { label: "Local share", num: true, value: (r) => fmtPct(r.local_share) },
      ], { tall: true }),
    );
  }, 120);

  function draw() {
    const week = data.weeks[i];
    const rows = data.byWeek.get(week);
    label.textContent = `${rows[0].iso_week} (from ${week})`;
    slider.value = i;
    prev.disabled = i === 0;
    next.disabled = i === data.weeks.length - 1;
    const g = rows.find((r) => r.country === "global");
    globalLine.textContent = g
      ? `Global #1 that week: ${trackLabel(g)} (${fmtInt(g.top_track_streams)} streams). ${rows.length - 1} countries charted.`
      : `No Global chart that week. ${rows.length} countries charted.`;
    const { colourOf, legend: items } = weekColours(rows);
    legend.replaceChildren(legendEl(items));
    renderInto(chart, () => mapPlot(data.world, rows, colourOf, widthOf(chart)));
    drawTable(rows);
  }

  let frame = 0;
  slider.addEventListener("input", () => {
    i = Number(slider.value);
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(draw);
  });
  prev.addEventListener("click", () => { i = Math.max(0, i - 1); draw(); });
  next.addEventListener("click", () => { i = Math.min(data.weeks.length - 1, i + 1); draw(); });
  draw();
  return { rerender: draw };
}
