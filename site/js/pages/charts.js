// Chart explorer: search a track, see its daily chart position over time, and browse weekly Top 10s.
import * as Plot from "plot";
import { query } from "../db.js";
import {
  CATEGORICAL, cssVar, debounce, errorBox, fmtInt, fmtNum, h, isoDate, kpis, loading, plotBase, renderInto,
  select, table, widthOf,
} from "../ui.js";

const WINDOW = [new Date("2017-01-01"), new Date("2021-12-31")];
const fold = (s) => s.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();

let countriesPromise;
function loadCountries() {
  countriesPromise ??= query(
    "SELECT iso2, name FROM countries ORDER BY iso2 <> 'global', name",
  );
  return countriesPromise;
}

async function searchTracks(text) {
  const tokens = fold(text).split(/\s+/).filter(Boolean).slice(0, 6);
  const where = tokens.length
    ? `WHERE ${tokens.map(() => "contains(lower(strip_accents(name || ' ' || coalesce(artists, ''))), ?)").join(" AND ")}`
    : "";
  return query(
    `SELECT track_id, name, artists, peak_position, global_peak, days_on_chart, countries, streams_total,
            strftime(first_date, '%Y-%m-%d') AS first_date, strftime(last_date, '%Y-%m-%d') AS last_date
     FROM chart_tracks ${where}
     ORDER BY streams_total DESC, track_id LIMIT 25`,
    tokens,
  );
}

async function positions(trackId, country, countryName) {
  const rows = await query(
    `SELECT chart_date, position, 'Global Top 200' AS series FROM chart_global_daily WHERE track_id = ?
     UNION ALL
     SELECT chart_date, position, ? AS series FROM chart_daily_top10 WHERE track_id = ? AND country = ?
     ORDER BY series, chart_date`,
    [trackId, `${countryName} daily Top 10`, trackId, country === "global" ? "-" : country],
  );
  // Break lines where the track was off the chart (gap of more than one day).
  let seg = 0;
  let prev = null;
  for (const r of rows) {
    if (!prev || prev.series !== r.series || r.chart_date - prev.chart_date > 86_400_000 * 1.5) seg += 1;
    r.seg = seg;
    prev = r;
  }
  return rows;
}

function rankPlot(rows, width) {
  const series = [...new Set(rows.map((r) => r.series))];
  const hasGlobal = series.includes("Global Top 200");
  const line = rows.filter((r) => r.series === "Global Top 200");
  const dots = rows.filter((r) => r.series !== "Global Top 200");
  return Plot.plot({
    ...plotBase(width),
    height: 320,
    marginLeft: 44,
    marginTop: 28,
    x: { type: "utc", domain: WINDOW, label: null },
    y: {
      domain: [1, hasGlobal ? 200 : 10], reverse: true, label: "Position (#1 at top)", grid: true,
      ticks: hasGlobal ? [1, 25, 50, 100, 150, 200] : [1, 3, 5, 7, 10],
    },
    color: {
      domain: series,
      range: series.map((s) => (s === "Global Top 200" ? CATEGORICAL[0] : CATEGORICAL[1])),
      legend: series.length > 1,
    },
    marks: [
      Plot.line(line, { x: "chart_date", y: "position", z: "seg", stroke: "series", strokeWidth: 2 }),
      // Isolated single days would be invisible as a line, so draw them as small dots too.
      Plot.dot(line.filter((r, i, a) => (a[i - 1]?.seg !== r.seg) && (a[i + 1]?.seg !== r.seg)), {
        x: "chart_date", y: "position", fill: "series", r: 1.5,
      }),
      Plot.dot(dots, { x: "chart_date", y: "position", fill: "series", r: 2.5 }),
      Plot.ruleX(rows, Plot.pointerX({ x: "chart_date", stroke: cssVar("--axis") })),
      Plot.tip(rows, Plot.pointerX({
        x: "chart_date", y: "position",
        title: (r) => `${r.series}\n${isoDate(r.chart_date)}: #${r.position}`,
      })),
    ],
  });
}

export async function mount(root) {
  root.append(
    h("h1", {}, "Chart explorer"),
    h("p", { class: "lede" },
      "Search any track that charted on a Spotify Top 200 (2017–2021) and see its daily position. ",
      "The Global chart is shown in full; for other countries the export keeps the daily Top 10."),
  );
  const body = h("div", {}, loading("Loading countries…"));
  root.append(body);

  let countries;
  try {
    countries = await loadCountries();
  } catch (err) {
    body.replaceChildren(errorBox(err));
    return {};
  }
  const nameOf = new Map(countries.map((c) => [c.iso2, c.name]));

  const state = { track: null, country: "global", week: null, positions: null };
  const search = h("input", { type: "search", placeholder: "Song or artist, e.g. blinding lights", "aria-label": "Search tracks", autocomplete: "off" });
  const results = h("div", { class: "results", role: "listbox", "aria-label": "Search results" });
  const countrySel = select(countries.map((c) => [c.iso2, c.name]), state.country, (v) => {
    state.country = v;
    state.week = null;
    drawTrack();
    drawWeekly();
  }, { "aria-label": "Country" });
  const trackBox = h("div");
  const weeklyControls = h("div", { class: "controls" });
  const weeklyBox = h("div");

  body.replaceChildren(
    h("div", { class: "controls" },
      h("label", { class: "grow" }, "Find a track", search),
      h("label", {}, "Country", countrySel)),
    results,
    trackBox,
    h("h2", {}, "Weekly Top 10"),
    h("p", { class: "chart-sub" }, "Ranked by average daily position over the week (a day off the chart counts as #201). Click a track to plot it."),
    weeklyControls,
    weeklyBox,
  );

  async function runSearch() {
    const text = search.value;
    try {
      const rows = await searchTracks(text);
      if (text !== search.value) return; // a newer search is running
      results.replaceChildren(
        ...(rows.length ? rows.map((r) =>
          h("button", {
            type: "button", class: "result", role: "option", dataset: { id: r.track_id }, "aria-selected": String(state.track?.track_id === r.track_id),
            onclick: () => selectTrack(r),
          },
          h("span", { class: "t" }, h("strong", {}, r.name), h("span", { class: "muted" }, ` — ${r.artists ?? ""}`)),
          h("span", { class: "meta" }, `peak #${r.peak_position} · ${fmtInt(r.streams_total)} streams`)),
        ) : [h("p", { class: "muted small" }, "No tracks match.")]),
      );
      if (!state.track && rows.length) selectTrack(rows[0]);
    } catch (err) {
      results.replaceChildren(errorBox(err));
    }
  }

  function selectTrack(row) {
    state.track = row;
    state.positions = null;
    for (const b of results.querySelectorAll(".result")) {
      b.setAttribute("aria-selected", String(b.dataset.id === row.track_id));
    }
    drawTrack();
  }

  async function selectTrackById(trackId) {
    const [row] = await query(
      `SELECT track_id, name, artists, peak_position, global_peak, days_on_chart, countries, streams_total,
              strftime(first_date, '%Y-%m-%d') AS first_date, strftime(last_date, '%Y-%m-%d') AS last_date
       FROM chart_tracks WHERE track_id = ?`, [trackId]);
    if (row) {
      selectTrack(row);
      trackBox.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }

  let trackToken = 0;
  async function drawTrack() {
    const t = state.track;
    if (!t) return;
    const token = ++trackToken;
    const chart = h("div", { class: "chart" }, loading("Loading positions…"));
    trackBox.replaceChildren(
      h("div", { class: "chart-title" }, `${t.name}`, h("span", { class: "muted" }, ` — ${t.artists ?? ""}`)),
      kpis([
        ["Best position (any country)", `#${t.peak_position}`],
        ["Best Global position", t.global_peak ? `#${t.global_peak}` : "–"],
        ["Days on a Top 200", fmtNum(t.days_on_chart)],
        ["Countries", fmtNum(t.countries)],
        ["Streams while charting", fmtInt(t.streams_total)],
        ["Charted", `${t.first_date} → ${t.last_date}`],
      ]),
      chart,
    );
    try {
      const key = `${t.track_id}|${state.country}`;
      if (state.positions?.key !== key) {
        state.positions = { key, rows: await positions(t.track_id, state.country, nameOf.get(state.country)) };
      }
      if (token !== trackToken) return;
      const rows = state.positions.rows;
      if (!rows.length) {
        chart.replaceChildren(h("p", { class: "note" },
          `Not on the Global Top 200${state.country === "global" ? "" : ` or the ${nameOf.get(state.country)} daily Top 10`}. Pick another country to see where it charted.`));
        return;
      }
      renderInto(chart, () => rankPlot(rows, widthOf(chart)));
    } catch (err) {
      if (token === trackToken) chart.replaceChildren(errorBox(err));
    }
  }

  let weeklyToken = 0;
  async function drawWeekly() {
    const token = ++weeklyToken;
    weeklyBox.replaceChildren(loading("Loading weekly chart…"));
    try {
      const weekRows = await query(
        `SELECT strftime(week, '%Y-%m-%d') AS w, max(days_on) AS full_days
         FROM chart_weekly_top10 WHERE country = ? GROUP BY week ORDER BY w DESC`,
        [state.country],
      );
      const weeks = weekRows.map((r) => r.w);
      if (token !== weeklyToken) return;
      if (!weeks.length) {
        weeklyControls.replaceChildren();
        weeklyBox.replaceChildren(h("p", { class: "note" }, "No weekly chart for this country."));
        return;
      }
      // Default to the latest complete week (the source's last weeks are partial).
      if (!weeks.includes(state.week)) state.week = (weekRows.find((r) => r.full_days === 7) ?? weekRows[0]).w;
      weeklyControls.replaceChildren(
        h("label", {}, "Week starting", select(weeks.map((w) => [w, w]), state.week, (v) => { state.week = v; drawWeekly(); }, { "aria-label": "Week" })),
      );
      const rows = await query(
        `SELECT w.weekly_rank, w.track_id, coalesce(t.name, w.track_id) AS name, t.artists, w.days_on,
                w.best_position, w.avg_position, w.streams
         FROM chart_weekly_top10 w LEFT JOIN chart_tracks t USING (track_id)
         WHERE w.country = ? AND w.week = CAST(? AS DATE)
         ORDER BY w.weekly_rank`,
        [state.country, state.week],
      );
      if (token !== weeklyToken) return;
      weeklyBox.replaceChildren(table(rows, [
        { label: "#", num: true, value: (r) => r.weekly_rank },
        { label: "Track", render: (r) => h("div", {}, h("button", { type: "button", class: "linkish", onclick: () => selectTrackById(r.track_id) }, r.name), h("div", { class: "sub" }, r.artists ?? "")) },
        { label: "Days on", num: true, value: (r) => `${r.days_on}/7` },
        { label: "Best", num: true, value: (r) => `#${r.best_position}` },
        { label: "Avg position", num: true, value: (r) => fmtNum(r.avg_position, 1) },
        { label: "Streams", num: true, value: (r) => fmtInt(r.streams) },
      ]));
    } catch (err) {
      if (token === weeklyToken) weeklyBox.replaceChildren(errorBox(err));
    }
  }

  search.addEventListener("input", debounce(runSearch, 200));
  runSearch();
  drawWeekly();
  return { rerender: drawTrack };
}
