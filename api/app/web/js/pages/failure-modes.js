import { post, pager } from "../api.js";
import { h, table, pagedTable, badge, field, toast, errMsg, section, guard } from "../ui.js";
import { linkTo } from "../ui.js";

export default async function (main) {
  const host = h("div");
  const key = h("input", { id: "fm-key", required: true, pattern: "[a-z0-9_\\-]+" }), name = h("input", { id: "fm-name", required: true });
  const def = h("textarea", { id: "fm-def", rows: 3 }), crit = h("textarea", { id: "fm-crit", rows: 2 });
  main.append(section("Propose a failure mode", h("form", { class: "stack", onsubmit: async (e) => {
    e.preventDefault();
    try { await post("/v1/failure-modes", { key: key.value, name: name.value, definition: def.value, pass_criterion: crit.value }); toast("Created", "ok"); e.target.reset(); load(); }
    catch (er) { toast(errMsg(er), "bad"); }
  } }, field("fm-key", "Key (lowercase, digits, - _)", key), field("fm-name", "Name", name), field("fm-def", "Definition", def), field("fm-crit", "Pass criterion", crit),
    h("button", { class: "primary", type: "submit" }, "Create"))), host);

  const act = (fm, verb) => async () => {
    const extra = verb === "merge" ? { into: prompt("Merge into which failure mode id?") } : {};
    if (verb === "merge" && !extra.into) return;
    try { await post(`/v1/failure-modes/${fm.id}/${verb}`, extra); toast(`${verb}ed`, "ok"); load(); } catch (e) { toast(errMsg(e), "bad"); }
  };
  async function load() {
    host.replaceChildren();
    await guard(host, () => pagedTable(host, pager("/v1/failure-modes", {}, 50), [
      { label: "Key", key: "key" }, { label: "Name", key: "name" }, { label: "Status", render: (f) => badge(f.status) },
      { label: "Definition", render: (f) => h("details", {}, h("summary", {}, "show"), h("p", {}, f.definition || "-"), h("p", {}, "Pass when: ", f.pass_criterion || "-")) },
      { label: "Examples", render: (f) => (f.example_trace_ids || []).slice(0, 3).map((t) => [linkTo("/traces/" + t, t.slice(0, 8)), " "]) },
      { label: "Actions", render: (f) => (["candidate"].includes(f.status) ? h("span", { class: "row" },
        ["accept", "merge", "reject"].map((v) => h("button", { type: "button", onclick: act(f, v) }, v))) : "") },
    ], { caption: "Failure modes" }));
  }
  await load();
}
