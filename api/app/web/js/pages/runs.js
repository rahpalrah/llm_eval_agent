import { get, post, pager, tryGet } from "../api.js";
import { h, table, pagedTable, badge, fmt, section, linkTo, guard, bar, field, toast, errMsg, clear } from "../ui.js";
import { passAll } from "./overview.js";

// run.summary.evaluators may be {name: {...}} or [{evaluator, ...}]
function evalRows(summary) {
  const e = summary?.evaluators;
  if (!e) return [];
  return (Array.isArray(e) ? e : Object.entries(e).map(([k, v]) => ({ evaluator: k, ...v })));
}
const rate = (r) => r.pass_rate ?? r.pass ?? null;

export default async function (main, [id]) {
  if (!id) return list(main);
  return detail(main, id);
}

async function list(main) {
  const status = h("select", { id: "f-status" }, ["", "queued", "running", "succeeded", "failed", "cancelled"].map((s) => h("option", { value: s }, s || "any status")));
  const label = h("input", { id: "f-label", placeholder: "label" });
  const host = h("div");
  const load = () => { clear(host); return guard(host, () => pagedTable(host, pager("/v1/runs", { status: status.value, label: label.value }), [
    { label: "Run", render: (r) => linkTo(`/runs/${r.id}`, r.label || r.id.slice(0, 8)) },
    { label: "Status", render: (r) => badge(r.status) },
    { label: "Pass-all", render: (r) => h("span", {}, bar(passAll(r)), fmt.pct(passAll(r))) },
    { label: "Epochs", num: true, key: "epochs" },
    { label: "Git", render: (r) => (r.git_sha || "").slice(0, 8) || "-" },
    { label: "Started", render: (r) => fmt.time(r.started_at || r.created_at) },
  ], { caption: "Runs" })); };
  main.append(h("form", { class: "row", onsubmit: (e) => { e.preventDefault(); load(); } },
    h("label", { for: "f-status", class: "sr" }, "Status"), status, h("label", { for: "f-label", class: "sr" }, "Label"), label,
    h("button", { type: "submit" }, "Filter")), host);
  await load();
}

async function detail(main, id) {
  main.append(linkTo("/runs", "< All runs"));
  await guard(main, async () => {
    const run = await get(`/v1/runs/${id}`);
    const s = run.summary || {};
    main.append(h("h2", {}, run.label || id), h("p", {}, badge(run.status), " ", `epochs ${run.epochs ?? 1}`, run.git_sha ? ` · git ${run.git_sha.slice(0, 8)}` : "",
      ` · cost ${fmt.usd(s.cost_usd)} · pass-all ${fmt.pct(passAll(run))}`, s.pass_hat_k !== undefined ? ` · pass^k ${fmt.num(s.pass_hat_k)}` : ""));
    const rows = evalRows(s);
    main.append(section("Per-evaluator results", table([
      { label: "Evaluator", key: "evaluator" }, { label: "Layer", key: "layer" },
      { label: "Pass rate", render: (r) => h("span", {}, bar(rate(r)), fmt.pct(rate(r))) },
      { label: "pass^k", num: true, render: (r) => fmt.num(r.pass_hat_k ?? r.pass_k) },
      { label: "n", num: true, key: "n" }, { label: "Errors", num: true, render: (r) => r.errors ?? r.error ?? 0 },
      { label: "Cost", num: true, render: (r) => fmt.usd(r.cost_usd) },
    ], rows, { caption: "Per-evaluator results", empty: "No summary yet (run not finished?)." })));

    main.append(await compareSection(run, rows));
    main.append(itemsSection(id), await gateSection(run));
  });
}

async function compareSection(run, rows) {
  const out = h("div"), input = h("input", { id: "cmp-id", value: run.baseline_run_id || "", placeholder: "baseline run id" });
  const show = async () => {
    clear(out);
    if (!input.value.trim()) return out.append(h("p", { class: "muted" }, "No baseline set. Enter a run id to compare."));
    try {
      const base = await get(`/v1/runs/${input.value.trim()}`);
      const b = Object.fromEntries(evalRows(base.summary).map((r) => [r.evaluator, r]));
      out.append(table([
        { label: "Evaluator", key: "evaluator" },
        { label: "Baseline", num: true, render: (r) => fmt.pct(rate(b[r.evaluator] || {})) },
        { label: "Candidate", num: true, render: (r) => fmt.pct(rate(r)) },
        { label: "Delta", num: true, render: (r) => { const d = b[r.evaluator] ? rate(r) - rate(b[r.evaluator]) : null; return d === null ? "-" : h("span", { class: d < 0 ? "error" : "" }, (d >= 0 ? "+" : "") + (d * 100).toFixed(1) + " pp"); } },
      ], rows, { caption: "Comparison to baseline" }));
    } catch (e) { out.append(h("p", { class: "error", role: "alert" }, errMsg(e))); }
  };
  const sec = section("Compare to baseline", h("div", { class: "row" }, h("label", { for: "cmp-id" }, "Baseline run"), input, h("button", { type: "button", onclick: show }, "Compare")), out);
  if (run.baseline_run_id) await show();
  return sec;
}

function itemsSection(id) {
  const lab = h("select", { id: "r-label" }, ["fail", "", "pass", "error", "skip"].map((s) => h("option", { value: s }, s || "all labels")));
  const ev = h("input", { id: "r-ev", placeholder: "evaluator name" });
  const host = h("div");
  const load = () => { clear(host); return guard(host, () => pagedTable(host, pager(`/v1/runs/${id}/results`, { label: lab.value, evaluator: ev.value }, 50), [
    { label: "Item", render: (r) => r.item_id ? String(r.item_id).slice(0, 12) : "-" },
    { label: "Epoch", num: true, key: "epoch" }, { label: "Evaluator", render: (r) => r.evaluator || r.evaluator_name || String(r.evaluator_id || "").slice(0, 8) },
    { label: "Label", render: (r) => badge(r.label) }, { label: "Score", num: true, render: (r) => fmt.num(r.score) },
    { label: "Explanation", render: (r) => h("details", {}, h("summary", {}, fmt.short(r.explanation || "(none)", 90)), h("pre", {}, r.explanation || ""),
      r.trace_id ? linkTo(`/traces/${r.trace_id}`, "open trace") : null, h("pre", {}, fmt.json(r.metadata || {}))) },
  ], { caption: "Per-item results" })); };
  return section("Per-item results", h("form", { class: "row", onsubmit: (e) => { e.preventDefault(); load(); } },
    h("label", { for: "r-label" }, "Label"), lab, h("label", { for: "r-ev", class: "sr" }, "Evaluator"), ev, h("button", { type: "submit" }, "Filter")), host, (load(), ""));
}

async function gateSection(run) {
  const out = h("div");
  const policy = h("textarea", { id: "gate-policy", rows: 8, class: "mono" }, fmt.json({ checks: [], require_calibrated_judges: false }));
  const go = async (e) => {
    e.preventDefault(); clear(out);
    try {
      const d = await post("/v1/gates/evaluate", { candidate_run_id: run.id, baseline_run_id: run.baseline_run_id || null, policy: JSON.parse(policy.value) });
      out.append(h("p", {}, badge(d.passed ? "pass" : "fail"), ` pass-all rate ${fmt.pct(d.pass_all_rate)}`), table([
        { label: "Check", key: "evaluator" }, { label: "Kind", key: "kind" }, { label: "Observed", num: true, render: (c) => fmt.num(c.observed) },
        { label: "95% CI", render: (c) => fmt.ci(c.ci95) }, { label: "Result", render: (c) => badge(c.passed ? "pass" : "fail") }, { label: "Reason", key: "reason" },
      ], d.checks || [], { caption: "Gate checks" }));
    } catch (er) { out.append(h("p", { class: "error", role: "alert" }, errMsg(er))); }
  };
  return section("Evaluate gate", h("form", { class: "stack", onsubmit: go }, field("gate-policy", "Policy JSON", policy), h("button", { class: "primary", type: "submit" }, "Evaluate gate")), out);
}
