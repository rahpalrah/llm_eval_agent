#!/usr/bin/env python3
"""Run the tau2-bench agent-evaluation suite against an EvalPlane API (stdlib only).

    python evals/tau2/run.py --api-url https://<api-host> --api-key <key> [--promote]
    python evals/tau2/run.py --api-url ... --api-key ... --report-only --run-id <id>

Seeds the evaluators and the frozen dataset "tau2-bench-replay", replays the 656 recorded tau2-bench
trials (164 tasks x 4 trials, epoch = trial) as supplied observations, and writes report.json and
report.md: how well each deterministic EvalPlane evaluator agrees with tau2-bench's official
per-trial reward, pass^1..4 against the official pass^k, disagreement examples, and the policy judge.
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import os
import sys
import time
from math import comb
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from seed import ApiError, Client, promote, seed_dataset, seed_evaluators  # noqa: E402

DATASET = "tau2-bench-replay"
RUN_LABEL = "tau2-bench-replay"
SUT_FAMILY = "anthropic"  # the recorded agent is claude-3-7-sonnet; the judge is azure_openai
EPOCHS = 4
POLL_EVERY = 20
TIMEOUT_S = 2 * 3600
JUDGE = "tau2_policy_judge"
PASSK = "tau2_passk"
DOMAINS = ["airline", "retail"]
MAX_EXAMPLES = 6


def read(name: str):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- metrics (pure)


def safe_div(a: float, b: float) -> float | None:
    return a / b if b else None


def confusion(pairs: list[tuple[bool, bool]]) -> dict:
    """pairs of (official_pass, evaluator_pass). Positive class = pass."""
    tp = sum(1 for o, e in pairs if o and e)
    fp = sum(1 for o, e in pairs if not o and e)
    fn = sum(1 for o, e in pairs if o and not e)
    tn = sum(1 for o, e in pairs if not o and not e)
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
    return {
        **c,
        "n": n,
        "accuracy": safe_div(c["tp"] + c["tn"], n),
        "precision": safe_div(c["tp"], c["tp"] + c["fp"]),
        "recall": safe_div(c["tp"], c["tp"] + c["fn"]),
        "specificity": safe_div(c["tn"], c["tn"] + c["fp"]),
        "kappa": cohen_kappa(c),
    }


def pass_hat_k(n: int, c: int, k: int) -> float:
    """P(all k of n trials pass) = C(c, k) / C(n, k); the same estimator as the engine's passk."""
    return comb(c, k) / comb(n, k)


def official_pass_hat(metas: list[dict]) -> dict[str, float | None]:
    return {
        str(k): safe_div(sum(pass_hat_k(m["n"], m["c"], k) for m in metas), len(metas))
        for k in range(1, EPOCHS + 1)
    }


def evaluator_pass_hat(by_task: dict[str, list[bool]]) -> dict[str, float | None]:
    """Mean pass^k over tasks whose every epoch has a pass/fail verdict."""
    full = [v for v in by_task.values() if len(v) == EPOCHS]
    return {
        str(k): safe_div(sum(pass_hat_k(len(v), sum(v), k) for v in full), len(full))
        for k in range(1, EPOCHS + 1)
    }


def cause(kind: str, off: dict, name: str = "") -> str:
    """Why an evaluator verdict disagrees with the official reward, from the official breakdown."""
    if kind == "fp":  # evaluator passed, official reward 0
        if off["db_match"] and not off["communicate_met"]:
            return "official reward lost on COMMUNICATE (required info not stated), invisible here"
        if not off["db_match"]:
            return "official DB check failed but evaluator passed"
        return "official reward 0 for another reason"
    if not off["actions_met"]:  # evaluator failed, official reward 1
        return "right outcome by another route (official ACTION check also mismatched)"
    if name.endswith("in_order"):
        return "gold calls made in a different order (tau2 does not check order)"
    if name.endswith("outcome_writes"):
        return (
            "write ledger differs from gold but tau2 db_match is true "
            "(its DB hash is more lenient than an operation ledger, or the gold write is a no-op)"
        )
    return "evaluator failed although official actions and DB are fine (possible mapping bug)"


def build_report(results: list[dict], items: list[dict], run: dict | None = None) -> dict:
    meta = {i["external_id"]: i["metadata"] for i in items}
    by_ev: dict[str, list[dict]] = collections.defaultdict(list)
    for r in results:
        if r.get("item_external_id") in meta:
            by_ev[r["evaluator_name"]].append(r)
    domain_of = {k: m["domain"] for k, m in meta.items()}
    report: dict = {
        "run_id": (run or {}).get("id"),
        "n_items": len(items),
        "n_trials": len(items) * EPOCHS,
        "official": {},
        "evaluators": {},
        "judge": None,
        "passk_check": None,
    }
    for scope in ["all", *DOMAINS]:
        sub = [m for m in meta.values() if scope == "all" or m["domain"] == scope]
        report["official"][scope] = {
            "tasks": len(sub),
            "trials": len(sub) * EPOCHS,
            "pass_rate": safe_div(sum(m["c"] for m in sub), len(sub) * EPOCHS),
            "pass_hat_k": official_pass_hat(sub),
        }

    def verdicts(rows: list[dict]) -> list[tuple[dict, bool, bool]]:
        out = []
        for r in rows:
            if r["label"] in ("pass", "fail"):
                off = meta[r["item_external_id"]]["official"][r["epoch"]]
                out.append((r, off["reward"] == 1.0, r["label"] == "pass"))
        return out

    def counts(rows: list[dict]) -> dict:
        labels = collections.Counter(r["label"] for r in rows)
        return {
            "error": labels["error"],
            "skip": labels["skip"],
            "cost_usd": sum(float(r.get("cost_usd") or 0) for r in rows),
        }

    for name, rows in sorted(by_ev.items()):
        if name in (JUDGE, PASSK):
            continue
        scored = verdicts(rows)
        ev: dict = {**counts(rows), "by_domain": {}, "pass_hat_k": {}, "causes": {}}
        for scope in ["all", *DOMAINS]:
            ss = [
                t for t in scored if scope == "all" or domain_of[t[0]["item_external_id"]] == scope
            ]
            ev["by_domain"][scope] = scores(confusion([(o, e) for _, o, e in ss]))
            ev["by_domain"][scope]["evaluator_pass_rate"] = safe_div(
                sum(e for _, _, e in ss), len(ss)
            )
            by_task: dict[str, list[bool]] = collections.defaultdict(list)
            for r, _, e in ss:
                by_task[r["item_external_id"]].append(e)
            ev["pass_hat_k"][scope] = evaluator_pass_hat(by_task)
        examples: dict[str, list[dict]] = {"fp": [], "fn": []}
        causes: dict[str, collections.Counter] = {
            "fp": collections.Counter(),
            "fn": collections.Counter(),
        }
        for r, o, e in sorted(scored, key=lambda t: (t[0]["item_external_id"], t[0]["epoch"])):
            if o == e:
                continue
            kind = "fp" if e else "fn"
            off = meta[r["item_external_id"]]["official"][r["epoch"]]
            why = cause(kind, off, name)
            causes[kind][why] += 1
            if len(examples[kind]) < MAX_EXAMPLES:
                examples[kind].append(
                    {
                        "task": r["item_external_id"],
                        "epoch": r["epoch"],
                        "evaluator_said": r["label"],
                        "official_reward": off["reward"],
                        "explanation": (r.get("explanation") or "")[:240],
                        "official": {
                            k: off[k] for k in ("db_match", "communicate_met", "actions_met")
                        },
                        "cause": why,
                    }
                )
        ev["causes"] = {k: dict(v.most_common()) for k, v in causes.items()}
        ev["examples"] = examples
        report["evaluators"][name] = ev

    prows = by_ev.get(PASSK, [])
    if prows:
        # tau2_passk is fed the official trial counts: it can only confirm the estimator
        ok = total = 0
        for r in prows:
            if r["label"] not in ("pass", "fail"):
                continue
            m = meta[r["item_external_id"]]
            total += 1
            ok += (r["label"] == "pass") == (m["c"] == m["n"])
        report["passk_check"] = {"items_x_epochs": total, "agree_with_official_pass4": ok}

    jrows = by_ev.get(JUDGE, [])
    if jrows:
        scored = verdicts(jrows)
        j: dict = {**counts(jrows), "n_scored": len(scored), "by_domain": {}}
        for scope in ["all", *DOMAINS]:
            ss = [
                t for t in scored if scope == "all" or domain_of[t[0]["item_external_id"]] == scope
            ]
            j["by_domain"][scope] = {
                **scores(confusion([(o, e) for _, o, e in ss])),
                "pass_rate": safe_div(sum(e for _, _, e in ss), len(ss)),
                "official_pass_rate": safe_div(sum(o for _, o, _ in ss), len(ss)),
            }
        j["latency_ms_total"] = sum(float(r.get("latency_ms") or 0) for r in jrows)
        report["judge"] = j
    return report


def pct(v, d=1) -> str:
    return "n/a" if v is None else f"{100 * v:.{d}f}%"


def num(v, d=3) -> str:
    return "n/a" if v is None else f"{v:.{d}f}"


def _hat(d: dict) -> str:
    return " / ".join(num(d.get(str(k))) for k in range(1, EPOCHS + 1))


def render_markdown(rep: dict) -> str:
    L = [
        "# tau2-bench replay report",
        "",
        f"Run `{rep.get('run_id')}`; {rep['n_items']} tasks x {EPOCHS} recorded trials "
        f"({rep['n_trials']} observations). Official answer key: tau2-bench per-trial reward "
        "(reward 1 = pass). Positive class = pass.",
        "",
        "## Official pass^k (from the recorded rewards)",
        "",
        "| domain | tasks | trial pass rate | pass^1 / ^2 / ^3 / ^4 |",
        "|---|---|---|---|",
    ]
    for scope, o in rep["official"].items():
        L.append(f"| {scope} | {o['tasks']} | {pct(o['pass_rate'])} | {_hat(o['pass_hat_k'])} |")
    L.append("")
    for name, ev in rep["evaluators"].items():
        L += [f"## {name}", ""]
        L += [
            "| domain | n | tp | fp | fn | tn | accuracy | precision | recall | specificity | kappa |",
            "|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for scope, s in ev["by_domain"].items():
            L.append(
                f"| {scope} | {s['n']} | {s['tp']} | {s['fp']} | {s['fn']} | {s['tn']} | "
                f"{pct(s['accuracy'])} | {pct(s['precision'])} | {pct(s['recall'])} | "
                f"{pct(s['specificity'])} | {num(s['kappa'])} |"
            )
        L += [
            "",
            f"errors {ev['error']}, skipped {ev['skip']}. "
            "Cells: official pass vs evaluator pass (tp = both pass).",
            "",
            "| domain | EvalPlane pass^1 / ^2 / ^3 / ^4 | official pass^1 / ^2 / ^3 / ^4 |",
            "|---|---|---|",
        ]
        for scope in ev["pass_hat_k"]:
            L.append(
                f"| {scope} | {_hat(ev['pass_hat_k'][scope])} | "
                f"{_hat(rep['official'][scope]['pass_hat_k'])} |"
            )
        L.append("")
        for kind, title in (
            ("fp", "Evaluator passed, official reward 0"),
            ("fn", "Evaluator failed, official reward 1"),
        ):
            cs = ev["causes"].get(kind) or {}
            if not cs:
                continue
            L += [f"### {title}", ""]
            L += [f"- {n} x {why}" for why, n in cs.items()]
            L.append("")
            for x in ev["examples"][kind]:
                L.append(
                    f"- `{x['task']}` epoch {x['epoch']}: evaluator {x['evaluator_said']}, "
                    f"official {x['official_reward']:g} ({json.dumps(x['official'])}); "
                    f"{x['cause']}. {x['explanation']}"
                )
            L.append("")
    pk = rep.get("passk_check")
    if pk:
        L += [
            f"## {PASSK}",
            "",
            "Fed the official trial counts (n, c) through case metadata, so this only checks the "
            f"pass^4 estimator: {pk['agree_with_official_pass4']}/{pk['items_x_epochs']} verdicts "
            "equal the official all-four-trials-passed flag.",
            "",
        ]
    j = rep.get("judge")
    if j:
        L += [
            f"## {JUDGE} (informational)",
            "",
            "A policy-compliance judge is not the same thing as the official reward, so agreement "
            "below is context, not a score for the judge.",
            "",
            f"{j['n_scored']} scored verdicts, errors {j['error']}, cost ${j['cost_usd']:.4f}, "
            f"total latency {j['latency_ms_total'] / 1000:.0f} s.",
            "",
            "| domain | n | judge pass rate | official pass rate | accuracy | kappa |",
            "|---|---|---|---|---|---|",
        ]
        for scope, s in j["by_domain"].items():
            L.append(
                f"| {scope} | {s['n']} | {pct(s['pass_rate'])} | {pct(s['official_pass_rate'])} | "
                f"{pct(s['accuracy'])} | {num(s['kappa'])} |"
            )
        L.append("")
    return "\n".join(L)


def write_report(api: Client, run_id: str, out_dir: Path = HERE) -> dict:
    run = api.call("GET", f"/v1/runs/{run_id}")
    results = list(api.pages(f"/v1/runs/{run_id}/results"))
    rep = build_report(results, read("items.json"), run)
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
            raise SystemExit(f"timed out after 2 h; resume with --report-only --run-id {run_id}")
        time.sleep(POLL_EVERY)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--api-url", default=os.environ.get("EVALPLANE_API_URL"))
    p.add_argument("--api-key", default=os.environ.get("EVALPLANE_API_KEY"))
    p.add_argument(
        "--promote",
        action="store_true",
        help="admin key: promote deterministic evaluators to gating (the judge has no calibration)",
    )
    p.add_argument("--promote-reason", default="tau2-bench replay: agreement with official reward")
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
        if a.promote:
            print("promotion:")
            promote(api, evaluators, {}, a.promote_reason)
        observations = [
            json.loads(line)
            for line in (HERE / "observations.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        body = {
            "dataset_id": ds["id"],
            "version": version,
            "evaluator_ids": [e["id"] for e in evaluators.values()],
            "epochs": EPOCHS,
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
