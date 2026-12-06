// Shared UI helpers: palette (mirrors viz/theme.py), DOM building, formatting, loading/error states.

export const CATEGORICAL = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"];
export const OTHER = "#9c9c9c";
export const SEQUENTIAL = [
  "#cce3fd", "#b6d5f8", "#9dc8f7", "#84b9f3", "#6aabf1", "#519ced", "#338ced",
  "#257de0", "#2370cd", "#1b64be", "#1757ac", "#0f4a96", "#0e3d7e",
];
export const FONT = 'system-ui, -apple-system, "Segoe UI", sans-serif';

/** Current value of a CSS custom property (follows the light/dark theme). */
export function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

/** Common Plot options: transparent background, themed ink, system font. */
export function plotBase(width) {
  return {
    width,
    style: { background: "transparent", color: cssVar("--ink"), fontFamily: FONT, fontSize: "12px", overflow: "visible" },
  };
}

/** Piecewise interpolator over the sequential palette, for Plot's `interpolate` scale option. */
export function sequentialInterpolator(colors = SEQUENTIAL) {
  const n = colors.length - 1;
  const rgb = colors.map((c) => [1, 3, 5].map((i) => parseInt(c.slice(i, i + 2), 16)));
  return (t) => {
    const x = Math.max(0, Math.min(1, t)) * n;
    const i = Math.min(n - 1, Math.floor(x));
    const f = x - i;
    const [a, b] = [rgb[i], rgb[i + 1]];
    return `rgb(${a.map((v, k) => Math.round(v + (b[k] - v) * f)).join(",")})`;
  };
}

/** Tiny hyperscript: h("div", {class: "x", onclick: fn}, "text", child). */
export function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs ?? {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (k === "value") el.value = v;
    else if (k in el && typeof v !== "string") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : String(c));
  }
  return el;
}

export function loading(text = "Loading…") {
  return h("div", { class: "loading" }, h("span", { class: "spinner", "aria-hidden": "true" }), text);
}

export function errorBox(err) {
  console.error(err);
  return h("div", { class: "error", role: "alert" }, String(err?.message ?? err));
}

export function fmtInt(n) {
  if (n == null || Number.isNaN(n)) return "–";
  const a = Math.abs(n);
  for (const [div, s] of [[1e9, "B"], [1e6, "M"], [1e3, "K"]]) if (a >= div) return `${(n / div).toFixed(1)}${s}`;
  return Math.round(n).toLocaleString("en-US");
}

export const fmtNum = (n, d = 0) =>
  n == null || Number.isNaN(n) ? "–" : Number(n).toLocaleString("en-US", { maximumFractionDigits: d, minimumFractionDigits: d });
export const fmtPct = (x, d = 1) => (x == null || Number.isNaN(x) ? "–" : `${(x * 100).toFixed(d)}%`);
export const isoDate = (d) => (d instanceof Date ? d.toISOString().slice(0, 10) : d == null ? "" : String(d));

export function debounce(fn, ms = 200) {
  let t;
  return (...args) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...args), ms);
  };
}

/** Width available to a chart container (falls back to the page width). */
export function widthOf(el) {
  return Math.max(280, Math.floor(el.clientWidth || el.parentElement?.clientWidth || 600));
}

/** Render `make()` into `el`, showing an error instead of throwing. */
export function renderInto(el, make) {
  try {
    el.replaceChildren(make());
  } catch (err) {
    el.replaceChildren(errorBox(err));
  }
}

/** Simple table: columns = [{label, value: row => any, num?: bool, render?: row => Node}]. */
export function table(rows, columns, { tall = false } = {}) {
  return h(
    "div",
    { class: `table-wrap${tall ? " tall" : ""}` },
    h(
      "table",
      {},
      h("thead", {}, h("tr", {}, columns.map((c) => h("th", { class: c.num ? "num" : null, scope: "col" }, c.label)))),
      h(
        "tbody",
        {},
        rows.map((r) =>
          h("tr", {}, columns.map((c) => h("td", { class: c.num ? "num" : null }, c.render ? c.render(r) : c.value(r)))),
        ),
      ),
    ),
  );
}

export function kpis(items) {
  return h("div", { class: "kpis" }, items.map(([label, value]) => h("div", { class: "kpi" }, h("div", { class: "v" }, value), h("div", { class: "l" }, label))));
}

export function select(options, value, onchange, attrs = {}) {
  return h(
    "select",
    { ...attrs, onchange: (e) => onchange(e.target.value) },
    options.map(([v, label]) => h("option", { value: v, selected: String(v) === String(value) }, label)),
  );
}
