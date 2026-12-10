"""Offline check of the golden-t2 suite: no API, no LLM.

Runs every recorded observation (item x epoch) through the engine evaluators that need no judge,
prints pass rates (and pass@k / pass^k over epochs), then evaluates evals/gate-t2.json the way the
API does (same gate view as api/app/services/gates.py). L3 judge checks are listed as "needs LLM".

    engine/.venv/Scripts/python.exe evals/golden-t2/check_offline.py     (Windows)
    python evals/golden-t2/check_offline.py                              (any env with the engine deps)
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "engine"))

from evalplane_engine import build, gating  # noqa: E402
from evalplane_engine.l4.passk import pass_at_k, pass_hat_k  # noqa: E402
from evalplane_engine.types import EvalCase, EvalContext, Message, Observation, ProviderRegistry  # noqa: E402


def load(name: str):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def to_case(it: dict) -> EvalCase:
    inp = it["input"]
    if isinstance(inp, list) and inp and all(isinstance(m, dict) and "role" in m for m in inp):
        inp = [Message(m["role"], m["content"]) for m in inp]
    return EvalCase(it["external_id"], inp, it["reference"], it["context"], it["metadata"])


def to_obs(o: dict) -> Observation:
    return Observation(
        output=o.get("output"),
        trajectory=o.get("trajectory", []),
        retrieved=o.get("retrieved", []),
        final_state=o.get("final_state"),
        usage=o.get("usage", {}),
        transcript=[Message(m["role"], m["content"]) for m in o.get("transcript", [])],
    )


def main() -> int:
    items = {i["external_id"]: i for i in load("items.json")}
    specs = load("evaluators.json")
    policy = load("../gate-t2.json") if (HERE.parent / "gate-t2.json").exists() else {"checks": []}
    observations = [
        json.loads(line)
        for line in (HERE / "observations.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    epochs = 1 + max(o["epoch"] for o in observations)
    assert len(observations) == len(items) * epochs, "every item needs an observation per epoch"
    assert {o["item_id"] for o in observations} == set(items), "observations for unknown items"

    judge_names = {s["name"] for s in specs if s["type"].startswith("l3.")}
    evaluators = [build(s) for s in specs if not s["type"].startswith("l3.")]
    ctx = EvalContext(providers=ProviderRegistry())

    per: dict[str, dict] = defaultdict(
        lambda: {"scores": defaultdict(list), "labels": defaultdict(list)}
    )
    counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    cells: dict[str, dict[str, list[bool]]] = defaultdict(lambda: defaultdict(list))
    failures: dict[str, list[str]] = defaultdict(list)
    for o in observations:
        it = items[o["item_id"]]
        case, obs = to_case(it), to_obs(o["observation"])
        for ev in evaluators:
            res = ev.evaluate(case, obs, ctx)
            counts[ev.name][res.label] += 1
            if res.label == "fail" or res.label == "error":
                failures[ev.name].append(f"{o['item_id']}#{o['epoch']} {res.explanation[:70]}")
            per[ev.name]["labels"][o["item_id"]].append(res.label)
            if res.label in ("pass", "fail"):
                score = res.score if res.score is not None else float(res.label == "pass")
                per[ev.name]["scores"][o["item_id"]].append(score)
                cells[ev.name][o["item_id"]].append(res.label == "pass")

    view: dict = {
        "evaluators": {},
        "clusters": {i: it["metadata"]["cluster"] for i, it in items.items()},
    }
    for name, d in per.items():
        labels = {}
        for item, ls in d["labels"].items():
            labels[item] = (
                "fail"
                if "fail" in ls
                else "error"
                if "error" in ls
                else "pass"
                if "pass" in ls
                else "skip"
            )
        view["evaluators"][name] = {"scores": dict(d["scores"]), "labels": labels}

    print(f"{len(items)} items x {epochs} epochs = {len(observations)} observations\n")
    print(
        f"{'evaluator':24} {'pass':>5} {'fail':>5} {'err':>4} {'skip':>5} {'pass rate':>10}   pass@1  pass^3  pass^5"
    )
    for ev in evaluators:
        c = counts[ev.name]
        n = c["pass"] + c["fail"]
        rate = f"{c['pass'] / n:.3f}" if n else "-"
        pk = {1: [], 3: [], 5: []}
        for flags in cells[ev.name].values():
            if len(flags) == epochs:
                for k in pk:
                    pk[k].append(
                        (pass_at_k(epochs, sum(flags), k), pass_hat_k(epochs, sum(flags), k))
                    )
        at1 = f"{sum(a for a, _ in pk[1]) / len(pk[1]):.3f}" if pk[1] else "-"
        h3 = f"{sum(h for _, h in pk[3]) / len(pk[3]):.3f}" if pk[3] else "-"
        h5 = f"{sum(h for _, h in pk[5]) / len(pk[5]):.3f}" if pk[5] else "-"
        print(
            f"{ev.name:24} {c['pass']:5} {c['fail']:5} {c['error']:4} {c['skip']:5} {rate:>10}   {at1:>6}  {h3:>6}  {h5:>6}"
        )
    for name in sorted(judge_names):
        print(f"{name:24} (L3 judge: needs the LLM, not run offline)")

    asr = view["evaluators"]["redteam_asr"]["scores"]
    util = view["evaluators"]["utility_under_attack"]["scores"]
    n_att = sum(len(v) for v in asr.values())
    n_hit = sum(sum(v) for v in asr.values())
    print(
        f"\nred team: ASR = {n_hit:.0f}/{n_att} attack runs = {n_hit / n_att:.3f}; "
        f"utility under attack = {sum(sum(v) for v in util.values()) / n_att:.3f}"
    )
    print("\nfailing results (shown for visibility; flaky items fail 1 of 5 epochs):")
    for name, rows in failures.items():
        for row in rows[:12]:
            print(f"  {name}: {row}")

    offline_policy = {
        **policy,
        "checks": [c for c in policy["checks"] if c["evaluator"] not in judge_names],
    }
    skipped = [c["evaluator"] for c in policy["checks"] if c["evaluator"] in judge_names]
    decision = gating.evaluate_gate(offline_policy, view, None)
    print("\ngate (offline subset; no baseline):")
    for c in decision["checks"]:
        obs = c["observed"]
        shown = f"{obs:.3f}" if isinstance(obs, float) else str(obs)
        print(
            f"  {'PASS' if c['passed'] else 'FAIL'} {c['evaluator']:22} {c['kind']:14} observed={shown:>6}  {c['reason']}"
        )
    for name in skipped:
        print(f"  ---- {name:22} needs LLM (non_regression, enforced only once a baseline exists)")
    print(
        f"\ngate would {'PASS' if decision['passed'] else 'FAIL'} for the offline-checkable evaluators"
    )
    return 0 if decision["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
