import { get, post, pager, tryGet } from "../api.js";
import { h, table, pagedTable, badge, fmt, section, linkTo, guard, field, toast, errMsg, clear } from "../ui.js";

export default async function (main, [id]) {
  return id ? detail(main, id) : list(main);
}

async function list(main) {
  const host = h("div");
  const kind = h("select", { id: "d-kind" }, ["golden", "regression", "adversarial", "synthetic", "calibration", "holdout"].map((k) => h("option", { value: k }, k)));
  const name = h("input", { id: "d-name", required: true });
  main.append(section("Create dataset", h("form", { class: "stack", onsubmit: async (e) => {
    e.preventDefault();
    try { const d = await post("/v1/datasets", { name: name.value, kind: kind.value }); toast("Dataset created", "ok"); location.hash = "#/datasets/" + d.id; }
    catch (er) { toast(errMsg(er), "bad"); }
  } }, field("d-name", "Name", name), field("d-kind", "Kind", kind), h("button", { class: "primary", type: "submit" }, "Create"))), host);
  await guard(host, () => pagedTable(host, pager("/v1/datasets"), [
    { label: "Name", render: (d) => linkTo("/datasets/" + d.id, d.name) }, { label: "Kind", render: (d) => badge(d.kind, "") },
    { label: "Latest version", num: true, render: (d) => d.latest_version ?? d.version ?? "-" },
    { label: "Items", num: true, render: (d) => d.item_count ?? "-" }, { label: "Sealed", render: (d) => (d.sealed ? badge("sealed", "warn") : "") },
  ], { caption: "Datasets" }));
}

async function detail(main, id) {
  main.append(linkTo("/datasets", "< All datasets"));
  await guard(main, async () => {
    // GET /v1/datasets/{id} is not in the contract table; fall back to the list when absent.
    let ds = await tryGet(`/v1/datasets/${id}`);
    if (!ds) { for await (const d of iter("/v1/datasets")) if (d.id === id) { ds = d; break; } }
    ds = ds || { id, name: id };
    main.append(h("h2", {}, ds.name), h("p", { class: "muted" }, `${ds.kind || ""}${ds.sealed ? " · sealed holdout (items hidden)" : ""}`));
    const versions = ds.versions || [];
    const verSel = h("select", { id: "d-ver" }, [h("option", { value: "" }, "latest"), ...versions.map((v) => h("option", { value: v.version }, `v${v.version}${v.frozen ? " (frozen)" : " (draft)"}`))]);
    main.append(section("Versions", table([
      { label: "Version", num: true, key: "version" }, { label: "State", render: (v) => badge(v.frozen ? "frozen" : "draft", v.frozen ? "ok" : "warn") },
      { label: "Items", num: true, key: "item_count" },
      { label: "", render: (v) => (v.frozen ? "" : h("button", { type: "button", onclick: async () => {
        try { await post(`/v1/datasets/${id}/versions/${v.version}/freeze`); toast("Version frozen", "ok"); location.reload(); } catch (e) { toast(errMsg(e), "bad"); } } }, "Freeze")) },
    ], versions, { caption: "Versions", empty: "Version list not provided by the API; items are listed below." })));

    const items = h("div");
    const loadItems = () => { clear(items); return guard(items, () => pagedTable(items, pager(`/v1/datasets/${id}/items`, { version: verSel.value }, 50), [
      { label: "Id", render: (i) => i.external_id || String(i.id).slice(0, 10) },
      { label: "Input", render: (i) => h("details", {}, h("summary", {}, fmt.short(i.input, 70)), h("pre", {}, fmt.json(i.input))) },
      { label: "Reference", render: (i) => fmt.short(i.reference ?? "-", 60) },
      { label: "Source trace", render: (i) => (i.source_trace_id ? linkTo("/traces/" + i.source_trace_id, "trace") : "") },
    ], { caption: "Items" })); };
    verSel.addEventListener("change", loadItems);
    main.append(section("Items", h("div", { class: "row" }, h("label", { for: "d-ver" }, "Version"), verSel), items));
    loadItems();

    const ids = h("textarea", { id: "d-traces", placeholder: "one trace id per line", rows: 4 });
    main.append(section("Create items from traces", h("form", { class: "stack", onsubmit: async (e) => {
      e.preventDefault();
      const trace_ids = ids.value.split(/\s+/).filter(Boolean);
      if (!trace_ids.length) return toast("Enter at least one trace id", "bad");
      try { const r = await post(`/v1/datasets/${id}/items/from-traces`, { trace_ids }); toast(`Added ${r.added ?? r.count ?? trace_ids.length} item(s) to draft version`, "ok"); loadItems(); }
      catch (er) { toast(errMsg(er), "bad"); }
    } }, field("d-traces", "Trace ids", ids), h("button", { class: "primary", type: "submit" }, "Add to draft version"))));
  });
}

async function* iter(path) { const p = pager(path, {}, 100); while (true) { for (const x of await p.next()) yield x; if (!p.hasMore) return; } }
