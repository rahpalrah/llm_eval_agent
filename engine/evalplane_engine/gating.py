"""Gate evaluation: ``evaluate_gate(policy, candidate, baseline) -> GateDecision``.

Run summary shape (``candidate`` and ``baseline``)::

    {
      "evaluators": {
        "<name>": {
          "scores": {item_id: score | [score per epoch]},   # numeric per item
          "labels": {item_id: "pass"|"fail"|"error"|"skip"}, # optional
          "value": float                                     # optional pre-aggregated metric
        }
      },
      "clusters": {item_id: cluster_id},                     # optional, for clustered SEs
      # candidate only, for require_calibrated_judges:
      "l3_gating": {"<name>": {"version": 3,
                               "calibration": {"passed": true, "evaluator_version": 3} | None}}
    }

Check kinds: ``absolute`` (failure count <= max_failures), ``ceiling`` (observed <= max),
``floor`` (observed >= min), ``non_regression`` (blocks only when the paired-difference 95% CI
lies wholly below ``-tolerance``). Observed for ceiling/floor is ``value`` if present, else the
mean of the per-item scores. There is no weighted composite.
"""

from __future__ import annotations

import math
from typing import Any

from .stats import paired_diff

_FAIL_LABELS = {"fail", "error"}


class GateDecision(dict):
    """``{"passed", "checks", "pass_all_rate"}`` as a dict with attribute access."""

    @property
    def passed(self) -> bool:
        return self["passed"]

    @property
    def checks(self) -> list[dict]:
        return self["checks"]

    @property
    def pass_all_rate(self) -> float | None:
        return self["pass_all_rate"]

    def to_dict(self) -> dict:
        return dict(self)


def _ev(run: dict | None, name: str) -> dict:
    return ((run or {}).get("evaluators") or {}).get(name) or {}


def _scores(ev: dict) -> dict[str, Any]:
    if ev.get("scores"):
        return dict(ev["scores"])
    if ev.get("labels"):  # fall back to labels: pass=1, fail/error=0, skip dropped
        return {k: 1.0 if v == "pass" else 0.0 for k, v in ev["labels"].items() if v != "skip"}
    return {}


def _observed(ev: dict) -> float | None:
    if ev.get("value") is not None:
        return float(ev["value"])
    sc = _scores(ev)
    if not sc:
        return None
    per_item = []
    for v in sc.values():
        vals = [x for x in (v if isinstance(v, (list, tuple)) else [v]) if x is not None]
        if vals:
            per_item.append(sum(vals) / len(vals))
    return sum(per_item) / len(per_item) if per_item else None


def _item_means(ev: dict) -> list[float]:
    out = []
    for v in (ev.get("scores") or {}).values():
        vals = [x for x in (v if isinstance(v, (list, tuple)) else [v]) if x is not None]
        if vals:
            out.append(sum(vals) / len(vals))
    return out


def _failures(ev: dict) -> int | None:
    if ev.get("labels"):
        return sum(1 for v in ev["labels"].values() if v in _FAIL_LABELS)
    if ev.get("scores"):
        return sum(1 for m in _item_means(ev) if m < 0.5)
    return None


def _check(check: dict, candidate: dict, baseline: dict | None, seed: int) -> dict:
    name, kind = check["evaluator"], check["kind"]
    out: dict[str, Any] = {
        "evaluator": name,
        "kind": kind,
        "passed": True,
        "observed": None,
        "reason": "",
    }
    ev = _ev(candidate, name)
    if not ev:
        out.update(passed=False, reason=f"no results for evaluator {name!r} in candidate run")
        return out
    if kind == "absolute":
        fails = _failures(ev)
        limit = check.get("max_failures", 0)
        out["observed"] = fails
        if fails is None:
            out.update(passed=False, reason="no labels or scores to count failures")
        elif fails > limit:
            out.update(passed=False, reason=f"{fails} failures > max_failures {limit}")
        else:
            out["reason"] = f"{fails} failures <= {limit}"
    elif kind in ("ceiling", "floor"):
        obs = _observed(ev)
        out["observed"] = obs
        if obs is None:
            out.update(passed=False, reason="no observed value")
        elif kind == "ceiling":
            out["passed"] = obs <= check["max"]
            out["reason"] = f"{obs:.4f} {'<=' if out['passed'] else '>'} max {check['max']}"
        else:
            out["passed"] = obs >= check["min"]
            out["reason"] = f"{obs:.4f} {'>=' if out['passed'] else '<'} min {check['min']}"
    elif kind == "non_regression":
        tol = check.get("tolerance", 0.0)
        base_ev = _ev(baseline, name)
        if not base_ev:
            out["reason"] = "no baseline results; non_regression not enforced"
            return out
        pd = paired_diff(
            _scores(ev), _scores(base_ev), (candidate or {}).get("clusters"), seed=seed
        )
        out["observed"] = pd["mean_diff"]
        if pd["ci95"] is None:
            out["reason"] = "no items in common with baseline; not enforced"
            return out
        out["ci95"] = pd["ci95"]
        out["n_items"] = pd["n_items"]
        if pd["ci95"][1] < -tol:
            out.update(
                passed=False, reason=f"CI upper bound {pd['ci95'][1]:.4f} < -tolerance {-tol}"
            )
        else:
            out["reason"] = f"CI [{pd['ci95'][0]:.4f}, {pd['ci95'][1]:.4f}] not wholly below -{tol}"
    else:
        out.update(passed=False, reason=f"unknown check kind {kind!r}")
    return out


def _calibration_checks(candidate: dict) -> list[dict]:
    out = []
    for name, info in sorted((candidate.get("l3_gating") or {}).items()):
        cal = info.get("calibration")
        version = info.get("version")
        if not cal:
            ok, why = False, "no calibration for gating L3 evaluator"
        elif not cal.get("passed"):
            ok, why = False, "calibration did not pass (kappa/TPR/TNR below targets)"
        elif version is not None and cal.get("evaluator_version") != version:
            ok = False
            why = f"calibration is for version {cal.get('evaluator_version')}, current is {version}"
        else:
            ok, why = True, "calibrated"
        out.append(
            {
                "evaluator": name,
                "kind": "calibrated_judge",
                "passed": ok,
                "observed": None,
                "reason": why,
            }
        )
    return out


def _pass_all_rate(policy: dict, candidate: dict) -> float | None:
    per_item: dict[str, bool] = {}
    for check in policy.get("checks", []):
        labels = _ev(candidate, check["evaluator"]).get("labels") or {}
        for item, label in labels.items():
            if label == "skip":
                continue
            per_item[item] = per_item.get(item, True) and label == "pass"
    return sum(per_item.values()) / len(per_item) if per_item else None


def evaluate_gate(
    policy: dict, candidate: dict, baseline: dict | None = None, *, seed: int = 0
) -> GateDecision:
    checks = [_check(c, candidate, baseline, seed) for c in policy.get("checks", [])]
    if policy.get("require_calibrated_judges"):
        checks += _calibration_checks(candidate)
    rate = _pass_all_rate(policy, candidate)
    if rate is not None and math.isnan(rate):
        rate = None
    return GateDecision(passed=all(c["passed"] for c in checks), checks=checks, pass_all_rate=rate)
