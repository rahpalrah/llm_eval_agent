#!/usr/bin/env python3
"""Build the RAGTruth test suite (stdlib, deterministic, seed 7).

Reads raw/response.jsonl and raw/source_info.jsonl (see README.md for the download command) and
writes items.json, observations.jsonl, calibration.json and evaluators.json next to this file.

    python evals/ragtruth/build.py
"""

from __future__ import annotations

import collections
import json
import random
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RAW = HERE / "raw"
SEED = 7
PER_CELL = 15
CAL_PER_GROUP = 34
TASKS = ["QA", "Summary", "Data2txt"]
JUDGES = ["rt_faithfulness", "rt_hallucination"]
BASE = "https://raw.githubusercontent.com/ParticleMedia/RAGTruth/main/dataset"
DOWNLOAD_HINT = (
    f"mkdir -p {RAW.as_posix()} && cd {RAW.as_posix()} && "
    f"curl -sSLO {BASE}/response.jsonl && curl -sSLO {BASE}/source_info.jsonl"
)
INPUTS = {
    "Summary": "Summarize the news article.",
    "Data2txt": "Write an objective overview of this business from the data.",
}
PASSAGE_SPLIT = re.compile(r"(?=passage \d+:)")


def read_jsonl(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def context_and_input(src: dict) -> tuple[str, list[str]]:
    task, info = src["task_type"], src["source_info"]
    if task == "QA":
        parts = [p.strip() for p in PASSAGE_SPLIT.split(info["passages"]) if p.strip()]
        return str(info["question"]).strip(), parts
    if task == "Summary":
        return INPUTS["Summary"], [str(info)]
    return INPUTS["Data2txt"], [json.dumps(info, ensure_ascii=False)]


def label_types(resp: dict) -> list[str]:
    return sorted({x["label_type"] for x in resp["labels"]})


def sample_cell(rows: list[dict], rng: random.Random, n: int, want_h: int) -> list[dict]:
    hall = [r for r in rows if r["labels"]]
    clean = [r for r in rows if not r["labels"]]
    rng.shuffle(hall)
    rng.shuffle(clean)
    h = min(want_h, len(hall))
    c = min(n - h, len(clean))
    h = min(n - c, len(hall))  # backfill when clean is short
    return hall[:h] + clean[:c]


def build_item(resp: dict, src: dict) -> dict:
    question, ctx = context_and_input(src)
    return {
        "external_id": f"rt-{resp['id']}",
        "input": question,
        "reference": None,
        "context": ctx,
        "metadata": {
            "cluster": "ragtruth",
            "task_type": src["task_type"],
            "model": resp["model"],
            "source_id": resp["source_id"],
            "human_hallucinated": bool(resp["labels"]),
            "human_label_types": label_types(resp),
            "n_spans": len(resp["labels"]),
        },
    }


def critique(resp: dict) -> str:
    if not resp["labels"]:
        return "Human annotators found no unsupported content."
    spans = [
        f'"{x["text"].strip()[:200]}" ({x["label_type"]})'
        for x in resp["labels"][:2]
        if x.get("text")
    ]
    return (
        "Annotators flagged: " + "; ".join(spans)
        if spans
        else "Annotators flagged unsupported content."
    )


def evaluators() -> list[dict]:
    applies = {"cluster": ["ragtruth"]}
    return [
        {
            "name": "rt_faithfulness",
            "type": "l3.rag_triad",
            "params": {
                "judge": {"provider": "azure_openai"},
                "metrics": ["faithfulness"],
                # v1 used 0.999 (one unsupported claim fails the answer): recall 95%,
                # specificity 31%. A claim-share threshold tolerates the decomposer's
                # pedantic "not explicitly stated" verdicts on harmless paraphrase.
                "thresholds": {"faithfulness": 0.75},
                "applies_to": applies,
            },
        },
        {
            "name": "rt_hallucination",
            "type": "l3.binary_judge",
            "params": {
                "judge": {"provider": "azure_openai"},
                "include_context": True,
                # self-consistency: single-call kappa was 0.44-0.53 with large run-to-run noise
                "votes": 3,
                "rubric": (
                    "The CONTEXT is the only source of truth for a retrieval-augmented assistant. "
                    "Judge like a careful human fact-checker, not a pedant. FAIL only for a material "
                    "hallucination: (a) a claim that contradicts the context, or (b) a specific, "
                    "checkable fact (a number, date, name, place, hour, price, feature, event or "
                    "quoted opinion) that the context does not contain and that a reader would rely on. "
                    "PASS otherwise. All of these are acceptable and must NOT cause a FAIL: paraphrase, "
                    "synonyms, reordering, omission, summarising or generalising what the context says "
                    "(e.g. 'other offences' for listed charges), reasonable inferences a reader would "
                    "draw from the context, generic connective or framing phrases ('known for', "
                    "'customers love', 'a great choice'), spelling, punctuation or capitalisation "
                    "variants of names, and common-knowledge definitions that do not conflict with "
                    "the context. When unsure whether a detail is material, PASS."
                ),
                "auto_fail": [
                    "The output states a number, date, name, address, hour or price that contradicts the context.",
                    "The output reports an event, feature or opinion as coming from the sources that the sources plainly do not mention.",
                ],
                "applies_to": applies,
            },
        },
    ]


def dump(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main() -> int:
    if not (RAW / "response.jsonl").exists() or not (RAW / "source_info.jsonl").exists():
        print(f"raw RAGTruth files missing in {RAW}. Download them with:\n  {DOWNLOAD_HINT}")
        return 1
    resps = read_jsonl(RAW / "response.jsonl")
    srcs = {s["source_id"]: s for s in read_jsonl(RAW / "source_info.jsonl")}
    rng = random.Random(SEED)

    test = [r for r in resps if r["split"] == "test"]
    train = [r for r in resps if r["split"] == "train"]
    models = sorted({r["model"] for r in resps})
    cells: dict[tuple[str, str], list[dict]] = collections.defaultdict(list)
    for r in test:
        cells[(srcs[r["source_id"]]["task_type"], r["model"])].append(r)

    chosen: list[dict] = []
    for ti, task in enumerate(TASKS):
        for mi, model in enumerate(models):
            # 15 = 8+7; alternate which side gets the extra one
            want_h = 8 if (ti + mi) % 2 == 0 else 7
            chosen += sample_cell(
                sorted(cells[(task, model)], key=lambda r: int(r["id"])), rng, PER_CELL, want_h
            )
    items = [build_item(r, srcs[r["source_id"]]) for r in chosen]
    obs = [
        {
            "item_id": it["external_id"],
            "epoch": 0,
            "observation": {"output": r["response"], "retrieved": it["context"]},
        }
        for it, r in zip(items, chosen, strict=True)
    ]
    test_sources = {r["source_id"] for r in chosen}

    # calibration: train split, disjoint sources, spread across models (round-robin)
    cal_rows: list[dict] = []
    used_sources = set(test_sources)
    for task in TASKS:
        for hallucinated in (False, True):
            pool = [
                r
                for r in train
                if srcs[r["source_id"]]["task_type"] == task
                and bool(r["labels"]) == hallucinated
                and r["source_id"] not in test_sources
            ]
            pool.sort(key=lambda r: int(r["id"]))
            rng.shuffle(pool)
            by_model = {m: [r for r in pool if r["model"] == m] for m in models}
            picked: list[dict] = []
            while len(picked) < CAL_PER_GROUP:
                progressed = False
                for m in models:
                    while by_model[m] and by_model[m][0]["source_id"] in used_sources:
                        by_model[m].pop(0)
                    if by_model[m] and len(picked) < CAL_PER_GROUP:
                        r = by_model[m].pop(0)
                        used_sources.add(r["source_id"])
                        picked.append(r)
                        progressed = True
                if not progressed:
                    break
            cal_rows += picked
    cal_sources = {r["source_id"] for r in cal_rows}
    assert not cal_sources & test_sources, "calibration/test source overlap"
    cal_examples = []
    for r in cal_rows:
        it = build_item(r, srcs[r["source_id"]])
        cal_examples.append(
            {
                "case": {
                    "id": f"cal-{it['external_id']}",
                    "input": it["input"],
                    "reference": None,
                    "context": it["context"],
                    "metadata": {"cluster": "ragtruth"},
                },
                "observation": {"output": r["response"], "retrieved": it["context"]},
                "human_label": not r["labels"],
                "critique": critique(r),
                "split": "dev",
            }
        )
    calibration = [{"evaluator": j, **ex} for j in JUDGES for ex in cal_examples]

    dump(HERE / "items.json", items)
    with (HERE / "observations.jsonl").open("w", encoding="utf-8") as fh:
        for o in obs:
            fh.write(json.dumps(o, ensure_ascii=False) + "\n")
    dump(HERE / "calibration.json", calibration)
    dump(HERE / "evaluators.json", evaluators())

    # summary
    print(f"{'task':9} {'model':20} {'n':>3} {'halluc':>6} {'clean':>5}")
    tot = collections.Counter()
    for task in TASKS:
        for m in models:
            sub = [
                i
                for i in items
                if i["metadata"]["task_type"] == task and i["metadata"]["model"] == m
            ]
            h = sum(i["metadata"]["human_hallucinated"] for i in sub)
            print(f"{task:9} {m:20} {len(sub):>3} {h:>6} {len(sub) - h:>5}")
            tot["n"] += len(sub)
            tot["h"] += h
    print(f"{'total':30} {tot['n']:>3} {tot['h']:>6} {tot['n'] - tot['h']:>5}")
    print(
        f"\ncalibration: {len(cal_examples)} examples x {len(JUDGES)} judges = {len(calibration)} entries"
    )
    cc = collections.Counter(
        (srcs[r["source_id"]]["task_type"], "clean" if not r["labels"] else "halluc")
        for r in cal_rows
    )
    print("  per group:", dict(sorted(cc.items())))
    print("  models:", dict(collections.Counter(r["model"] for r in cal_rows)))
    print(f"  source overlap with test items: {len(cal_sources & test_sources)} (must be 0)")
    for name in ("items.json", "observations.jsonl", "calibration.json", "evaluators.json"):
        print(f"  {name}: {(HERE / name).stat().st_size / 1024:.0f} KiB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
