// Entry point: hash routing, theme toggle, global status and footer.
import { getDB, getManifest } from "./db.js";
import { debounce, errorBox, h, loading } from "./ui.js";

const ROUTES = {
  map: () => import("./pages/map.js"),
  charts: () => import("./pages/charts.js"),
  features: () => import("./pages/features.js"),
  sql: () => import("./pages/sql.js"),
};
const TITLES = { map: "World map", charts: "Charts", features: "Audio features", sql: "SQL playground" };

const main = document.getElementById("page");
const status = document.getElementById("status");
let current = null; // { route, page: { rerender?() } }
let navToken = 0;

function routeFromHash() {
  const name = location.hash.replace(/^#\/?/, "").split(/[/?]/)[0];
  return name in ROUTES ? name : "map";
}

async function navigate() {
  const route = routeFromHash();
  const token = ++navToken;
  document.querySelectorAll(".tabs a").forEach((a) => {
    if (a.dataset.route === route) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  document.title = `${TITLES[route]} · Explore Spotify`;
  main.replaceChildren(loading("Loading page…"));
  try {
    const mod = await ROUTES[route]();
    if (token !== navToken) return;
    const root = h("div");
    main.replaceChildren(root);
    const page = (await mod.mount(root)) ?? {};
    if (token === navToken) current = { route, page };
  } catch (err) {
    if (token === navToken) main.replaceChildren(errorBox(err));
  }
}

// Theme: auto (follow the OS) -> light -> dark -> auto.
const THEME_KEY = "explore-spotify-theme";
const toggle = document.getElementById("theme-toggle");
function currentTheme() {
  return document.documentElement.dataset.theme ?? "auto";
}
function labelToggle() {
  const t = currentTheme();
  const label = `Theme: ${t} (click to change)`;
  toggle.title = label;
  toggle.setAttribute("aria-label", label);
  toggle.firstElementChild.textContent = t === "light" ? "☀" : t === "dark" ? "☾" : "◐";
}
toggle.addEventListener("click", () => {
  const next = { auto: "light", light: "dark", dark: "auto" }[currentTheme()];
  if (next === "auto") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = next;
  try {
    if (next === "auto") localStorage.removeItem(THEME_KEY);
    else localStorage.setItem(THEME_KEY, next);
  } catch { /* storage unavailable */ }
  labelToggle();
  current?.page.rerender?.();
});
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => current?.page.rerender?.());
labelToggle();

// Charts size to their container; redraw when the width changes.
let lastWidth = main.clientWidth;
window.addEventListener(
  "resize",
  debounce(() => {
    if (main.clientWidth === lastWidth) return;
    lastWidth = main.clientWidth;
    current?.page.rerender?.();
  }, 150),
);

async function footer() {
  const foot = document.getElementById("footer");
  try {
    const m = await getManifest();
    const mb = (m.total_bytes / 1e6).toFixed(1);
    foot.replaceChildren(
      h("div", {}, "Data: ",
        m.attributions.flatMap((a, i) => [i ? " · " : "", h("a", { href: a.url, rel: "noopener" }, `${a.name} (${a.author})`)]),
        `. Exported ${m.generated_at.slice(0, 10)}, ${m.datasets.length} Parquet files, ${mb} MB.`),
      h("div", {}, "Queries run in your browser with ",
        h("a", { href: "https://duckdb.org/docs/api/wasm/overview", rel: "noopener" }, "DuckDB-WASM"),
        ". Not affiliated with Spotify."),
    );
  } catch { /* the page shows the error */ }
}

async function boot() {
  status.replaceChildren(loading("Starting DuckDB in your browser…"));
  getDB()
    .then(() => status.replaceChildren())
    .catch((err) => status.replaceChildren(errorBox(err)));
  footer();
  window.addEventListener("hashchange", navigate);
  navigate();
}

boot();
