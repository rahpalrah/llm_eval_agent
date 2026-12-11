#!/usr/bin/env python3
"""Run the RAGTruth hallucination-detection suite against an EvalPlane API (stdlib only).

    python evals/ragtruth/run.py --api-url https://<api-host> --api-key <key> [--promote]
    python evals/ragtruth/run.py --api-url ... --api-key ... --report-only --run-id <id>

Creates/reuses the two judges and the dataset "ragtruth-test", calibrates the judges on the 60
train-split examples, runs the recorded RAGTruth responses through them, and writes report.json and
report.md comparing the judges to the human span labels.
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from seed import ApiError, Client, promote, seed_calibration, seed_dataset, seed_evaluators  # noqa: E402

DATASET = "ragtruth-test"
RUN_LABEL = "ragtruth-test"
SUT_FAMILY = "ragtruth-recorded"
POLL_EVERY = 30
TIMEOUT_S = 3 * 3600


def read(name: str):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- metrics (pure)


def safe_div(a: float, b: float) -> float | None:
    return a / b if b else None


def confusion(pairs: list[tuple[bool, bool]]) -> dict:
    """pairs of (human_hallucinated, judge_flagged). Positive class = hallucinated."""
    tp = sum(1 for h, j in pairs if h and j)
    fp = sum(1 for h, j in pairs if not h and j)
    fn = sum(1 for h, j in pairs if h and not j)
    tn = sum(1 for h, j in pairs if not h and not j)
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn}


def cohen_kappa(c: dict) -> float | None:
    n = c["tp"] + c["fp"] + c["fn"] + c["tn"]
    if not n:
        return None
    po = (c["tp"] + c["tn"]) / n
    pe = (
        (c["tp"] + c["fp"]) * (c["tp"] + c["fn"]) + (c["fn"] + c["tn"]) * (c["fp"] + c["tn"])
    ) / n**2
    if math.isclose(pe, 1.0):
        return None
    return (po - pe) / (1 - pe)


def scores(c: dict) -> dict:
    n = c["tp"] + c["fp"] + c["fn"] + c["tn"]
    prec = safe_div(c["tp"], c["tp"] + c["fp"])
    rec = safe_div(c["tp"], c["tp"] + c["fn"])
    f1 = None if prec is None or rec is None or prec + rec == 0 else 2 * prec * rec / (prec + rec)
    return {
        **c,
        "n": n,
        "accuracy": safe_div(c["tp"] + c["tn"], n),
        "precision": prec,
        "recall": rec,
        "specificity": safe_div(c["tn"], c["tn"] + c["fp"]),
        "f1": f1,
        "kappa": cohen_kappa(c),
    }


def build_report(
    results: list[dict], items: list[dict], run: dict | None = None, corrected: dict | None = None
) -> dict:
    meta = {i["external_id"]: i["metadata"] for i in items}
    by_judge: dict[str, list[dict]] = collections.defaultdict(list)
    for r in results:
        if r.get("item_external_id") in meta:
            by_judge[r["evaluator_name"]].append(r)
    report: dict = {
        "run_id": (run or {}).get("id"),
        "n_items": len(items),
        "human_hallucination_rate": safe_div(
            sum(m["human_hallucinated"] for m in meta.values()), len(meta)
        ),
        "judges": {},
    }
    for judge, rows in sorted(by_judge.items()):
        scored = [r for r in rows if r["label"] in ("pass", "fail")]
        pair = lambda r: (  # noqa: E731
            meta[r["item_external_id"]]["human_hallucinated"],
            r["label"] == "fail",
        )
        out = scores(confusion([pair(r) for r in scored]))
        out["errors"] = sum(1 for r in rows if r["label"] == "error")
        out["skipped"] = sum(1 for r in rows if r["label"] == "skip")
        out["items_missing"] = len(items) - len(rows)
        out["cost_usd"] = sum(float(r.get("cost_usd") or 0) for r in rows)
        lat = [float(r.get("latency_ms") or 0) for r in rows]
        out["latency_ms_total"] = sum(lat)
        out["latency_ms_mean"] = safe_div(sum(lat), len(lat))

        def group(keyfn, scored=scored) -> dict:
            g: dict[str, list[dict]] = collections.defaultdict(list)
            for r in scored:
                for k in keyfn(meta[r["item_external_id"]]):
                    g[k].append(r)
            res = {}
            for k, rs in sorted(g.items()):
                pos = [r for r in rs if meta[r["item_external_id"]]["human_hallucinated"]]
                res[k] = {
                    "n": len(rs),
                    "n_hallucinated": len(pos),
                    "recall": safe_div(sum(1 for r in pos if r["label"] == "fail"), len(pos)),
                    "false_positive_rate": safe_div(
                        sum(1 for r in rs if r not in pos and r["label"] == "fail"),
                        len(rs) - len(pos),
                    ),
                }
            return res

        out["by_task_type"] = group(lambda m: [m["task_type"]])
        out["by_model"] = group(lambda m: [m["model"]])
        out["by_label_type"] = group(lambda m: m["human_label_types"])
        models: dict[str, dict] = {}
        for model in sorted({m["model"] for m in meta.values()}):
            ms = [r for r in scored if meta[r["item_external_id"]]["model"] == model]
            allm = [m for m in meta.values() if m["model"] == model]
            models[model] = {
                "n": len(allm),
                "human_hallucination_rate": safe_div(
                    sum(m["human_hallucinated"] for m in allm), len(allm)
                ),
                "judge_hallucination_rate": safe_div(
                    sum(1 for r in ms if r["label"] == "fail"), len(ms)
                ),
            }
        out["model_hallucination_rates"] = models
        c = (corrected or {}).get("evaluators", {}).get(judge)
        if c:
            out["corrected_rates"] = {
                **c,
                "true_human_pass_rate": 1 - report["human_hallucination_rate"],
            }
        report["judges"][judge] = out
    return report


def pct(v, d=1) -> str:
    return "n/a" if v is None else f"{100 * v:.{d}f}%"


def num(v, d=3) -> str:
    return "n/a" if v is None else f"{v:.{d}f}"


def render_markdown(rep: dict) -> str:
    L = [
        "# RAGTruth hallucination detection report",
        "",
        f"Run `{rep.get('run_id')}`; {rep['n_items']} test items; "
        f"human hallucination rate {pct(rep['human_hallucination_rate'])}. "
        "Positive class = hallucinated (judge `fail`).",
        "",
    ]
    for judge, j in rep["judges"].items():
        L += [f"## {judge}", ""]
        L += [
            "| | judge: hallucinated | judge: clean |",
            "|---|---|---|",
            f"| human: hallucinated | {j['tp']} | {j['fn']} |",
            f"| human: clean | {j['fp']} | {j['tn']} |",
            "",
            f"accuracy {pct(j['accuracy'])}, precision {pct(j['precision'])}, recall {pct(j['recall'])}, "
            f"specificity {pct(j['specificity'])}, F1 {num(j['f1'])}, Cohen's kappa {num(j['kappa'])}",
            "",
            f"errors {j['errors']}, skipped {j['skipped']}, items without a result {j['items_missing']}; "
            f"judge cost ${j['cost_usd']:.4f}, total latency {j['latency_ms_total'] / 1000:.0f} s "
            f"(mean {num(j['latency_ms_mean'], 0)} ms)",
            "",
        ]
        for title, key in (
            ("Recall by task type", "by_task_type"),
            ("Recall by model", "by_model"),
            ("Recall by human label type", "by_label_type"),
        ):
            L += [
                f"### {title}",
                "",
                "| group | n | hallucinated | recall | false-positive rate |",
                "|---|---|---|---|---|",
            ]
            for k, g in j[key].items():
                L.append(
                    f"| {k} | {g['n']} | {g['n_hallucinated']} | {pct(g['recall'])} | {pct(g['false_positive_rate'])} |"
                )
            L.append("")
        L += [
            "### Which model hallucinates most (human vs judge)",
            "",
            "| model | n | human rate | judge rate |",
            "|---|---|---|---|",
        ]
        for k, g in sorted(
            j["model_hallucination_rates"].items(),
            key=lambda kv: -(kv[1]["human_hallucination_rate"] or 0),
        ):
            L.append(
                f"| {k} | {g['n']} | {pct(g['human_hallucination_rate'])} | {pct(g['judge_hallucination_rate'])} |"
            )
        L.append("")
        c = j.get("corrected_rates")
        if c:
            L += [
                "### Bias-corrected pass (clean) rate",
                "",
                f"observed judge pass rate {pct(c.get('observed'))}, "
                f"corrected {pct(c.get('corrected'))} (calibration tpr {num(c.get('tpr'), 2)}, "
                f"tnr {num(c.get('tnr'), 2)}); true human clean rate {pct(c['true_human_pass_rate'])}",
                "",
            ]
    return "\n".join(L)


def write_report(api: Client, run_id: str, out_dir: Path = HERE) -> dict:
    run = api.call("GET", f"/v1/runs/{run_id}")
    results = list(api.pages(f"/v1/runs/{run_id}/results"))
    try:
        corrected = api.call("GET", f"/v1/runs/{run_id}/corrected-rates")
    except ApiError as exc:
        print(f"  corrected-rates unavailable: {exc}")
        corrected = None
    rep = build_report(results, read("items.json"), run, corrected)
    rep["corrected_rates_raw"] = corrected
    (out_dir / "report.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    (out_dir / "report.md").write_text(render_markdown(rep), encoding="utf-8")
    print(f"wrote {out_dir / 'report.json'} and {out_dir / 'report.md'}")
    return rep


# ---------------------------------------------------------------- orchestration


def wait_for_run(api: Client, run_id: str) -> dict:
    start = time.time()
    while True:
        run = api.call("GET", f"/v1/runs/{run_id}")
        prog = run.get("summary", {}).get("progress") or run.get("summary", {})
        print(
            f"  [{int(time.time() - start):>5}s] run {run['status']} {json.dumps(prog)[:160]}",
            flush=True,
        )
        if run["status"] in ("succeeded", "failed", "cancelled"):
            return run
        if time.time() - start > TIMEOUT_S:
            raise SystemExit(f"timed out after 3 h; resume with --report-only --run-id {run_id}")
        time.sleep(POLL_EVERY)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--api-url", default=os.environ.get("EVALPLANE_API_URL"))
    p.add_argument("--api-key", default=os.environ.get("EVALPLANE_API_KEY"))
    p.add_argument(
        "--promote", action="store_true", help="admin key: promote calibrated judges to gating"
    )
    p.add_argument("--promote-reason", default="ragtruth hallucination suite: calibrated")
    p.add_argument("--skip-calibration", action="store_true")
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--report-only", action="store_true")
    p.add_argument("--run-id")
    a = p.parse_args(argv)
    if not a.api_url or not a.api_key:
        p.error("--api-url and --api-key are required (or EVALPLANE_API_URL / EVALPLANE_API_KEY)")
    if a.report_only and not a.run_id:
        p.error("--report-only needs --run-id")
    api = Client(a.api_url, a.api_key)
    try:
        if a.report_only:
            write_report(api, a.run_id)
            return 0
        print("evaluators:")
        evaluators = seed_evaluators(api, read("evaluators.json"))
        print("dataset:")
        ds, version = seed_dataset(api, DATASET, read("items.json"))
        calibrated: dict[str, bool] = {}
        if not a.skip_calibration:
            print("calibration:")
            calibrated = seed_calibration(api, evaluators, read("calibration.json"))
        if a.promote:
            print("promotion:")
            promote(api, evaluators, calibrated, a.promote_reason)
        observations = [
            json.loads(line)
            for line in (HERE / "observations.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        body = {
            "dataset_id": ds["id"],
            "version": version,
            "evaluator_ids": [e["id"] for e in evaluators.values()],
            "epochs": 1,
            "observations": observations,
            "sut_family": SUT_FAMILY,
            "label": RUN_LABEL,
            "concurrency": a.concurrency,
            "short_circuit": False,
        }
        run = api.call("POST", "/v1/runs", body, timeout=300)
        print(f"run {run['id']} created ({len(observations)} observations); polling")
        run = wait_for_run(api, run["id"])
        write_report(api, run["id"])
        return 0 if run["status"] == "succeeded" else 1
    except ApiError as exc:
        print(f"failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
