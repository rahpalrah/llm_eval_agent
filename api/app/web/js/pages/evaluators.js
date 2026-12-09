import { get, post, pager, tryGet } from "../api.js";
import { h, table, pagedTable, badge, fmt, section, linkTo, guard, field, toast, errMsg, clear } from "../ui.js";

export default async function (main, [id]) {
  return id ? detail(main, id) : list(main);
}

async function list(main) {
  const layer = h("select", { id: "e-layer" }, ["", "L1", "L2", "L3", "L4", "L5", "L6"].map((s) => h("option", { value: s }, s || "all layers")));
  const status = h("select", { id: "e-status" }, ["", "shadow", "report_only", "gating", "retired"].map((s) => h("option", { value: s }, s || "all statuses")));
  const host = h("div");
  const load = () => { clear(host); return guard(host, () => pagedTable(host, pager("/v1/evaluators", { layer: layer.value, status: status.value }, 50), [
    { label: "Name", render: (e) => linkTo("/evaluators/" + e.id, e.name) }, { label: "Layer", key: "layer" }, { label: "Type", key: "type" },
    { label: "Version", num: true, key: "version" }, { label: "Status", render: (e) => badge(e.status) },
  ], { caption: "Evaluators" })); };
  main.append(h("form", { class: "row", onsubmit: (e) => { e.preventDefault(); load(); } },
    h("label", { for: "e-layer" }, "Layer"), layer, h("label", { for: "e-status" }, "Status"), status, h("button", { type: "submit" }, "Filter")), host);
  await load();
}

const ciCell = (m, k) => (m[k] === undefined || m[k] === null ? "-" : `${fmt.num(m[k], 2)} ${fmt.ci(m[k + "_ci"])}`);

async function detail(main, id) {
  main.append(linkTo("/evaluators", "< All evaluators"));
  await guard(main, async () => {
    const ev = await get(`/v1/evaluators/${id}`);   // single GET assumed
    main.append(h("h2", {}, ev.name), h("p", {}, badge(ev.status), ` ${ev.layer} · ${ev.type} · version ${ev.version}`), h("pre", {}, fmt.json(ev.params)));

    const cal = [];
    const pg = pager(`/v1/evaluators/${id}/calibrations`, {}, 50);
    do { cal.push(...(await pg.next())); } while (pg.hasMore);
    main.append(section("Calibration", table([
      { label: "Version", num: true, key: "evaluator_version" }, { label: "Split", key: "split" },
      { label: "n", num: true, render: (c) => c.metrics?.n ?? "-" },
      { label: "TPR (95% CI)", render: (c) => ciCell(c.metrics || {}, "tpr") }, { label: "TNR (95% CI)", render: (c) => ciCell(c.metrics || {}, "tnr") },
      { label: "Kappa", num: true, render: (c) => fmt.num(c.metrics?.kappa, 2) },
      { label: "Targets", render: (c) => (c.targets ? `k>=${c.targets.kappa ?? "-"} tpr>=${c.targets.tpr ?? "-"} tnr>=${c.targets.tnr ?? "-"}` : "-") },
      { label: "Result", render: (c) => badge(c.passed ? "pass" : "fail") }, { label: "When", render: (c) => fmt.time(c.created_at) },
    ], cal, { caption: "Calibrations", empty: "Not calibrated yet." }), calibrateForm(id)));

    // Version history: optional endpoint, else the evaluator list filtered by name.
    let versions = (await tryGet(`/v1/evaluators/${id}/versions`))?.data;
    if (!versions) {
      versions = []; const p = pager("/v1/evaluators", { name: ev.name }, 100);
      do { versions.push(...(await p.next())); } while (p.hasMore);
      versions = versions.filter((v) => v.name === ev.name);
    }
    main.append(section("Version history", table([
      { label: "Version", num: true, key: "version" }, { label: "Status", render: (v) => badge(v.status) },
      { label: "Created", render: (v) => fmt.time(v.created_at) }, { label: "By", key: "created_by" },
      { label: "Params", render: (v) => h("details", {}, h("summary", {}, "show"), h("pre", {}, fmt.json(v.params))) },
    ], versions, { caption: "Version history" })), statusForm(ev));
  });
}

function calibrateForm(id) {
  const split = h("select", { id: "c-split" }, ["dev", "test"].map((s) => h("option", { value: s }, s)));
  const num = (i, label, v) => field(i, label, h("input", { id: i, type: "number", step: "0.01", min: 0, max: 1, value: v }));
  const k = num("c-k", "Target kappa", 0.6), tp = num("c-tpr", "Target TPR", 0.8), tn = num("c-tnr", "Target TNR", 0.8);
  return h("form", { class: "stack", onsubmit: async (e) => {
    e.preventDefault();
    try { await post(`/v1/evaluators/${id}/calibrate`, { split: split.value, targets: { kappa: +k.querySelector("input").value, tpr: +tp.querySelector("input").value, tnr: +tn.querySelector("input").value } });
      toast("Calibration started; refresh to see results", "ok"); } catch (er) { toast(errMsg(er), "bad"); }
  } }, h("h3", {}, "Run calibration"), field("c-split", "Split (test is the one-shot report; use dev while iterating)", split), k, tp, tn, h("button", { type: "submit" }, "Calibrate"));
}

function statusForm(ev) {
  const st = h("select", { id: "s-status" }, ["shadow", "report_only", "gating", "retired"].map((s) => h("option", { value: s }, s)));
  const rec = h("input", { id: "s-rec", placeholder: "approved recommendation id (needed for gating unless admin)" });
  const why = h("textarea", { id: "s-why", rows: 2, required: true });
  return section("Change status", h("form", { class: "stack", onsubmit: async (e) => {
    e.preventDefault();
    if (!why.value.trim()) return toast("A reason is required", "bad");
    try { await post(`/v1/evaluators/${ev.id}/status`, { status: st.value, recommendation_id: rec.value || undefined, reason: why.value }); toast("Status updated", "ok"); location.reload(); }
    catch (er) { toast(errMsg(er), "bad"); }
  } }, field("s-status", "New status", st), field("s-rec", "Recommendation id", rec), field("s-why", "Reason (required, audit logged)", why), h("button", { class: "danger", type: "submit" }, "Change status")));
}
