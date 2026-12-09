// Tiny DOM helpers. All data goes through textContent, never innerHTML.
export function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "dataset") Object.assign(el.dataset, v);
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  add(el, kids);
  return el;
}
function add(el, kids) {
  for (const k of kids.flat(Infinity)) {
    if (k === null || k === undefined || k === false) continue;
    el.append(k instanceof Node ? k : document.createTextNode(String(k)));
  }
}
export const clear = (el) => { while (el.firstChild) el.firstChild.remove(); return el; };

export function toast(msg, kind = "") {
  const t = h("div", { class: "toast " + kind }, msg);
  document.getElementById("toasts").append(t);
  setTimeout(() => t.remove(), kind === "bad" ? 8000 : 4000);
}
export const errMsg = (e) => (e && e.code ? `${e.message} (${e.code})` : String(e && e.message || e));

export const fmt = {
  pct: (v) => (v === null || v === undefined || Number.isNaN(+v) ? "-" : (+v * 100).toFixed(1) + "%"),
  num: (v, d = 3) => (v === null || v === undefined || Number.isNaN(+v) ? "-" : (+v).toFixed(d)),
  usd: (v) => (v === null || v === undefined ? "-" : "$" + (+v).toFixed(4)),
  ci: (c) => (Array.isArray(c) && c.length === 2 ? `[${(+c[0]).toFixed(2)}, ${(+c[1]).toFixed(2)}]` : ""),
  time: (s) => (s ? new Date(s).toLocaleString() : "-"),
  json: (v) => JSON.stringify(v, null, 2),
  short: (s, n = 80) => { s = typeof s === "string" ? s : JSON.stringify(s) ?? ""; return s.length > n ? s.slice(0, n) + "..." : s; },
};

export function badge(text, kind) {
  const k = kind || ({ pass: "ok", succeeded: "ok", approved: "ok", gating: "ok", accepted: "ok", applied: "ok", verified: "ok",
    fail: "bad", failed: "bad", rejected: "bad", error: "bad", high: "bad", retired: "bad",
    running: "warn", queued: "warn", proposed: "warn", shadow: "warn", candidate: "warn", report_only: "warn", skip: "warn", medium: "warn" })[text] || "";
  return h("span", { class: "badge " + k }, text ?? "-");
}

export function bar(frac) {
  const w = Math.max(0, Math.min(1, +frac || 0)) * 100;
  return h("span", { class: "bar", role: "img", "aria-label": fmt.pct(frac) }, h("i", { style: `width:${w}%` }));
}

/** table(columns, rows, {onRow, caption}) ; column = {label, key|render, num} */
export function table(cols, rows, { onRow, caption, empty = "Nothing here yet." } = {}) {
  if (!rows.length) return h("p", { class: "muted" }, empty);
  const tbody = h("tbody");
  for (const r of rows) {
    const tr = h("tr", onRow ? { class: "click", tabindex: 0, onclick: () => onRow(r), onkeydown: (e) => { if (e.key === "Enter") onRow(r); } } : {});
    for (const c of cols) tr.append(h("td", { class: c.num ? "num" : "" }, c.render ? c.render(r) : r[c.key] ?? "-"));
    tbody.append(tr);
  }
  return h("div", { class: "table-wrap" }, h("table", {}, caption ? h("caption", { class: "sr" }, caption) : null,
    h("thead", {}, h("tr", {}, cols.map((c) => h("th", { scope: "col", class: c.num ? "num" : "" }, c.label)))), tbody));
}

/** Load-more list backed by a pager. */
export function pagedTable(host, pg, cols, opts) {
  const rows = [];
  const body = h("div"), foot = h("div", { class: "row" });
  host.append(body, foot);
  async function more() {
    foot.replaceChildren(h("span", { class: "muted" }, "Loading..."));
    try { rows.push(...(await pg.next())); } catch (e) { foot.replaceChildren(h("p", { class: "error", role: "alert" }, errMsg(e))); return; }
    body.replaceChildren(table(cols, rows, opts));
    foot.replaceChildren(pg.hasMore ? h("button", { type: "button", onclick: more }, "Load more") : h("span", { class: "muted" }, `${rows.length} item(s)`));
  }
  return more();
}

export const field = (id, label, input) => h("div", {}, h("label", { for: id }, label), input);

export function section(title, ...kids) { return h("section", { class: "card", "aria-label": title }, h("h2", {}, title), kids); }
export function errorBox(e) { return h("p", { class: "banner bad", role: "alert" }, errMsg(e)); }

/** Run an async page body, rendering errors in place. */
export async function guard(host, fn) {
  try { await fn(); } catch (e) { host.append(errorBox(e)); }
}
export const linkTo = (hash, text) => h("a", { href: "#" + hash }, text);
