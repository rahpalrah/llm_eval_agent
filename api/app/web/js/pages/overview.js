import { get, tryGet } from "../api.js";
import { h, table, badge, fmt, section, linkTo, guard, bar } from "../ui.js";

export const passAll = (run) => run.summary?.pass_all_rate ?? run.summary?.pass_all ?? null;

export default async function (main) {
  const tiles = h("div", { class: "grid" });
  main.append(tiles);
  await guard(main, async () => {
    const [runs, gates, recs] = await Promise.all([
      get("/v1/runs", { limit: 10 }),
      tryGet("/v1/gates", { limit: 10 }).catch(() => null),   // assumed list endpoint; optional
      get("/v1/recommendations", { status: "proposed", limit: 100 }).catch(() => null),
    ]);
    const list = runs.data || [];
    const done = list.filter((r) => r.status === "succeeded" && passAll(r) !== null);
    const avg = done.length ? done.reduce((s, r) => s + passAll(r), 0) / done.length : null;
    const gateRows = gates?.data || list.filter((r) => r.summary?.gate).map((r) => ({ candidate_run_id: r.id, created_at: r.finished_at, decision: r.summary.gate }));
    const tile = (label, value, sub) => h("div", { class: "card tile" }, h("div", { class: "muted" }, label), h("div", { class: "num" }, value), sub ? h("div", { class: "muted" }, sub) : null);
    tiles.append(
      tile("Recent runs", String(list.length), `${list.filter((r) => r.status === "failed").length} failed`),
      tile("Pass-all rate (recent)", fmt.pct(avg), `mean over ${done.length} succeeded runs`),
      tile("Gate decisions", `${gateRows.filter((g) => g.decision?.passed).length}/${gateRows.length} passed`, "most recent"),
      tile("Open recommendations", recs ? String(recs.data.length) : "-", "awaiting human review"),
    );
    main.append(
      section("Recent runs", table([
        { label: "Run", render: (r) => linkTo(`/runs/${r.id}`, r.label || r.id.slice(0, 8)) },
        { label: "Status", render: (r) => badge(r.status) },
        { label: "Pass-all", render: (r) => h("span", {}, bar(passAll(r)), fmt.pct(passAll(r))) },
        { label: "Cost", num: true, render: (r) => fmt.usd(r.summary?.cost_usd) },
        { label: "Started", render: (r) => fmt.time(r.started_at || r.created_at) },
      ], list, { caption: "Recent runs" })),
      section("Gate decisions", table([
        { label: "Candidate run", render: (g) => linkTo(`/runs/${g.candidate_run_id}`, String(g.candidate_run_id).slice(0, 8)) },
        { label: "Result", render: (g) => badge(g.decision?.passed ? "pass" : "fail") },
        { label: "Failed checks", render: (g) => (g.decision?.checks || []).filter((c) => !c.passed).map((c) => c.evaluator).join(", ") || "-" },
        { label: "When", render: (g) => fmt.time(g.created_at) },
      ], gateRows, { caption: "Gate decisions", empty: "No gate decisions yet." })),
    );
  });
}
