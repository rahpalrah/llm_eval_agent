import { post, pager } from "../api.js";
import { h, badge, fmt, errMsg, toast, field, clear } from "../ui.js";

const WHO = () => sessionStorage.getItem("ep_role") || "";

export default async function (main) {
  const status = h("select", { id: "r-status" }, ["proposed", "approved", "rejected", "applied", "verified", ""].map((s) => h("option", { value: s }, s || "all")));
  const host = h("div");
  const load = async () => {
    clear(host);
    try {
      const pg = pager("/v1/recommendations", { status: status.value }, 25);
      const recs = []; do { recs.push(...(await pg.next())); } while (pg.hasMore && recs.length < 200);
      if (!recs.length) host.append(h("p", { class: "muted" }, "No recommendations."));
      recs.forEach((r) => host.append(card(r, load)));
    } catch (e) { host.append(h("p", { class: "banner bad", role: "alert" }, errMsg(e))); }
  };
  main.append(h("p", { class: "muted" }, "The loop proposes, humans promote. Nothing changes until you approve, and every decision needs a reason."),
    h("div", { class: "row" }, h("label", { for: "r-status" }, "Status"), status, h("button", { type: "button", onclick: load }, "Refresh"),
      h("button", { type: "button", onclick: async () => { try { await post("/v1/l6/run"); toast("L6 run started", "ok"); } catch (e) { toast(errMsg(e), "bad"); } } }, "Run L6 now")), host);
  await load();
}

function card(r, reload) {
  const reason = h("textarea", { id: "why-" + r.id, rows: 2, required: true });
  const canApprove = !r.loosens || WHO() === "admin";
  const decide = (verb) => async () => {
    if (!reason.value.trim()) { reason.focus(); return toast("A reason is required", "bad"); }
    try { await post(`/v1/recommendations/${encodeURIComponent(r.id)}/${verb}`, { reason: reason.value.trim() }); toast(`Recommendation ${verb}d`, "ok"); reload(); }
    catch (e) { toast(errMsg(e), "bad"); }
  };
  const actions = r.status === "proposed" ? [
    h("div", {}, h("label", { for: reason.id }, "Reason (mandatory)"), reason),
    h("div", { class: "row" }, h("button", { class: "primary", type: "button", disabled: !canApprove, onclick: decide("approve") }, "Approve"),
      h("button", { class: "danger", type: "button", onclick: decide("reject") }, "Reject"),
      !canApprove ? h("span", { class: "muted" }, "Approving a loosening change needs an admin key.") : null),
  ] : r.status === "approved" ? [h("button", { class: "primary", type: "button", onclick: async () => {
    try { await post(`/v1/recommendations/${encodeURIComponent(r.id)}/apply`); toast("Applied", "ok"); reload(); } catch (e) { toast(errMsg(e), "bad"); } } }, "Apply")]
    : [r.review_reason ? h("p", {}, "Review: ", r.review_reason, r.reviewer ? ` (${r.reviewer})` : "") : null];
  const dl = (k, v) => [h("dt", {}, k), h("dd", {}, v ?? "-")];
  return h("article", { class: "card", "aria-label": r.rec_key || r.id },
    h("h2", {}, r.rec_key || r.id, " ", badge(r.status), " ", badge("confidence: " + r.confidence, r.confidence === "high" ? "ok" : r.confidence === "low" ? "bad" : "warn")),
    r.loosens ? h("p", { class: "banner bad", role: "alert" }, "Warning: this change LOOSENS a gate, threshold or case set. Approve only with strong evidence; requires an admin.") : null,
    h("dl", {}, dl("What (change)", typeof r.change === "string" ? r.change : fmt.json(r.change)), dl("Target", typeof r.target === "string" ? r.target : fmt.json(r.target)),
      dl("Why", r.why), dl("Trigger", r.trigger), dl("Expected impact", typeof r.expected_impact === "string" ? r.expected_impact : fmt.json(r.expected_impact)),
      dl("Risk", r.risk), dl("Reversible", r.reversible === undefined ? "-" : r.reversible ? "yes" : "no")),
    h("details", {}, h("summary", {}, "Evidence"), h("pre", {}, fmt.json(r.evidence ?? null))), actions);
}
