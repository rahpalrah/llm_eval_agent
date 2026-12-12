"""Judge calibration against human labels (dev/test splits), bias-corrected rates."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any

from app import db
from app.errors import ApiError
from app.services import engine_adapter as ea
from app.services import jobs, spend
from app.services.otlp_map import trace_to_case_obs

DEFAULT_TARGETS = {"kappa": 0.6, "tpr": 0.8, "tnr": 0.8}


def assign_split(item_ref: dict) -> str:
    """Deterministic 40/30/30 train/dev/test split so re-labelling never leaks across splits."""
    h = (
        int(
            hashlib.sha256(json.dumps(item_ref, sort_keys=True, default=str).encode()).hexdigest(),
            16,
        )
        % 10
    )
    return "train" if h < 4 else "dev" if h < 7 else "test"


def resolve_item_ref(conn, project_id, ref: dict) -> tuple[dict, dict]:
    if "case" in ref and "observation" in ref:
        return {**ref["case"]}, {**ref["observation"]}
    if ref.get("trace_id"):
        t = conn.execute(
            "SELECT * FROM traces WHERE project_id=%s AND (id::text=%s OR trace_id=%s)",
            (project_id, str(ref["trace_id"]), str(ref["trace_id"])),
        ).fetchone()
        if not t:
            raise LookupError(f"trace {ref['trace_id']} not found")
        return trace_to_case_obs(t)
    if ref.get("run_id") and ref.get("item_id"):
        row = conn.execute(
            "SELECT i.*, d.sealed, o.observation FROM run_observations o "
            "JOIN dataset_items i ON i.id=o.item_id JOIN dataset_versions v ON v.id=i.dataset_version_id "
            "JOIN datasets d ON d.id=v.dataset_id "
            "WHERE o.project_id=%s AND o.run_id=%s AND o.item_id=%s AND o.epoch=%s",
            (project_id, ref["run_id"], ref["item_id"], int(ref.get("epoch", 0))),
        ).fetchone()
        if not row or row["sealed"]:
            raise LookupError("run observation not found")
        return (
            {
                "id": row["external_id"],
                "input": row["input"],
                "reference": row["reference"],
                "context": row["context"],
                "metadata": row["metadata"],
            },
            row["observation"],
        )
    raise ValueError(
        "item_ref must contain {trace_id}, {run_id,item_id[,epoch]} or {case, observation}"
    )


def _num(x: Any) -> float | None:
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else float(x)


def calibrate(
    project_id, evaluator_id, split: str, targets: dict | None, job_id: str | None = None
) -> dict:
    """job_id makes the call idempotent: a re-claimed job returns its earlier calibration."""
    if job_id:
        prior = db.fetchone("SELECT * FROM calibrations WHERE job_id=%s", (job_id,))
        if prior:
            return prior
    spend.check(project_id)
    targets = {**DEFAULT_TARGETS, **(targets or {})}
    with db.tx() as conn:
        ev = conn.execute(
            "SELECT * FROM evaluators WHERE project_id=%s AND id=%s", (project_id, evaluator_id)
        ).fetchone()
        if not ev:
            raise LookupError("evaluator not found")
        labels = conn.execute(
            "SELECT * FROM calibration_labels WHERE project_id=%s AND split=%s AND ("
            " evaluator_id IN (SELECT id FROM evaluators WHERE project_id=%s AND name=%s)"
            " OR (%s::uuid IS NOT NULL AND failure_mode_id = %s::uuid))",
            (
                project_id,
                split,
                project_id,
                ev["name"],
                ev["failure_mode_id"],
                ev["failure_mode_id"],
            ),
        ).fetchall()
        resolved = []
        for lab in labels:
            try:
                resolved.append((lab, *resolve_item_ref(conn, project_id, lab["item_ref"])))
            except (LookupError, ValueError):
                resolved.append((lab, None, None))
    if not labels:
        raise ApiError(
            422,
            "no_labels",
            f"No human labels in split '{split}' for this evaluator or its failure mode",
        )
    # Labels are written for this judge, so evaluate every one of them: an applies_to scope
    # (e.g. {"cluster": ["rag_qa"]}) would otherwise skip labels from other clusters.
    spec = ea.spec_from_row(ev)
    spec["params"] = {k: v for k, v in spec["params"].items() if k != "applies_to"}
    evaluator = ea.build(spec)
    ctx = ea.make_context()
    pairs, errors, unresolved, paid = [], 0, 0, 0.0
    for lab, case_d, obs_d in resolved:
        if case_d is None:
            unresolved += 1
            continue
        res = ea.safe_evaluate(evaluator, ea.make_case(case_d), ea.make_observation(obs_d), ctx)
        paid += float(getattr(res, "cost_usd", 0) or 0)
        if res.label in ("pass", "fail"):
            pairs.append((bool(lab["human_label"]), res.label == "pass"))
        else:
            errors += 1
    if not pairs:
        if paid:
            with db.tx() as conn:
                spend.record(conn, project_id, paid)
        raise ApiError(
            422,
            "no_usable_labels",
            "No labelled item could be evaluated",
            {"errors": errors, "unresolved": unresolved},
        )
    metrics = ea.evaluate_judge(pairs)
    metrics = {
        k: (_num(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v)
        for k, v in metrics.items()
    }
    metrics.update({"n_labels": len(labels), "n_errors": errors, "n_unresolved": unresolved})
    passed = (
        metrics.get("kappa") is not None
        and metrics["kappa"] >= targets["kappa"]
        and metrics.get("tpr") is not None
        and metrics["tpr"] >= targets["tpr"]
        and metrics.get("tnr") is not None
        and metrics["tnr"] >= targets["tnr"]
    )
    with db.tx() as conn:
        row = conn.execute(
            "INSERT INTO calibrations (project_id, evaluator_id, evaluator_version, split, metrics, "
            "passed, targets, job_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (job_id) WHERE job_id IS NOT NULL DO NOTHING RETURNING *",
            (
                project_id,
                evaluator_id,
                ev["version"],
                split,
                db.J(metrics),
                passed,
                db.J(targets),
                job_id,
            ),
        ).fetchone()
        if row is None:  # a concurrent twin of this job stored it first (and was billed for it)
            row = conn.execute("SELECT * FROM calibrations WHERE job_id=%s", (job_id,)).fetchone()
        else:
            spend.record(conn, project_id, paid)
    return row


@jobs.handler("calibration.run")
def handle(job: dict) -> None:
    p = job["payload"]
    calibrate(
        job["project_id"],
        p["evaluator_id"],
        p.get("split", "dev"),
        p.get("targets"),
        job_id=str(job["id"]),
    )
