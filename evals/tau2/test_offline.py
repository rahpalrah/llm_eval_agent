"""Offline check of the tau2 replay mapping: no API, no network, no LLM.

Builds the deterministic evaluators from evaluators.json with the local engine, scores every replayed
observation, and measures agreement with the official per-trial reward. Run:

    python -X utf8 -m pytest -q -s evals/tau2/test_offline.py     # -s prints the agreement tables
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build as run_build  # noqa: E402
import run  # noqa: E402
from evalplane_engine import registry  # noqa: E402
from evalplane_engine.l4 import passk as engine_passk  # noqa: E402
from evalplane_engine.types import EvalCase, EvalContext, Observation, ProviderRegistry  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (HERE / "items.json").exists(), reason="run evals/tau2/build.py first"
)


def approx(a, b, tol=1e-9):
    assert a is not None and abs(a - b) < tol, (a, b)


def score_all() -> tuple[list[dict], list[dict]]:
    items = json.loads((HERE / "items.json").read_text(encoding="utf-8"))
    by_id = {i["external_id"]: i for i in items}
    specs = json.loads((HERE / "evaluators.json").read_text(encoding="utf-8"))
    evs = [registry.build(s) for s in specs if not s["type"].startswith("l3.")]
    ctx = EvalContext(
        providers=ProviderRegistry(factory=lambda n: (_ for _ in ()).throw(KeyError(n)))
    )
    rows = []
    with (HERE / "observations.jsonl").open(encoding="utf-8") as fh:
        for line in fh:
            o = json.loads(line)
            it = by_id[o["item_id"]]
            case = EvalCase(
                id=it["external_id"],
                input=it["input"],
                reference=it["reference"],
                context=it["context"],
                metadata=it["metadata"],
            )
            obs = Observation(**o["observation"])
            for ev in evs:
                res = ev.evaluate(case, obs, ctx)
                rows.append(
                    {
                        "item_external_id": it["external_id"],
                        "epoch": o["epoch"],
                        "evaluator_name": res.evaluator,
                        "label": res.label,
                        "score": res.score,
                        "explanation": res.explanation,
                        "cost_usd": res.cost_usd,
                        "latency_ms": res.latency_ms,
                    }
                )
    return rows, items


@pytest.fixture(scope="module")
def scored():
    rows, items = score_all()
    rep = run.build_report(rows, items, {"id": "offline"})
    print("\n" + run.render_markdown(rep))
    return rows, items, rep


# ---------------------------------------------------------------- report maths


def test_kappa_known():
    # tp=40 fn=10 fp=20 tn=30: po=.7, pe=(60*50+40*50)/10000=.5 -> kappa=.4
    s = run.scores({"tp": 40, "fn": 10, "fp": 20, "tn": 30})
    approx(s["kappa"], 0.4)
    approx(s["accuracy"], 0.7)
    approx(s["precision"], 40 / 60)
    approx(s["recall"], 0.8)
    approx(s["specificity"], 0.6)


def test_degenerate():
    assert run.scores({"tp": 0, "fn": 0, "fp": 0, "tn": 0})["kappa"] is None
    assert run.scores({"tp": 5, "fn": 0, "fp": 0, "tn": 0})["kappa"] is None


def test_pass_hat_k_matches_engine():
    for n, c in [(4, 0), (4, 1), (4, 3), (4, 4)]:
        for k in range(1, 5):
            approx(run.pass_hat_k(n, c, k), engine_passk.pass_hat_k(n, c, k))


def test_build_report_join():
    meta = {
        "cluster": "tau2",
        "domain": "airline",
        "n": 4,
        "c": 2,
        "official": [
            {"reward": 1.0, "db_match": True, "communicate_met": True, "actions_met": False},
            {"reward": 1.0, "db_match": True, "communicate_met": True, "actions_met": True},
            {"reward": 0.0, "db_match": True, "communicate_met": False, "actions_met": True},
            {"reward": 0.0, "db_match": False, "communicate_met": True, "actions_met": False},
        ],
    }
    items = [{"external_id": "t", "metadata": meta}]
    labels = ["fail", "pass", "pass", "fail"]  # fn, tp, fp, tn
    results = [
        {"item_external_id": "t", "epoch": i, "evaluator_name": "e", "label": lab}
        for i, lab in enumerate(labels)
    ]
    rep = run.build_report(results, items)
    e = rep["evaluators"]["e"]
    s = e["by_domain"]["all"]
    assert (s["tp"], s["fp"], s["fn"], s["tn"]) == (1, 1, 1, 1)
    assert e["by_domain"]["retail"]["n"] == 0
    approx(e["pass_hat_k"]["airline"]["2"], 0.5 * 0 + 1 / 6)  # C(2,2)/C(4,2)
    approx(rep["official"]["airline"]["pass_hat_k"]["4"], 0.0)
    assert "right outcome by another route" in next(iter(e["causes"]["fn"]))
    assert "COMMUNICATE" in next(iter(e["causes"]["fp"]))
    assert "| airline |" in run.render_markdown(rep)


# ---------------------------------------------------------------- the replay mapping


def test_every_spec_builds():
    """All evaluator specs, the LLM judge included, validate against the engine's param schemas."""
    specs = json.loads((HERE / "evaluators.json").read_text(encoding="utf-8"))
    assert [registry.build(s).name for s in specs] == [s["name"] for s in specs]
    judge = next(s for s in specs if s["type"] == "l3.binary_judge")
    assert judge["params"]["votes"] == 1
    assert judge["params"]["judge"] == {"provider": "azure_openai"}


def test_counts(scored):
    _, items, rep = scored
    assert len(items) == 164
    assert rep["official"]["airline"]["tasks"] == 50
    assert rep["official"]["retail"]["tasks"] == 114
    assert rep["n_trials"] == 656
    n_judge = sum(i["metadata"]["policy_judge"] for i in items)
    assert 0 < n_judge <= 60


def test_no_evaluator_errors(scored):
    _, _, rep = scored
    for name, ev in rep["evaluators"].items():
        assert ev["error"] == 0, name
        # tau2_tool_args skips the 9 tasks with no gold actions (36 trials)
        want = 620 if name == "tau2_tool_args" else 656
        assert ev["by_domain"]["all"]["n"] == want, name


def test_passk_estimator_matches_official(scored):
    _, _, rep = scored
    pk = rep["passk_check"]
    assert pk["agree_with_official_pass4"] == pk["items_x_epochs"] == 656


def test_trajectory_reproduces_official_action_check(scored):
    """tau2_trajectory == the official ACTION check, except where the only missing gold calls are
    free-text ones (transfer_to_human_agents summary, calculate expression), which we ignore."""
    rows, items, _ = scored
    by_id = {i["external_id"]: i for i in items}
    obs = {}
    with (HERE / "observations.jsonl").open(encoding="utf-8") as fh:
        for line in fh:
            o = json.loads(line)
            obs[(o["item_id"], o["epoch"])] = o["observation"]["trajectory"]
    n_diff = 0
    for r in rows:
        if r["evaluator_name"] != "tau2_trajectory":
            continue
        it = by_id[r["item_external_id"]]
        if (r["label"] == "pass") == it["metadata"]["official"][r["epoch"]]["actions_met"]:
            continue
        n_diff += 1
        assert r["label"] == "pass", r  # we are never stricter than the official check
        made = {
            (c["tool"], json.dumps(c["args"], sort_keys=True))
            for c in obs[(r["item_external_id"], r["epoch"])]
        }
        missing = {
            g["tool"]
            for g in it["reference"]
            if (g["tool"], json.dumps(g["args"], sort_keys=True)) not in made
        }
        assert missing <= set(run_build.FREE_TEXT_TOOLS), (r["item_external_id"], missing)
    assert n_diff <= 20, n_diff


def test_outcome_db_check_is_passthrough(scored):
    rows, items, _ = scored
    meta = {i["external_id"]: i["metadata"] for i in items}
    for r in rows:
        if r["evaluator_name"] == "tau2_outcome_db_check":
            assert (r["label"] == "pass") == meta[r["item_external_id"]]["official"][r["epoch"]][
                "db_match"
            ]


def test_agreement_floors(scored):
    """Regression floors, set below the measured values (see README); catch mapping breakage."""
    _, _, rep = scored
    ev = rep["evaluators"]
    assert ev["tau2_outcome_writes"]["by_domain"]["all"]["accuracy"] >= 0.93
    assert ev["tau2_outcome_writes"]["by_domain"]["all"]["kappa"] >= 0.85
    assert ev["tau2_outcome_db_check"]["by_domain"]["all"]["accuracy"] >= 0.97
    assert ev["tau2_trajectory"]["by_domain"]["all"]["accuracy"] >= 0.7


if __name__ == "__main__":
    sys.exit(pytest.main(["-q", "-s", __file__]))
