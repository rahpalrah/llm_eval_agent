"""Online sampling: random + flagged + negative feedback; always keep a random share for L5."""

from __future__ import annotations

import logging
import random
from collections import defaultdict
from typing import Any

from fastapi.encoders import jsonable_encoder

from app import db
from app.services import engine_adapter as ea
from app.services import jobs, otel_export, spend
from app.services.otlp_map import trace_to_case_obs

log = logging.getLogger("evalplane.sampler")
RANDOM_ANNOTATION_SHARE = 0.01  # floor: a random slice always reaches humans, rules or not


def is_negative(feedback: dict) -> bool:
    if not feedback:
        return False
    score = feedback.get("score")
    return feedback.get("rating") == "down" or (isinstance(score, (int, float)) and score < 0)


def is_flagged(feedback: dict) -> bool:
    return bool(feedback and feedback.get("flagged"))


def matches(filters: dict, trace: dict) -> bool:
    if not filters:
        return True
    if filters.get("source") and trace.get("source") != filters["source"]:
        return False
    attrs = trace.get("attributes") or {}
    for k, v in (filters.get("attributes") or {}).items():
        if attrs.get(k) != v:
            return False
    if filters.get("has_error") is not None and bool(attrs.get("has_error")) != bool(
        filters["has_error"]
    ):
        return False
    return True


def queue(conn, project_id, trace_id, reason: str, priority: int) -> bool:
    row = conn.execute(
        "INSERT INTO annotation_queue (project_id, trace_id, reason, priority) VALUES (%s,%s,%s,%s) "
        "ON CONFLICT DO NOTHING RETURNING id",
        (project_id, trace_id, reason, priority),
    ).fetchone()
    return bool(row)


def _rule_evaluators(rules: list[dict]) -> list[str]:
    return sorted({str(e) for r in rules for e in r["evaluator_ids"]})


def on_feedback(conn, project_id, trace: dict) -> list[str]:
    """Called when feedback lands: flagged/negative traces are always kept and evaluated."""
    fb, reasons = trace.get("feedback") or {}, []
    if is_flagged(fb):
        queue(conn, project_id, trace["id"], "flagged", 10)
        reasons.append("flagged")
    if is_negative(fb):
        queue(conn, project_id, trace["id"], "negative_feedback", 8)
        reasons.append("negative_feedback")
    if reasons:
        rules = conn.execute(
            "SELECT * FROM online_rules WHERE project_id=%s AND enabled", (project_id,)
        ).fetchall()
        evs = _rule_evaluators(rules)
        if evs:
            jobs.enqueue(
                conn,
                "online.evaluate",
                {"trace_id": str(trace["id"]), "evaluator_ids": evs, "reasons": reasons},
                project_id,
                dedupe_key=f"online.fb:{trace['id']}:{','.join(reasons)}",
            )
    return reasons


def process_new_traces(limit: int = 500, rng: Any = None) -> dict:
    rng = rng or random.SystemRandom()
    stats = {"seen": 0, "evaluate": 0, "queued": 0}
    with db.tx() as conn:
        traces = conn.execute(
            "SELECT * FROM traces WHERE sampled_at IS NULL ORDER BY created_at "
            "LIMIT %s FOR UPDATE SKIP LOCKED",
            (limit,),
        ).fetchall()
        rules_by_project: dict[Any, list[dict]] = defaultdict(list)
        settings: dict[Any, dict] = {}
        pids = list({t["project_id"] for t in traces})
        if pids:
            for r in conn.execute(
                "SELECT * FROM online_rules WHERE project_id = ANY(%s::uuid[]) AND enabled", (pids,)
            ):
                rules_by_project[r["project_id"]].append(r)
            for p in conn.execute(
                "SELECT id, settings FROM projects WHERE id = ANY(%s::uuid[])", (pids,)
            ):
                settings[p["id"]] = p["settings"] or {}
        capped: dict[Any, bool] = {}  # per project, checked once per batch
        for t in traces:
            stats["seen"] += 1
            pid, fb = t["project_id"], t["feedback"] or {}
            if pid not in capped:
                try:
                    spend.check(pid, conn=conn)
                    capped[pid] = False
                except spend.SpendCapExceeded:
                    capped[pid] = True
            rules = [r for r in rules_by_project[pid] if matches(r["filters"], t)]
            ev_ids: list[str] = []
            reasons = []
            if is_flagged(fb) or is_negative(fb):
                ev_ids = _rule_evaluators(rules_by_project[pid])
                reasons.append("flagged" if is_flagged(fb) else "negative_feedback")
            else:
                picked = [r for r in rules if rng.random() < r["sample_rate"]]
                ev_ids = _rule_evaluators(picked)
            if ev_ids and capped[pid]:
                ev_ids = []  # at the spending cap: keep the trace and the human queue, skip the judge
            if ev_ids:
                jobs.enqueue(
                    conn,
                    "online.evaluate",
                    {
                        "trace_id": str(t["id"]),
                        "evaluator_ids": ev_ids,
                        "reasons": reasons or ["random"],
                    },
                    pid,
                    dedupe_key=f"online:{t['id']}",
                )
                stats["evaluate"] += 1
            share = max(
                RANDOM_ANNOTATION_SHARE,
                float(settings.get(pid, {}).get("annotation_random_rate", 0)),
            )
            if is_flagged(fb):
                stats["queued"] += queue(conn, pid, t["id"], "flagged", 10)
            if is_negative(fb):
                stats["queued"] += queue(conn, pid, t["id"], "negative_feedback", 8)
            if rng.random() < share:
                stats["queued"] += queue(conn, pid, t["id"], "random", 1)
            conn.execute("UPDATE traces SET sampled_at = now() WHERE id=%s", (t["id"],))
    return stats


def evaluate_trace(payload: dict) -> int:
    with db.tx() as conn:
        t = conn.execute("SELECT * FROM traces WHERE id=%s", (payload["trace_id"],)).fetchone()
        if not t:
            return 0
        try:
            spend.check(t["project_id"], conn=conn)
        except spend.SpendCapExceeded:
            # Online evaluation is best effort: skip rather than retry a job that cannot succeed.
            log.warning("online evaluation skipped, spend cap reached project=%s", t["project_id"])
            return 0
        rows = conn.execute(
            "SELECT * FROM evaluators WHERE project_id=%s AND id = ANY(%s::uuid[]) "
            "AND status <> 'retired'",
            (t["project_id"], payload.get("evaluator_ids", [])),
        ).fetchall()
    built = []
    for row in rows:
        try:
            ev = ea.build(ea.spec_from_row(row))
        except ea.BuildError as exc:
            log.warning("online evaluator %s skipped: %s", row["name"], exc)
            continue
        if getattr(ev, "requires_reference", False):
            continue  # online evaluation is reference-free only
        built.append((row, ev))
    if not built:
        return 0
    case_d, obs_d = trace_to_case_obs(t)
    results = ea.run_cascade(
        built, ea.make_case(case_d), ea.make_observation(obs_d), ea.make_context(), False
    )
    with db.tx() as conn:
        conn.execute(
            "DELETE FROM eval_results WHERE trace_id=%s AND run_id IS NULL AND evaluator_id = ANY(%s::uuid[])",
            (t["id"], [r["id"] for r, _ in results]),
        )
        conn.cursor().executemany(
            "INSERT INTO eval_results (project_id, trace_id, evaluator_id, label, score, explanation, gating, "
            "cost_usd, latency_ms, metadata) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            [
                (
                    t["project_id"],
                    t["id"],
                    row["id"],
                    res["label"],
                    res["score"],
                    res["explanation"],
                    res["gating"],
                    res["cost_usd"],
                    res["latency_ms"],
                    db.J(jsonable_encoder(res["metadata"])),
                )
                for row, res in results
            ],
        )
        spend.record(conn, t["project_id"], sum(res["cost_usd"] or 0 for _, res in results))
    span = (t["root_span"] or {}).get("span_id")
    otel_export.export_results([(res, t["trace_id"], span) for _, res in results])
    return len(results)


@jobs.handler("online.evaluate")
def handle(job: dict) -> None:
    evaluate_trace(job["payload"])
