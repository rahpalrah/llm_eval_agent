"""Build engine gate inputs from stored results and evaluate a policy."""

from __future__ import annotations

from collections import defaultdict


def run_gate_view(conn, project_id, run_id) -> dict:
    """{evaluators:{name:{scores,labels}}, clusters:{item:cluster}, l3_gating:{...}} for one run."""
    rows = conn.execute(
        "SELECT r.item_id, r.epoch, r.label, r.score, e.id AS eid, e.name, e.layer, e.status, e.version, i.external_id, i.metadata "
        "FROM eval_results r JOIN evaluators e ON e.id=r.evaluator_id LEFT JOIN dataset_items i ON i.id=r.item_id "
        "WHERE r.project_id=%s AND r.run_id=%s",
        (project_id, run_id),
    ).fetchall()
    per: dict[str, dict] = defaultdict(
        lambda: {"scores": defaultdict(list), "labels": defaultdict(list)}
    )
    clusters, l3 = {}, {}
    for r in rows:
        item = r["external_id"] or str(r["item_id"])
        meta = r["metadata"] or {}
        if meta.get("cluster") is not None:
            clusters[item] = meta["cluster"]
        ev = per[r["name"]]
        ev["labels"][item].append(r["label"])
        if r["label"] in ("pass", "fail"):
            ev["scores"][item].append(
                float(r["score"])
                if r["score"] is not None
                else (1.0 if r["label"] == "pass" else 0.0)
            )
        if r["layer"] == "L3" and r["status"] == "gating":
            l3[r["name"]] = {"id": r["eid"], "version": r["version"]}
    evaluators = {}
    for name, ev in per.items():
        labels = {}
        for item, ls in ev["labels"].items():
            if "fail" in ls:
                labels[item] = "fail"
            elif "error" in ls:
                labels[item] = "error"
            elif "pass" in ls:
                labels[item] = "pass"
            else:
                labels[item] = "skip"
        evaluators[name] = {"scores": {k: v for k, v in ev["scores"].items()}, "labels": labels}
    l3_gating = {}
    for name, info in l3.items():
        cal = conn.execute(
            "SELECT passed, evaluator_version FROM calibrations WHERE project_id=%s AND evaluator_id=%s "
            "ORDER BY created_at DESC LIMIT 1",
            (project_id, info["id"]),
        ).fetchone()
        l3_gating[name] = {"version": info["version"], "calibration": dict(cal) if cal else None}
    return {"evaluators": evaluators, "clusters": clusters, "l3_gating": l3_gating}
