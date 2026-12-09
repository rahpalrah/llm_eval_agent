"""L6 jobs: advisor (nightly), learner (daily), watch (weekly). The loop proposes; humans promote.

Sealed holdout datasets are invisible here: every query below joins datasets and excludes `sealed`.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime
from typing import Any

import psycopg.errors
from fastapi.encoders import jsonable_encoder

from app import audit, db
from app.services import events, jobs, target_client

log = logging.getLogger("evalplane.l6")
SYSTEM_ACTOR = "system:l6"


def _l6():
    import evalplane_engine.l6.advisor as advisor
    import evalplane_engine.l6.learner as learner

    return advisor, learner


def visible_runs(conn, project_id, limit: int = 200) -> list[dict]:
    """Succeeded runs on NON-sealed datasets, newest first."""
    return conn.execute(
        "SELECT r.*, d.name AS dataset_name, d.id AS dataset_id FROM runs r "
        "JOIN dataset_versions v ON v.id=r.dataset_version_id JOIN datasets d ON d.id=v.dataset_id "
        "WHERE r.project_id=%s AND r.status='succeeded' AND NOT d.sealed ORDER BY r.created_at DESC LIMIT %s",
        (project_id, limit),
    ).fetchall()


def next_rec_key(conn, project_id) -> str:
    ym = datetime.now(UTC).strftime("%Y-%m")
    n = conn.execute(
        "SELECT count(*) AS n FROM recommendations WHERE project_id=%s AND rec_key LIKE %s",
        (project_id, f"REC-{ym}-%"),
    ).fetchone()["n"]
    return f"REC-{ym}-{n + 1:04d}"


def insert_recommendation(
    conn, project_id, draft: dict, extra_evidence: dict | None = None
) -> dict | None:
    """Insert a draft unless an open (proposed) one with the same trigger+target exists."""
    if conn.execute(
        "SELECT 1 FROM recommendations WHERE project_id=%s AND trigger=%s AND target=%s "
        "AND status='proposed'",
        (project_id, draft["trigger"], str(draft["target"])),
    ).fetchone():
        return None
    evidence = {**(draft.get("evidence") or {}), **(extra_evidence or {})}
    for _ in range(5):
        key = next_rec_key(conn, project_id)
        try:
            with conn.transaction():
                row = conn.execute(
                    "INSERT INTO recommendations (project_id, rec_key, trigger, target, change, why, evidence, "
                    "expected_impact, risk, confidence, reversible, loosens) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *",
                    (
                        project_id,
                        key,
                        draft["trigger"],
                        str(draft["target"]),
                        db.J(jsonable_encoder(draft["change"])),
                        draft["why"],
                        db.J(jsonable_encoder(evidence)),
                        draft.get("expected_impact", ""),
                        draft.get("risk", ""),
                        draft.get("confidence", "medium"),
                        bool(draft.get("reversible", True)),
                        bool(draft.get("loosens", False)),
                    ),
                ).fetchone()
            break
        except psycopg.errors.UniqueViolation:
            continue
    else:
        return None
    audit.log(
        conn,
        project_id,
        SYSTEM_ACTOR,
        "recommendation.create",
        "recommendation",
        row["id"],
        None,
        row,
    )
    events.emit(
        conn,
        project_id,
        "recommendation.created",
        {
            "id": str(row["id"]),
            "rec_key": row["rec_key"],
            "trigger": row["trigger"],
            "target": row["target"],
        },
    )
    return row


def build_advisor_metrics(conn, project_id) -> dict:
    metrics: dict[str, Any] = {}
    cals = conn.execute(
        "SELECT c.*, e.name AS ev_name FROM calibrations c JOIN evaluators e ON e.id=c.evaluator_id "
        "WHERE c.project_id=%s ORDER BY c.created_at",
        (project_id,),
    ).fetchall()
    by_name: dict[str, list[dict]] = {}
    for c in cals:
        by_name.setdefault(c["ev_name"], []).append(c)
    drop = []
    for name, lst in by_name.items():
        cur, base = lst[-1], (lst[-2] if len(lst) > 1 else None)
        m = cur["metrics"]
        drop.append(
            {
                "evaluator": name,
                "tpr": m.get("tpr"),
                "tnr": m.get("tnr"),
                "kappa": m.get("kappa"),
                "kappa_target": (cur["targets"] or {}).get("kappa", 0.6),
                "n": m.get("n", 0),
                "baseline_tpr": base["metrics"].get("tpr") if base else None,
                "baseline_tnr": base["metrics"].get("tnr") if base else None,
            }
        )
    if drop:
        metrics["judge_calibration_drop"] = drop
    ev = conn.execute(
        "SELECT e.*, (SELECT count(*) FROM calibrations c WHERE c.evaluator_id=e.id) AS ncal "
        "FROM evaluators e WHERE e.project_id=%s AND e.layer='L3' AND e.status <> 'retired'",
        (project_id,),
    ).fetchall()
    changes = [
        {"kind": "judge", "target": e["name"], "calibrated_after": e["ncal"] > 0}
        for e in ev
        if e["version"] > 1
    ]
    if changes:
        metrics["revalidate_after_change"] = {"changes": changes}
    runs = visible_runs(conn, project_id)
    by_ds: dict[str, list[dict]] = {}
    for r in reversed(runs):
        by_ds.setdefault(r["dataset_name"], []).append(r)
    sat, gap = [], []
    for name, rs in by_ds.items():
        rates = [
            r["summary"].get("pass_all_rate")
            for r in rs
            if r["summary"].get("pass_all_rate") is not None
        ]
        if rates:
            sat.append({"suite": name, "pass_rates": rates})
        p1, pk, kmax = [], [], 1
        for r in rs:
            hat = r["summary"].get("pass_hat_k") or {}
            if "1" in hat and len(hat) > 1:
                k = max(int(x) for x in hat)
                p1.append(hat["1"])
                pk.append(hat[str(k)])
                kmax = k
        if len(p1) >= 3:
            gap.append({"suite": name, "pass1_series": p1, "passk_series": pk, "k": kmax})
    if sat:
        metrics["suite_saturated"] = sat
    if gap:
        metrics["passk_gap_widening"] = gap
    settings = (
        conn.execute("SELECT settings FROM projects WHERE id=%s", (project_id,)).fetchone()[
            "settings"
        ]
        or {}
    )
    budgets = settings.get("budgets") or {}
    if budgets and runs:
        s = runs[0]["summary"]
        obs: dict[str, Any] = {}
        if (s.get("latency_ms") or {}).get("mean") is not None:
            obs["latency_ms"] = s["latency_ms"]["mean"]
        if s.get("n_items"):
            obs["cost_usd"] = (s.get("cost_usd") or {}).get("total", 0) / max(
                1, s["n_items"] * s.get("epochs", 1)
            )
        metrics["budget_overrun"] = {
            "budgets": {
                k: {"observed": obs.get(k), "limit": v} for k, v in budgets.items() if k in obs
            }
        }
    return metrics


def run_advisor_for_project(project_id) -> list[dict]:
    advisor, learner = _l6()
    with db.tx() as conn:
        metrics = build_advisor_metrics(conn, project_id)
        recs = advisor.run_advisor(metrics)
        created = [r for d in recs if (r := insert_recommendation(conn, project_id, d))]
        # structural novelty (new tools) from recent traces vs earlier ones
        created += _novelty(conn, project_id, learner, advisor)
    return created


def _tools(row: dict) -> list[str]:
    return [
        s["tool"]["name"] for s in (row["spans"] or []) if isinstance(s, dict) and s.get("tool")
    ]


def _novelty(conn, project_id, learner, advisor) -> list[dict]:
    recent = conn.execute(
        "SELECT * FROM traces WHERE project_id=%s AND created_at > now() - interval '7 days'",
        (project_id,),
    ).fetchall()
    older = conn.execute(
        "SELECT spans FROM traces WHERE project_id=%s AND created_at <= now() - interval '7 days' "
        "ORDER BY created_at DESC LIMIT 2000",
        (project_id,),
    ).fetchall()
    if not recent or not older:
        return []
    known = sorted({t for r in older for t in _tools(r)})
    nov = learner.detect_novelty(
        [
            {
                "tools": _tools(r),
                "span_types": sorted(
                    {s.get("kind") for s in r["spans"] if isinstance(s, dict) and s.get("kind")}
                ),
            }
            for r in recent
        ],
        known_tools=known,
        known_span_types=sorted(
            {
                s.get("kind")
                for r in older
                for s in r["spans"]
                if isinstance(s, dict) and s.get("kind")
            }
        ),
    )
    drafts = advisor.run_advisor({"new_tool_or_span_type": nov})
    return [r for d in drafts if (r := insert_recommendation(conn, project_id, d))]


def run_learner_for_project(project_id) -> list[dict]:
    _, learner = _l6()
    out = []
    with db.tx() as conn:
        # failing or flagged traces; sealed datasets cannot contribute (traces are never dataset items)
        rows = conn.execute(
            "SELECT DISTINCT t.* FROM traces t WHERE t.project_id=%s AND t.created_at > now() - interval '30 days' AND ("
            " t.feedback->>'flagged' = 'true' OR t.feedback->>'rating' = 'down' OR EXISTS ("
            "  SELECT 1 FROM eval_results r WHERE r.trace_id=t.id AND r.label='fail')) LIMIT 500",
            (project_id,),
        ).fetchall()
        if not rows:
            return []
        traces = [
            {
                "id": str(t["id"]),
                "text": f"{_s(t['input'])} {_s(t['output'])}".strip(),
                "day": t["created_at"].date(),
                "usage": (t["attributes"] or {}).get("usage") or {},
                "tools": _tools(t),
            }
            for t in rows
        ]
        fms = conn.execute(
            "SELECT key, name, definition, status FROM failure_modes WHERE project_id=%s",
            (project_id,),
        ).fetchall()
        taxonomy = [
            {"key": f["key"], "name": f["name"], "examples": [f["definition"] or f["name"]]}
            for f in fms
            if f["status"] in ("accepted", "candidate")
        ]
        emitted = conn.execute(
            "SELECT count(*) AS n FROM failure_modes WHERE project_id=%s AND status='candidate' "
            "AND created_at > now() - interval '7 days'",
            (project_id,),
        ).fetchone()["n"]
        cands = learner.find_candidates(
            traces, taxonomy, existing_keys=[f["key"] for f in fms], emitted_this_week=emitted
        )
        for c in cands:
            fm = conn.execute(
                "INSERT INTO failure_modes (project_id, key, name, definition, pass_criterion, status, example_trace_ids) "
                "VALUES (%s,%s,%s,%s,%s,'candidate',%s) ON CONFLICT (project_id, key) DO NOTHING RETURNING *",
                (
                    project_id,
                    c["key"],
                    c["name"],
                    c["definition"],
                    c["pass_criterion"],
                    db.J(c["example_trace_ids"]),
                ),
            ).fetchone()
            if not fm:
                continue
            audit.log(
                conn,
                project_id,
                SYSTEM_ACTOR,
                "failure_mode.candidate",
                "failure_mode",
                fm["id"],
                None,
                fm,
            )
            insert_recommendation(
                conn,
                project_id,
                {
                    "trigger": "novel_failure_mode",
                    "target": c["key"],
                    "change": "Review the candidate failure mode; accept it to start labelling and create the drafted evaluator in shadow.",
                    "why": c["definition"],
                    "evidence": {
                        "candidate": {k: v for k, v in c.items() if k != "evaluator_draft"},
                        "evaluator_draft": c.get("evaluator_draft"),
                        "failure_mode_id": str(fm["id"]),
                    },
                    "expected_impact": "Covers a recurring failure that no evaluator measures.",
                    "risk": "Low: draft evaluator starts in shadow.",
                    "confidence": "medium",
                    "reversible": True,
                    "loosens": False,
                },
            )
            out.append(fm)
    return out


def _s(v) -> str:
    if v is None:
        return ""
    return v if isinstance(v, str) else __import__("json").dumps(v, default=str)


def run_watch_for_project(project_id) -> int:
    advisor, _ = _l6()
    changes = []
    with db.tx() as conn:
        items = conn.execute(
            "SELECT * FROM watch_items WHERE project_id=%s", (project_id,)
        ).fetchall()
    for it in items:
        try:
            status, body, _ = target_client.http_request("GET", it["url"], timeout_s=15)
            digest = hashlib.sha256(body).hexdigest() if status < 400 else None
        except (target_client.SSRFBlocked, target_client.TargetError) as exc:
            log.warning("watch %s failed: %s", it["name"], exc)
            digest = None
        with db.tx() as conn:
            if digest and it["last_hash"] and digest != it["last_hash"]:
                changes.append({"name": it["name"], "url": it["url"]})
            conn.execute(
                "UPDATE watch_items SET last_checked_at=now(), last_hash=COALESCE(%s, last_hash) WHERE id=%s",
                (digest, it["id"]),
            )
    n = 0
    if changes:
        with db.tx() as conn:
            for d in advisor.run_advisor({"external_watch_change": {"watch_changes": changes}}):
                n += bool(insert_recommendation(conn, project_id, d))
    return n


@jobs.handler("l6.advisor")
def handle_advisor(job: dict) -> None:
    run_advisor_for_project(job["project_id"])


@jobs.handler("l6.learner")
def handle_learner(job: dict) -> None:
    run_learner_for_project(job["project_id"])


@jobs.handler("l6.watch")
def handle_watch(job: dict) -> None:
    run_watch_for_project(job["project_id"])
