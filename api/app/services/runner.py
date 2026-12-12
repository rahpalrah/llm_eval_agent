"""run.execute: dataset version items x epochs -> observations -> L1..L4 cascade -> eval_results -> summary."""

from __future__ import annotations

import concurrent.futures
import logging
import statistics
from collections import defaultdict
from typing import Any

from fastapi.encoders import jsonable_encoder

from app import crypto, db
from app.services import engine_adapter as ea
from app.services import events, jobs, otel_export, spend, target_client

log = logging.getLogger("evalplane.runner")
CHUNK = 32


def case_dict(item: dict) -> dict:
    return {
        "id": item["external_id"],
        "input": item["input"],
        "reference": item["reference"],
        "context": item["context"] or [],
        "metadata": item["metadata"] or {},
    }


def load_secret_headers(conn, project_id, ref: str | None) -> dict:
    if not ref:
        return {}
    row = conn.execute(
        "SELECT value_enc FROM project_secrets WHERE project_id=%s AND name=%s", (project_id, ref)
    ).fetchone()
    if not row:
        raise LookupError(f"secret '{ref}' not found")
    import json

    return json.loads(crypto.decrypt(row["value_enc"]))


RESULT_COLS = "label, score, explanation, gating, cost_usd, latency_ms, metadata"


def _stored_results(conn, run_id, item_ids) -> dict[tuple, dict[Any, dict]]:
    """Already-scored results of this run, {(item_id, epoch): {evaluator_id: result}}.

    A job that is re-claimed (lock timeout) or run by two replicas must not re-spend judge calls
    or store a second copy, so every chunk first looks at what the run already holds.
    """
    out: dict[tuple, dict[Any, dict]] = defaultdict(dict)
    for r in conn.execute(
        f"SELECT item_id, epoch, evaluator_id, {RESULT_COLS} FROM eval_results "
        "WHERE run_id=%s AND item_id = ANY(%s::uuid[])",
        (run_id, list(item_ids)),
    ):
        out[(r["item_id"], r["epoch"])][r["evaluator_id"]] = {
            k: r[k] for k in RESULT_COLS.split(", ")
        }
    return out


def _scored(stored: dict, pair: tuple, ev_ids: set) -> bool:
    return ev_ids <= set(stored.get((pair[0]["id"], pair[1]), {}))


def _fail_run(run_id, message: str, reason: str | None = None) -> None:
    """Fail the run. `reason` is a machine-readable code (summary.reason) clients can act on."""
    detail = {"error": message, **({"reason": reason} if reason else {})}
    with db.tx() as conn:
        conn.execute(
            "UPDATE runs SET status='failed', finished_at=now(), summary = summary || %s "
            "WHERE id=%s AND status IN ('queued','running')",
            (db.J(detail), run_id),
        )
        run = conn.execute("SELECT project_id FROM runs WHERE id=%s", (run_id,)).fetchone()
        events.emit(
            conn,
            run["project_id"],
            "run.completed",
            {"run_id": str(run_id), "status": "failed", **detail},
        )


def execute_run(run_id) -> None:
    with db.tx() as conn:
        run = conn.execute(
            "SELECT r.*, d.sealed FROM runs r JOIN dataset_versions v ON v.id=r.dataset_version_id "
            "JOIN datasets d ON d.id=v.dataset_id WHERE r.id=%s FOR UPDATE OF r",
            (run_id,),
        ).fetchone()
        if not run or run["status"] in ("cancelled", "succeeded", "failed"):
            return
        conn.execute(
            "UPDATE runs SET status='running', started_at=COALESCE(started_at, now()) WHERE id=%s",
            (run_id,),
        )
        pid, cfg = run["project_id"], run["config"] or {}
        ev_rows = conn.execute(
            "SELECT * FROM evaluators WHERE project_id=%s AND id = ANY(%s::uuid[])",
            (pid, cfg.get("evaluator_ids", [])),
        ).fetchall()
        items = conn.execute(
            "SELECT * FROM dataset_items WHERE dataset_version_id=%s ORDER BY created_at, id",
            (run["dataset_version_id"],),
        ).fetchall()
        supplied = {
            (r["item_id"], r["epoch"]): r["observation"]
            for r in conn.execute(
                "SELECT item_id, epoch, observation FROM run_observations WHERE run_id=%s",
                (run_id,),
            )
        }
        target = cfg.get("target")
        try:
            headers = load_secret_headers(conn, pid, (target or {}).get("headers_secret_ref"))
        except (LookupError, ValueError) as exc:
            headers = None
            header_err = str(exc)
    if target and headers is None:
        return _fail_run(run_id, header_err)
    if not ev_rows:
        return _fail_run(run_id, "no evaluators resolved for run")
    try:
        built = [(row, ea.build(ea.spec_from_row(row))) for row in ev_rows]
    except ea.BuildError as exc:
        return _fail_run(run_id, f"evaluator build failed: {exc}")

    epochs, sut_family, short_circuit = (
        run["epochs"],
        cfg.get("sut_family"),
        cfg.get("short_circuit", True),
    )
    ctx = ea.make_context(sut_family)
    pairs = [(it, e) for it in items for e in range(epochs)]
    records: list[dict] = []
    obs_costs: list[float] = []
    latencies: list[float] = []
    missing: list[str] = []
    target_errors = 0
    export_items: list[tuple[dict, str | None, str | None]] = []

    def fetch(pair):
        item, epoch = pair
        payload = {
            "run_id": str(run_id),
            "item_id": str(item["id"]),
            "epoch": epoch,
            "case": case_dict(item),
            "mode": target.get("mode", "single"),
        }
        hdrs = {**headers, "X-EvalPlane-Run-Id": str(run_id)}
        timeout = float(target.get("timeout_s", 30))
        if payload["mode"] == "multiturn":
            return target_client.call_target_multiturn(
                target["url"], hdrs, payload, timeout, max_turns=int(cfg.get("max_turns", 8))
            )
        return target_client.call_target(target["url"], hdrs, payload, timeout)

    for start in range(0, len(pairs), CHUNK):
        chunk = pairs[start : start + CHUNK]
        with db.tx() as conn:
            st = conn.execute("SELECT status FROM runs WHERE id=%s", (run_id,)).fetchone()["status"]
            stored = _stored_results(conn, run_id, {p[0]["id"] for p in chunk})
        if st == "cancelled":
            return
        try:
            # Stop before judge calls once the cap is reached. Results scored so far stay stored
            # and a resume skips them (003 idempotency), so nothing is paid for twice.
            spend.check(pid)
        except spend.SpendCapExceeded as exc:
            return _fail_run(run_id, exc.message, "spend_cap_exceeded")
        ev_ids = {row["id"] for row, _ in built}

        fetched: dict[tuple, Any] = {}
        if target:
            need = [
                p
                for p in chunk
                if (p[0]["id"], p[1]) not in supplied and not _scored(stored, p, ev_ids)
            ]
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=int(cfg.get("concurrency", 4))
            ) as pool:
                futs = {pool.submit(fetch, p): p for p in need}
                for fut, p in futs.items():
                    try:
                        fetched[(p[0]["id"], p[1])] = fut.result()
                    except Exception as exc:  # noqa: BLE001
                        fetched[(p[0]["id"], p[1])] = exc
        out_rows, new_obs = [], []
        for item, epoch in chunk:
            key = (item["id"], epoch)
            obs = supplied.get(key)
            if obs is None and not target:
                obs = supplied.get((item["id"], 0))
            fetch_err = None
            if obs is None and target:
                got = fetched.get(key)
                if isinstance(got, Exception):
                    fetch_err = f"{type(got).__name__}: {got}"
                    target_errors += 1
                else:
                    obs = got
                    new_obs.append((pid, run_id, item["id"], epoch, db.J(jsonable_encoder(obs))))
            if _scored(stored, (item, epoch), ev_ids):
                # already scored (reclaimed or duplicated job): reuse the stored results, make no
                # evaluator call and store nothing, but still count them in the summary
                have = stored[key]
                results = [(row, have[row["id"]]) for row, _ in built]
                if obs is not None:
                    obs_costs.append(float((obs.get("usage") or {}).get("cost_usd") or 0))
                    if (obs.get("usage") or {}).get("latency_ms") is not None:
                        latencies.append(float(obs["usage"]["latency_ms"]))
                elif target and str(results[0][1]["explanation"]).startswith("target call failed"):
                    target_errors += 1
                for row, res in results:
                    records.append({"item": item["id"], "epoch": epoch, "row": row, "res": res})
                continue
            if obs is None and fetch_err is None:
                missing.append(f"{item['external_id']}#{epoch}")
                continue
            if fetch_err:
                results = [
                    (
                        row,
                        {
                            "evaluator": row["name"],
                            "evaluator_version": str(row["version"]),
                            "layer": row["layer"],
                            "label": "error",
                            "score": None,
                            "explanation": f"target call failed: {fetch_err}",
                            "gating": False,
                            "cost_usd": 0.0,
                            "latency_ms": 0.0,
                            "metadata": {},
                        },
                    )
                    for row, _ in built
                ]
                obs = {}
            else:
                usage = obs.get("usage") or {}
                obs_costs.append(float(usage.get("cost_usd") or 0))
                if usage.get("latency_ms") is not None:
                    latencies.append(float(usage["latency_ms"]))
                case = ea.make_case(case_dict(item), sut_family)
                results = ea.run_cascade(built, case, ea.make_observation(obs), ctx, short_circuit)
            for row, res in results:
                meta = dict(res.get("metadata") or {})
                if obs.get("trace_id"):
                    meta["otel_trace_id"], meta["otel_span_id"] = (
                        obs.get("trace_id"),
                        obs.get("span_id"),
                    )
                out_rows.append(
                    (
                        pid,
                        run_id,
                        item["id"],
                        epoch,
                        row["id"],
                        res["label"],
                        res["score"],
                        res["explanation"],
                        res["gating"],
                        res["cost_usd"],
                        res["latency_ms"],
                        db.J(jsonable_encoder(meta)),
                    )
                )
                records.append({"item": item["id"], "epoch": epoch, "row": row, "res": res})
                export_items.append((res, obs.get("trace_id"), obs.get("span_id")))
        with db.tx() as conn:
            if new_obs:
                conn.cursor().executemany(
                    "INSERT INTO run_observations (project_id, run_id, item_id, epoch, observation) "
                    "VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                    new_obs,
                )
            if out_rows:
                # Bill only the rows this transaction really inserted: a twin job that lost the
                # ON CONFLICT race (or a replayed chunk) must not count the same call twice.
                inserted_cost = 0.0
                for row_values in out_rows:
                    got = conn.execute(
                        "INSERT INTO eval_results (project_id, run_id, item_id, epoch, evaluator_id, "
                        "label, score, explanation, gating, cost_usd, latency_ms, metadata) VALUES "
                        "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                        "ON CONFLICT (run_id, item_id, epoch, evaluator_id) "
                        "WHERE run_id IS NOT NULL AND item_id IS NOT NULL DO NOTHING "
                        "RETURNING cost_usd",
                        row_values,
                    ).fetchone()
                    if got:
                        inserted_cost += got["cost_usd"]
                spend.record(conn, pid, inserted_cost)
            conn.execute(
                "UPDATE runs SET summary = summary || %s WHERE id=%s",
                (
                    db.J(
                        {"progress": {"done": min(start + CHUNK, len(pairs)), "total": len(pairs)}}
                    ),
                    run_id,
                ),
            )

    summary = summarize(records, epochs, len(items), obs_costs, latencies)
    summary["missing_observations"] = missing
    summary["target_errors"] = target_errors
    status = "succeeded" if records else "failed"
    if not records:
        summary["error"] = "no observations were available to evaluate"
    with db.tx() as conn:
        done = conn.execute(
            "UPDATE runs SET status=%s, summary=%s, finished_at=now() "
            "WHERE id=%s AND status='running' RETURNING id",
            (status, db.J(jsonable_encoder(summary)), run_id),
        ).fetchone()
        if done:
            events.emit(
                conn,
                pid,
                "run.completed",
                {"run_id": str(run_id), "status": status, "summary": summary},
            )
    if done and not run["sealed"]:
        otel_export.export_results(export_items)


def _considered(records: list[dict]) -> list[dict]:
    gating = [r for r in records if r["res"]["gating"] and r["res"]["label"] != "skip"]
    if gating:
        return gating
    return [r for r in records if r["row"]["layer"] != "L2" and r["res"]["label"] != "skip"]


def summarize(
    records: list[dict], epochs: int, n_items: int, obs_costs: list[float], latencies: list[float]
) -> dict:
    by_ev: dict[Any, list[dict]] = defaultdict(list)
    for r in records:
        by_ev[r["row"]["id"]].append(r)
    evaluators: dict[str, dict] = {}
    for rows in by_ev.values():
        row = rows[0]["row"]
        labels = [r["res"]["label"] for r in rows]
        p, f = labels.count("pass"), labels.count("fail")
        scores = [r["res"]["score"] for r in rows if r["res"]["score"] is not None]
        evaluators[row["name"]] = {
            "evaluator_id": str(row["id"]),
            "evaluator": row["name"],
            "version": row["version"],
            "layer": row["layer"],
            "status": row["status"],
            "n": len(rows),
            "pass": p,
            "fail": f,
            "error": labels.count("error"),
            "skip": labels.count("skip"),
            "pass_rate": (p / (p + f)) if (p + f) else None,
            "mean_score": statistics.fmean(scores) if scores else None,
            "errors": labels.count("error"),
            "cost_usd": sum(r["res"]["cost_usd"] for r in rows),
        }
    # Per-evaluator pass^k / pass@k over items: for each item, c passes out of n scored epochs.
    # skip and error results are excluded, so n is the number of scored epochs for that item.
    for rows in by_ev.values():
        per_item_ev: dict[Any, list[bool]] = defaultdict(list)
        for r in rows:
            if r["res"]["label"] in ("pass", "fail"):
                per_item_ev[r["item"]].append(r["res"]["label"] == "pass")
        ev_at: dict[str, float] = {}
        ev_hat: dict[str, float] = {}
        for k in range(1, epochs + 1):
            vals = [(len(v), sum(v)) for v in per_item_ev.values() if len(v) >= k]
            if vals:
                ev_at[str(k)] = statistics.fmean(ea.pass_at_k(n, c, k) for n, c in vals)
                ev_hat[str(k)] = statistics.fmean(ea.pass_hat_k(n, c, k) for n, c in vals)
        evaluators[rows[0]["row"]["name"]].update({"pass_at_k": ev_at, "pass_hat_k": ev_hat})
    # Combined pass_all per (item, epoch) over the considered results: every non-skip gating
    # result (judges and l4.passk included; an error counts as not passing), or, when nothing
    # is gating, every non-skip non-L2 result. Nothing else is excluded.
    cell: dict[tuple, list[bool]] = defaultdict(list)
    for r in _considered(records):
        cell[(r["item"], r["epoch"])].append(r["res"]["label"] == "pass")
    per_item: dict[Any, list[bool]] = defaultdict(list)
    for (item, _), passes in cell.items():
        per_item[item].append(all(passes))
    pass_all_rate = (sum(1 for v in cell.values() if all(v)) / len(cell)) if cell else None
    pass_at, pass_hat = {}, {}
    for k in range(1, epochs + 1):
        a = [ea.pass_at_k(len(v), sum(v), k) for v in per_item.values() if len(v) >= k]
        h = [ea.pass_hat_k(len(v), sum(v), k) for v in per_item.values() if len(v) >= k]
        if a:
            pass_at[str(k)], pass_hat[str(k)] = statistics.fmean(a), statistics.fmean(h)
    ev_cost = sum(r["res"]["cost_usd"] for r in records)
    lat_sorted = sorted(latencies)
    return {
        "n_items": n_items,
        "epochs": epochs,
        "n_results": len(records),
        "pass_all_rate": pass_all_rate,
        "pass_at_k": pass_at,
        "pass_hat_k": pass_hat,
        "cost_usd": {
            "system_under_test": sum(obs_costs),
            "evaluators": ev_cost,
            "total": sum(obs_costs) + ev_cost,
        },
        "latency_ms": (
            {
                "mean": statistics.fmean(lat_sorted),
                "p95": lat_sorted[min(len(lat_sorted) - 1, int(0.95 * len(lat_sorted)))],
            }
            if lat_sorted
            else None
        ),
        "evaluators": evaluators,
    }


@jobs.handler("run.execute")
def handle(job: dict) -> None:
    execute_run(job["payload"]["run_id"])
