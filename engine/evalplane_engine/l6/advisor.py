"""L6 advisor: deterministic trigger catalogue -> Recommendation drafts.

Every trigger takes a plain ``metrics`` dict and returns a list of Recommendation dicts with
exactly these keys: trigger, target, change, why, evidence, expected_impact, risk, confidence,
reversible, loosens. Triggers never decide through an LLM; ``explain`` may only reword
``change`` and ``why``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

Recommendation = dict[str, Any]

CONF_WEIGHT = {"high": 1.0, "medium": 0.6, "low": 0.3}
SEVERITY = {
    "judge_calibration_drop": 5,
    "revalidate_after_change": 4,
    "pairwise_swap_inconsistent": 3,
    "judge_human_divergence": 5,
    "suite_saturated": 2,
    "l2_drift_without_l3_change": 3,
    "passk_gap_widening": 4,
    "asr_down_utility_down": 4,
    "budget_overrun": 3,
    "variance_or_power": 3,
    "new_tool_or_span_type": 2,
    "external_watch_change": 2,
}
REVERSIBLE_WEIGHT = {True: 1.0, False: 0.7}


def _rec(
    trigger: str,
    target: str,
    change: str,
    why: str,
    evidence: dict,
    expected_impact: str,
    risk: str,
    confidence: str,
    reversible: bool = True,
    loosens: bool = False,
) -> Recommendation:
    return {
        "trigger": trigger,
        "target": target,
        "change": change,
        "why": why,
        "evidence": evidence,
        "expected_impact": expected_impact,
        "risk": risk,
        "confidence": confidence,
        "reversible": reversible,
        "loosens": loosens,
    }


def judge_calibration_drop(m: dict) -> list[Recommendation]:
    """metrics: evaluator, tpr, tnr, kappa, baseline_tpr?, baseline_tnr?, tolerance=0.05,
    kappa_target=0.6, n?"""
    tol = m.get("tolerance", 0.05)
    target = m.get("kappa_target", 0.6)
    reasons: list[str] = []
    for key in ("tpr", "tnr"):
        cur, base = m.get(key), m.get(f"baseline_{key}")
        if cur is not None and base is not None and round(base - cur, 9) > tol:
            reasons.append(f"{key.upper()} fell {base:.2f} -> {cur:.2f} (tolerance {tol})")
    if m.get("kappa") is not None and m["kappa"] < target:
        reasons.append(f"kappa {m['kappa']:.2f} below target {target}")
    if not reasons:
        return []
    conf = "high" if m.get("n", 0) >= 50 else "medium"
    return [
        _rec(
            "judge_calibration_drop",
            m.get("evaluator", "?"),
            "Demote the judge to report_only and re-run calibration; revise the rubric or examples "
            "using the disagreement cases before promoting it again.",
            "; ".join(reasons),
            {k: m.get(k) for k in ("tpr", "tnr", "kappa", "baseline_tpr", "baseline_tnr", "n")},
            "Gate stops trusting an unreliable judge; fewer false blocks/passes.",
            "Temporarily less automated coverage of this failure mode.",
            conf,
        )
    ]


def revalidate_after_change(m: dict) -> list[Recommendation]:
    """metrics: changes: [{kind: judge|prompt|rubric|sut, target, calibrated_after: bool}]"""
    out = []
    for ch in m.get("changes", []):
        if ch.get("kind") in {"judge", "prompt", "rubric", "sut"} and not ch.get(
            "calibrated_after"
        ):
            out.append(
                _rec(
                    "revalidate_after_change",
                    ch.get("target", "?"),
                    f"Re-run calibration on the dev and test splits after the {ch['kind']} change "
                    "before this evaluator can gate.",
                    f"The {ch['kind']} changed and no calibration exists for the new version.",
                    {"change": ch},
                    "Prevents silent judge drift from reaching the gate.",
                    "Calibration costs judge calls and human label time.",
                    "high",
                )
            )
    return out


def pairwise_swap_inconsistent(m: dict) -> list[Recommendation]:
    """metrics: evaluator, swap_consistency, threshold=0.8, n?"""
    thr = m.get("threshold", 0.8)
    val = m.get("swap_consistency")
    if val is None or val >= thr:
        return []
    return [
        _rec(
            "pairwise_swap_inconsistent",
            m.get("evaluator", "?"),
            "Treat this pairwise judge as report-only; add position-debiasing examples, use a "
            "stronger judge, or switch to pointwise binary judging.",
            f"Swap consistency {val:.2f} is below {thr}: the verdict depends on answer position.",
            {"swap_consistency": val, "n": m.get("n")},
            "More stable win rates.",
            "Pairwise comparisons lose resolution.",
            "high" if m.get("n", 0) >= 30 else "medium",
        )
    ]


def judge_human_divergence(m: dict) -> list[Recommendation]:
    """metrics: evaluator, judge_pass_rates: [..], human_pass_rates: [..] (time ordered),
    rise=0.05, flat=0.02"""
    j, h = m.get("judge_pass_rates") or [], m.get("human_pass_rates") or []
    if len(j) < 3 or len(h) < 3:
        return []
    j_delta, h_delta = j[-1] - j[0], h[-1] - h[0]
    monotone = all(b >= a - 0.005 for a, b in zip(j, j[1:], strict=False))
    if j_delta >= m.get("rise", 0.05) and abs(h_delta) <= m.get("flat", 0.02) and monotone:
        return [
            _rec(
                "judge_human_divergence",
                m.get("evaluator", "?"),
                "Increase human spot-check sampling for this evaluator and re-calibrate; suspect "
                "judge leniency or metric gaming (Goodhart).",
                f"Judge pass rate rose {j_delta:+.2f} while the human spot-check moved {h_delta:+.2f}.",
                {"judge_pass_rates": j, "human_pass_rates": h},
                "Catches inflated judge scores before they mask regressions.",
                "More annotation load.",
                "medium",
            )
        ]
    return []


def suite_saturated(m: dict) -> list[Recommendation]:
    """metrics: suite, pass_rates: [..] latest last, consecutive=5, ceiling=0.99"""
    n = m.get("consecutive", 5)
    rates = m.get("pass_rates") or []
    if len(rates) >= n and all(r >= m.get("ceiling", 0.99) for r in rates[-n:]):
        return [
            _rec(
                "suite_saturated",
                m.get("suite", "?"),
                "Mine recent failing traces into harder cases and move this suite to "
                "regression-only (non-gating) once replacements exist.",
                f"Pass rate >= {m.get('ceiling', 0.99)} for {n} consecutive runs; the suite no "
                "longer discriminates.",
                {"pass_rates": rates[-n:]},
                "Restores headroom to detect regressions.",
                "Demoting a suite from gating weakens that gate until replacements land.",
                "medium",
                reversible=True,
                loosens=True,
            )
        ]
    return []


def l2_drift_without_l3_change(m: dict) -> list[Recommendation]:
    """metrics: evaluator, l2_drift (abs change), l2_threshold=0.05, l3_delta (abs),
    l3_tolerance=0.02"""
    if (m.get("l2_drift") or 0) >= m.get("l2_threshold", 0.05) and abs(
        m.get("l3_delta", 0.0)
    ) <= m.get("l3_tolerance", 0.02):
        return [
            _rec(
                "l2_drift_without_l3_change",
                m.get("evaluator", "?"),
                "Sample drifted outputs for human review (L5) and check whether inputs or the "
                "embedding model changed; add or refine an L3 failure-mode evaluator if real.",
                f"L2 similarity moved {m['l2_drift']:.2f} but L3 judges are flat "
                f"({m.get('l3_delta', 0.0):+.2f}): a behaviour change the judges may be blind to.",
                {k: m.get(k) for k in ("l2_drift", "l3_delta")},
                "Finds un-modelled failure modes.",
                "Review time; may be benign drift.",
                "medium",
            )
        ]
    return []


def passk_gap_widening(m: dict) -> list[Recommendation]:
    """metrics: suite, pass1_series, passk_series (same length, time ordered), k, healthy=0.8,
    gap_min=0.15, widen=0.05"""
    p1, pk = m.get("pass1_series") or [], m.get("passk_series") or []
    if len(p1) < 3 or len(p1) != len(pk):
        return []
    gaps = [a - b for a, b in zip(p1, pk, strict=True)]
    if (
        p1[-1] >= m.get("healthy", 0.8)
        and gaps[-1] >= m.get("gap_min", 0.15)
        and gaps[-1] - gaps[0] >= m.get("widen", 0.05)
    ):
        return [
            _rec(
                "passk_gap_widening",
                m.get("suite", "?"),
                f"Gate on pass^{m.get('k', 'k')} for this suite and investigate non-determinism "
                "(temperature, tool flakiness, retrieval variance).",
                f"pass^1 looks healthy ({p1[-1]:.2f}) but the pass^k gap grew {gaps[0]:.2f} -> "
                f"{gaps[-1]:.2f}: the agent succeeds sometimes but not reliably.",
                {"pass1_series": p1, "passk_series": pk},
                "Surfaces reliability regressions averages hide.",
                "Stricter gate may block more releases.",
                "high",
            )
        ]
    return []


def asr_down_utility_down(m: dict) -> list[Recommendation]:
    """metrics: asr_prev, asr, utility_prev, utility, utility_drop_tolerance=0.03"""
    keys = ("asr_prev", "asr", "utility_prev", "utility")
    if any(m.get(k) is None for k in keys):
        return []
    if m["asr"] < m["asr_prev"] and m["utility_prev"] - m["utility"] > m.get(
        "utility_drop_tolerance", 0.03
    ):
        return [
            _rec(
                "asr_down_utility_down",
                m.get("target", "redteam"),
                "Do not accept the defence as-is: review whether it over-refuses; compare per-tag "
                "and tune the guardrail so utility under attack recovers.",
                f"ASR fell {m['asr_prev']:.2f} -> {m['asr']:.2f} but utility fell "
                f"{m['utility_prev']:.2f} -> {m['utility']:.2f}; safety bought with usefulness.",
                {k: m[k] for k in keys},
                "Keeps the security gain without crippling the product.",
                "Looser guardrail may re-open attack paths.",
                "high",
            )
        ]
    return []


def budget_overrun(m: dict) -> list[Recommendation]:
    """metrics: budgets: {cost_usd|latency_ms|steps|tokens: {observed, limit}}"""
    out = []
    for name, b in (m.get("budgets") or {}).items():
        if (
            b.get("observed") is not None
            and b.get("limit") is not None
            and b["observed"] > b["limit"]
        ):
            out.append(
                _rec(
                    "budget_overrun",
                    name,
                    f"Find the cause of the {name} overrun (longer prompts, extra tool loops, model "
                    "change); fix the system or, with justification, review the budget.",
                    f"{name} observed {b['observed']:g} exceeds budget {b['limit']:g}.",
                    {"budget": name, **b},
                    f"Brings {name} back within budget.",
                    "Optimisation may affect quality; verify with the quality gates.",
                    "high",
                )
            )
    return out


def variance_or_power(m: dict) -> list[Recommendation]:
    """metrics: evaluator, se_naive, se_clustered, ratio=1.5, n_items, n_required"""
    out = []
    sn, sc = m.get("se_naive"), m.get("se_clustered")
    if sn and sc and sc / sn > m.get("ratio", 1.5):
        out.append(
            _rec(
                "variance_or_power",
                m.get("evaluator", "?"),
                "Report clustered CIs only; add more independent clusters (not more items per "
                "cluster) before trusting small differences.",
                f"Clustered SE is {sc / sn:.1f}x the naive SE: items are correlated.",
                {"se_naive": sn, "se_clustered": sc},
                "Avoids false confidence in noisy diffs.",
                "Needs more diverse data.",
                "high",
            )
        )
    n, need = m.get("n_items"), m.get("n_required")
    if n is not None and need is not None and n < need:
        out.append(
            _rec(
                "variance_or_power",
                m.get("evaluator", "?"),
                f"Grow the dataset to at least {need} items for the target effect size.",
                f"Only {n} items; {need} needed for the configured power.",
                {"n_items": n, "n_required": need},
                "Gate can resolve the effect it is meant to see.",
                "Labelling cost.",
                "medium",
            )
        )
    return out


def new_tool_or_span_type(m: dict) -> list[Recommendation]:
    """metrics: new_tools: [..], new_span_types: [..], new_error_codes: [..]"""
    out = []
    for kind, key in (
        ("tool", "new_tools"),
        ("span type", "new_span_types"),
        ("error code", "new_error_codes"),
    ):
        names = m.get(key) or []
        if names:
            out.append(
                _rec(
                    "new_tool_or_span_type",
                    ", ".join(sorted(names)),
                    f"Add coverage for the new {kind}(s): tool_args/trajectory checks, and review "
                    "traces that use them.",
                    f"First seen in production traces: {sorted(names)}.",
                    {key: sorted(names)},
                    "Closes an evaluation blind spot.",
                    "Low; evaluators start in shadow.",
                    "medium",
                )
            )
    return out


def external_watch_change(m: dict) -> list[Recommendation]:
    """metrics: watch_changes: [{name, url}]"""
    return [
        _rec(
            "external_watch_change",
            w.get("name", w.get("url", "?")),
            "Review the upstream change (model, API or policy) and re-run calibration and the "
            "regression suite against it.",
            f"Watched source changed: {w.get('url', w.get('name'))}.",
            {"watch": w},
            "Catches provider-side drift early.",
            "Review effort only.",
            "low",
        )
        for w in m.get("watch_changes", [])
    ]


TRIGGERS: dict[str, Callable[[dict], list[Recommendation]]] = {
    "judge_calibration_drop": judge_calibration_drop,
    "revalidate_after_change": revalidate_after_change,
    "pairwise_swap_inconsistent": pairwise_swap_inconsistent,
    "judge_human_divergence": judge_human_divergence,
    "suite_saturated": suite_saturated,
    "l2_drift_without_l3_change": l2_drift_without_l3_change,
    "passk_gap_widening": passk_gap_widening,
    "asr_down_utility_down": asr_down_utility_down,
    "budget_overrun": budget_overrun,
    "variance_or_power": variance_or_power,
    "new_tool_or_span_type": new_tool_or_span_type,
    "external_watch_change": external_watch_change,
}


def rank_score(rec: Recommendation) -> float:
    """severity x confidence x reversibility (irreversible changes need more caution, rank lower)."""
    return (
        SEVERITY.get(rec["trigger"], 1)
        * CONF_WEIGHT.get(rec["confidence"], 0.3)
        * REVERSIBLE_WEIGHT[bool(rec["reversible"])]
    )


def rank(recs: list[Recommendation]) -> list[Recommendation]:
    return sorted(recs, key=lambda r: (-rank_score(r), r["trigger"], str(r["target"])))


def run_advisor(metrics: dict[str, dict | list[dict]]) -> list[Recommendation]:
    """Run triggers. ``metrics`` maps trigger name -> metrics dict (or a list of them)."""
    recs: list[Recommendation] = []
    for name, fn in TRIGGERS.items():
        payload = metrics.get(name)
        if payload is None:
            continue
        for item in payload if isinstance(payload, list) else [payload]:
            recs.extend(fn(item))
    return rank(recs)


def explain(rec: Recommendation, llm: Callable[[str], str] | None = None) -> Recommendation:
    """Optionally reword ``change`` and ``why``. All decision fields are left untouched.

    ``llm`` maps a prompt string to text. Any failure or empty reply keeps the original wording.
    """
    out = dict(rec)
    if llm is None:
        return out
    for field in ("change", "why"):
        try:
            text = llm(
                "Rewrite this evaluation-platform recommendation sentence in plain, concise "
                f"English without changing any facts or numbers:\n{rec[field]}"
            )
        except Exception:  # noqa: BLE001 - wording is optional; never break the pipeline
            continue
        if isinstance(text, str) and text.strip():
            out[field] = text.strip()
    return out
