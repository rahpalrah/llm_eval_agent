import { get, pager } from "../api.js";
import { h, pagedTable, badge, fmt, section, linkTo, guard, table, clear } from "../ui.js";

export default async function (main, [id]) {
  return id ? detail(main, id) : list(main);
}

async function list(main) {
  const q = h("input", { id: "t-src", placeholder: "source" }), host = h("div");
  const load = () => { clear(host); return guard(host, () => pagedTable(host, pager("/v1/traces", { source: q.value }, 50), [
    { label: "Trace", render: (t) => linkTo("/traces/" + encodeURIComponent(t.trace_id || t.id), String(t.trace_id || t.id).slice(0, 16)) },
    { label: "Source", key: "source" }, { label: "Input", render: (t) => fmt.short(t.input ?? "-", 70) }, { label: "Output", render: (t) => fmt.short(t.output ?? "-", 70) },
    { label: "Created", render: (t) => fmt.time(t.created_at) },
  ], { caption: "Traces" })); };
  main.append(h("form", { class: "row", onsubmit: (e) => { e.preventDefault(); load(); } }, h("label", { for: "t-src" }, "Source"), q, h("button", { type: "submit" }, "Filter")), host);
  await load();
}

const ms = (a, b) => (a && b ? Math.round((new Date(b) - new Date(a)) / 1) : null);

export function buildTree(spans) {
  const byId = new Map(spans.map((s) => [s.span_id || s.id, { s, kids: [] }]));
  const roots = [];
  for (const n of byId.values()) {
    const p = n.s.parent_span_id || n.s.parent_id;
    (p && byId.has(p) ? byId.get(p).kids : roots).push(n);
  }
  return roots;
}

function node(n) {
  const s = n.s, dur = s.duration_ms ?? ms(s.start_time, s.end_time);
  const attrs = s.attributes || {};
  const summary = h("span", { class: "span-line" }, h("strong", {}, s.name || s.span_id), s.kind ? badge(s.kind, "") : null,
    s.status && s.status !== "ok" && s.status !== "unset" ? badge(String(s.status), "bad") : null, dur !== null && dur !== undefined ? h("span", { class: "muted" }, dur + " ms") : null);
  const body = [h("pre", {}, fmt.json(attrs)), ...(s.input !== undefined ? [h("p", {}, "input: ", fmt.short(s.input, 200))] : []), ...(s.output !== undefined ? [h("p", {}, "output: ", fmt.short(s.output, 200))] : [])];
  const li = h("li", {}, n.kids.length || Object.keys(attrs).length ? h("details", { open: !n.s.parent_span_id }, h("summary", {}, summary), body, n.kids.length ? h("ul", {}, n.kids.map(node)) : null) : summary);
  return li;
}

async function detail(main, id) {
  main.append(linkTo("/traces", "< All traces"));
  await guard(main, async () => {
    const t = await get(`/v1/traces/${encodeURIComponent(id)}`);
    main.append(h("h2", { class: "mono" }, t.trace_id || id), h("p", { class: "muted" }, `${t.source || ""} · ${fmt.time(t.created_at)}`),
      section("Input / output", h("h3", {}, "Input"), h("pre", {}, typeof t.input === "string" ? t.input : fmt.json(t.input)), h("h3", {}, "Output"), h("pre", {}, typeof t.output === "string" ? t.output : fmt.json(t.output))));
    const spans = t.spans || [];
    main.append(section("Span tree", spans.length ? h("ul", { class: "tree" }, buildTree(spans).map(node)) : h("p", { class: "muted" }, "No spans.")));
    const results = t.results || t.eval_results || [];
    main.append(section("Evaluation results", table([
      { label: "Evaluator", render: (r) => r.evaluator || r.evaluator_name || String(r.evaluator_id || "").slice(0, 8) }, { label: "Label", render: (r) => badge(r.label) },
      { label: "Score", num: true, render: (r) => fmt.num(r.score) }, { label: "Gating", render: (r) => (r.gating ? "yes" : "no") },
      { label: "Explanation", render: (r) => h("details", {}, h("summary", {}, fmt.short(r.explanation || "-", 80)), h("pre", {}, r.explanation || "")) },
    ], results, { caption: "Evaluation results", empty: "No evaluation results attached." })));
    if (t.feedback) main.append(section("Feedback", h("pre", {}, fmt.json(t.feedback))));
  });
}
