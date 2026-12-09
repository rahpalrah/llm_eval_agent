import { get, post, pager } from "../api.js";
import { h, badge, fmt, errMsg, toast, field, clear, linkTo } from "../ui.js";

export default async function (main) {
  const queue = []; const pg = pager("/v1/annotations/queue", { status: "open" }, 25);
  let idx = 0, busy = false, fms = [];
  try { const p = pager("/v1/failure-modes", {}, 100); do { fms.push(...(await p.next())); } while (p.hasMore); } catch { /* picker optional */ }
  fms = fms.filter((f) => ["candidate", "accepted"].includes(f.status));

  const live = h("div", { class: "sr", "aria-live": "polite" });
  const view = h("div");
  const fm = h("select", { id: "a-fm" }, [h("option", { value: "" }, "(no failure mode)"), ...fms.map((f) => h("option", { value: f.key }, `${f.key}: ${f.name}`))]);
  const crit = h("textarea", { id: "a-crit", rows: 4, placeholder: "Why? Name the first thing that went wrong." });
  const progress = h("p", { class: "muted" });
  main.append(h("p", { class: "muted" }, "Keys: ", h("kbd", {}, "p"), " pass, ", h("kbd", {}, "f"), " fail, ", h("kbd", {}, "s"), " skip, ",
    h("kbd", {}, "c"), " critique, ", h("kbd", {}, "m"), " failure mode. Fail requires a critique."), progress, h("div", { class: "review" }, view,
    h("div", { class: "card" }, field("a-fm", "Failure mode", fm), field("a-crit", "Critique", crit),
      h("div", { class: "row" }, h("button", { class: "primary", type: "button", onclick: () => submit("pass") }, "Pass (p)"),
        h("button", { class: "danger", type: "button", onclick: () => submit("fail") }, "Fail (f)"), h("button", { type: "button", onclick: skip }, "Skip (s)")))), live);

  async function ensure() {
    if (idx >= queue.length && pg.hasMore) {
      try { queue.push(...(await pg.next())); } catch (e) { view.replaceChildren(h("p", { class: "banner bad", role: "alert" }, errMsg(e))); }
    }
  }
  async function show() {
    await ensure();
    const item = queue[idx];
    crit.value = ""; fm.value = "";
    progress.textContent = item ? `Item ${idx + 1} of ${queue.length}${pg.hasMore ? "+" : ""}` : "";
    if (!item) return view.replaceChildren(h("div", { class: "card" }, h("p", {}, "Queue is empty. Nothing to review.")));
    view.replaceChildren(h("div", { class: "card" }, h("p", {}, badge(item.reason, ""), " priority ", String(item.priority ?? "-"), " ", item.trace_id ? linkTo("/traces/" + item.trace_id, "open trace") : ""), h("p", { class: "muted" }, "Loading trace...")));
    let tr = null;
    if (item.trace_id) { try { tr = await get(`/v1/traces/${encodeURIComponent(item.trace_id)}`); } catch (e) { tr = { error: errMsg(e) }; } }
    if (queue[idx] !== item) return;
    view.replaceChildren(h("div", { class: "card" }, h("p", {}, badge(item.reason, ""), " priority ", String(item.priority ?? "-"), " ", item.trace_id ? linkTo("/traces/" + item.trace_id, "full trace") : ""),
      tr?.error ? h("p", { class: "error" }, tr.error) : null,
      h("h3", {}, "Input"), h("pre", {}, typeof tr?.input === "string" ? tr.input : fmt.json(tr?.input ?? item.input ?? null)),
      h("h3", {}, "Output"), h("pre", {}, typeof tr?.output === "string" ? tr.output : fmt.json(tr?.output ?? item.output ?? null))));
  }
  async function submit(label) {
    const item = queue[idx];
    if (!item || busy) return;
    if (label === "fail" && !crit.value.trim()) { crit.focus(); return toast("Add a critique for a fail", "bad"); }
    busy = true;
    try {
      await post(`/v1/annotations/${encodeURIComponent(item.id)}`, { label, critique: crit.value.trim(), failure_mode_key: fm.value || undefined });
      live.textContent = `Saved ${label}`; idx++; await show();
    } catch (e) { toast(errMsg(e), "bad"); } finally { busy = false; }
  }
  async function skip() { return submit("skip"); }

  const onKey = (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey || /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
    const k = e.key.toLowerCase();
    if (k === "p") submit("pass"); else if (k === "f") submit("fail"); else if (k === "s") skip();
    else if (k === "c") { e.preventDefault(); crit.focus(); } else if (k === "m") { e.preventDefault(); fm.focus(); }
  };
  document.addEventListener("keydown", onKey);
  await show();
  return () => document.removeEventListener("keydown", onKey);
}
