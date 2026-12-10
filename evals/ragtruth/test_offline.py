"""Offline checks of the report maths. Run: python evals/ragtruth/test_offline.py"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run  # noqa: E402


def approx(a, b, tol=1e-9):
    assert a is not None and abs(a - b) < tol, (a, b)


def test_kappa_known():
    # tp=40 fn=10 fp=20 tn=30: po=.7, pe=(60*50+40*50)/10000=.5 -> kappa=.4
    s = run.scores({"tp": 40, "fn": 10, "fp": 20, "tn": 30})
    approx(s["kappa"], 0.4)
    approx(s["accuracy"], 0.7)
    approx(s["precision"], 40 / 60)
    approx(s["recall"], 0.8)
    approx(s["f1"], 2 * (40 / 60) * 0.8 / ((40 / 60) + 0.8))


def test_degenerate():
    assert run.scores({"tp": 0, "fn": 0, "fp": 0, "tn": 0})["kappa"] is None
    assert run.scores({"tp": 5, "fn": 0, "fp": 0, "tn": 0})["kappa"] is None


def test_report_join():
    items = []
    results = []
    spec = [  # (task, model, human_h, judge_label)
        ("QA", "m1", True, "fail"),
        ("QA", "m1", True, "pass"),
        ("QA", "m1", False, "pass"),
        ("Summary", "m2", False, "fail"),
        ("Summary", "m2", True, "fail"),
        ("Summary", "m2", False, "error"),
    ]
    for i, (task, model, h, lab) in enumerate(spec):
        ext = f"rt-{i}"
        items.append(
            {
                "external_id": ext,
                "metadata": {
                    "task_type": task,
                    "model": model,
                    "human_hallucinated": h,
                    "human_label_types": ["Evident Conflict"] if h else [],
                },
            }
        )
        results.append(
            {
                "item_external_id": ext,
                "evaluator_name": "j",
                "label": lab,
                "cost_usd": 0.01,
                "latency_ms": 100,
            }
        )
    rep = run.build_report(results, items, {"id": "r1"}, None)
    j = rep["judges"]["j"]
    assert (j["tp"], j["fn"], j["fp"], j["tn"]) == (2, 1, 1, 1)
    assert j["errors"] == 1 and j["n"] == 5
    approx(j["cost_usd"], 0.06)
    approx(j["by_task_type"]["QA"]["recall"], 0.5)
    approx(j["by_model"]["m2"]["recall"], 1.0)
    approx(j["by_label_type"]["Evident Conflict"]["recall"], 2 / 3)
    approx(j["model_hallucination_rates"]["m1"]["judge_hallucination_rate"], 1 / 3)
    approx(rep["human_hallucination_rate"], 0.5)
    assert "| human: hallucinated | 2 | 1 |" in run.render_markdown(rep)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
