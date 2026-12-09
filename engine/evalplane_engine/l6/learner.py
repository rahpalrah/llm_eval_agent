"""L6 learner: novelty clustering of failing/flagged traces -> candidate failure modes.

Pure Python (no numpy). Clustering is average-linkage agglomerative on cosine similarity (no
``k`` needed); a spherical k-means is also provided. The learner only *proposes*: candidates and
evaluator drafts start in ``shadow``/``candidate`` status and need human acceptance.
"""

from __future__ import annotations

import hashlib
import math
import random
import re
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import date, datetime
from typing import Any

from ..l3.providers.stub import hash_embed

Vector = list[float]
MAX_TRACES = 200

_STOP = frozenset(
    "a an the and or but of to in on for with is are was were be been it this that as at by from "
    "i you we they he she not no do does did can could would should please your my our their its "
    "have has had will just so if then than there what which who how why when".split()
)
_WORD = re.compile(r"[a-z0-9']+")
_ERROR_CODE = re.compile(r"\b(?:E[A-Z]*\d{3,}|[A-Z]{2,}(?:_[A-Z0-9]{2,})+|HTTP[ _]?[45]\d{2})\b")


# ---- vector helpers -------------------------------------------------------------------------
def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def centroid(vectors: Sequence[Sequence[float]]) -> Vector:
    dim = len(vectors[0])
    return [sum(v[i] for v in vectors) / len(vectors) for i in range(dim)]


def kmeans_cosine(
    vectors: Sequence[Sequence[float]], k: int, *, seed: int = 0, iters: int = 30
) -> list[int]:
    """Spherical k-means with k-means++ style seeding. Returns a cluster index per vector."""
    n = len(vectors)
    if n == 0:
        return []
    k = max(1, min(k, n))
    rng = random.Random(seed)
    centers = [list(vectors[rng.randrange(n)])]
    while len(centers) < k:
        dist = [min(1 - cosine(v, c) for c in centers) ** 2 for v in vectors]
        total = sum(dist)
        if total == 0:
            centers.append(list(vectors[rng.randrange(n)]))
            continue
        r, acc = rng.random() * total, 0.0
        for v, d in zip(vectors, dist, strict=True):
            acc += d
            if acc >= r:
                centers.append(list(v))
                break
        else:
            centers.append(list(vectors[-1]))
    labels = [0] * n
    for _ in range(iters):
        new = [max(range(k), key=lambda c, v=v: cosine(v, centers[c])) for v in vectors]
        if new == labels and _ > 0:
            break
        labels = new
        for c in range(k):
            members = [vectors[i] for i in range(n) if labels[i] == c]
            if members:
                centers[c] = centroid(members)
    return labels


def agglomerative_cosine(
    vectors: Sequence[Sequence[float]], threshold: float = 0.5
) -> list[list[int]]:
    """Average-linkage agglomerative clustering; merge while best similarity >= threshold."""
    n = len(vectors)
    sim: dict[tuple[int, int], float] = {}
    for i in range(n):
        for j in range(i + 1, n):
            sim[(i, j)] = cosine(vectors[i], vectors[j])
    members: dict[int, list[int]] = {i: [i] for i in range(n)}
    while len(members) > 1 and sim:
        (a, b), best = max(sim.items(), key=lambda kv: (kv[1], -kv[0][0], -kv[0][1]))
        if best < threshold:
            break
        sa, sb = len(members[a]), len(members[b])
        del sim[(a, b)]
        for x in members:
            if x in (a, b):
                continue
            ka, kb = (min(a, x), max(a, x)), (min(b, x), max(b, x))
            merged = (sa * sim.pop(ka) + sb * sim.pop(kb)) / (sa + sb)
            sim[(min(a, x), max(a, x))] = merged
        members[a] = members[a] + members.pop(b)
    return sorted(members.values(), key=lambda m: (-len(m), m[0]))


# ---- text helpers ---------------------------------------------------------------------------
def _to_day(d: Any) -> date:
    if isinstance(d, datetime):
        return d.date()
    if isinstance(d, date):
        return d
    return datetime.fromisoformat(str(d).replace("Z", "+00:00")).date()


def _terms(text: str) -> list[str]:
    return [w for w in _WORD.findall(text.lower()) if w not in _STOP and len(w) > 2]


def top_terms(texts: Sequence[str], n: int = 5) -> list[str]:
    df: Counter[str] = Counter()
    for t in texts:
        df.update(set(_terms(t)))
    return [w for w, _ in sorted(df.items(), key=lambda kv: (-kv[1], kv[0]))[:n]]


def common_phrase(texts: Sequence[str], min_share: float = 0.8) -> str | None:
    """Longest 2-4 word phrase present in at least ``min_share`` of texts (stop-word only skipped)."""
    if not texts:
        return None
    need = max(2, math.ceil(min_share * len(texts)))
    df: Counter[str] = Counter()
    for t in texts:
        words = _WORD.findall(t.lower())
        grams = {
            " ".join(words[i : i + L])
            for L in (2, 3, 4)
            for i in range(len(words) - L + 1)
            if any(w not in _STOP for w in words[i : i + L])
        }
        df.update(grams)
    cands = [g for g, c in df.items() if c >= need]
    return max(cands, key=lambda g: (len(g.split()), df[g], g)) if cands else None


def common_error_code(texts: Sequence[str], min_share: float = 0.8) -> str | None:
    need = max(2, math.ceil(min_share * len(texts))) if texts else 0
    df: Counter[str] = Counter()
    for t in texts:
        df.update(set(_ERROR_CODE.findall(t)))
    best = [c for c, n in df.items() if n >= need]
    return sorted(best, key=lambda c: (-df[c], c))[0] if best else None


# ---- novelty on structure -------------------------------------------------------------------
def detect_novelty(
    traces: Sequence[dict],
    known_tools: Sequence[str] = (),
    known_span_types: Sequence[str] = (),
    known_error_codes: Sequence[str] = (),
) -> dict[str, list[str]]:
    """New tool names, span types and error codes (traces carry ``tools``, ``span_types``,
    ``error_code``/``error_codes``). Output feeds the advisor's ``new_tool_or_span_type``."""
    tools: set[str] = set()
    spans: set[str] = set()
    codes: set[str] = set()
    for t in traces:
        tools.update(t.get("tools") or [])
        spans.update(t.get("span_types") or [])
        codes.update(t.get("error_codes") or [])
        if t.get("error_code"):
            codes.add(t["error_code"])
        codes.update(_ERROR_CODE.findall(t.get("text") or ""))
    return {
        "new_tools": sorted(tools - set(known_tools)),
        "new_span_types": sorted(spans - set(known_span_types)),
        "new_error_codes": sorted(codes - set(known_error_codes)),
    }


# ---- evaluator drafts -----------------------------------------------------------------------
def draft_evaluator(
    candidate: dict,
    texts: Sequence[str],
    traces: Sequence[dict],
    *,
    sut_family: str | None = None,
    judge_candidates: Sequence[dict] = (),
    budgets: dict | None = None,
) -> dict:
    """Pick the cheapest evaluator that fits: L1 budget/regex/forbidden-string, else an L3
    binary_judge on a model family different from the SUT."""
    key = candidate["key"]
    over = _budget_overrun_share(traces, budgets or {})
    if budgets and over >= 0.8:
        return {
            "type": "l1.budgets",
            "name": key,
            "params": dict(budgets),
            "status": "shadow",
            "rationale": f"{over:.0%} of cluster traces exceed a budget",
        }
    code = common_error_code(texts)
    if code:
        return {
            "type": "l1.regex",
            "name": key,
            "params": {"pattern": re.escape(code), "must_match": False},
            "status": "shadow",
            "rationale": f"error code {code} recurs across the cluster",
        }
    phrase = common_phrase(texts)
    if phrase:
        return {
            "type": "l1.forbidden",
            "name": key,
            "params": {"values": [phrase]},
            "status": "shadow",
            "rationale": f"phrase {phrase!r} recurs across the cluster",
        }
    judge = next(
        (
            j
            for j in judge_candidates
            if not sut_family or str(j.get("family", "")).lower() != sut_family.lower()
        ),
        None,
    )
    spec: dict[str, Any] = {
        "type": "l3.binary_judge",
        "name": key,
        "params": {
            "rubric": f"PASS if the output does NOT exhibit this failure mode: "
            f"{candidate['definition']} FAIL if it does.",
        },
        "status": "shadow",
        "rationale": "no deterministic rule fits; judge needed",
    }
    if judge:
        spec["params"]["judge"] = {
            k: v for k, v in judge.items() if k in ("provider", "model", "deployment", "family")
        }
    else:
        spec["rationale"] += "; no judge of a different family available - configure one"
    return spec


def _budget_overrun_share(traces: Sequence[dict], budgets: dict) -> float:
    if not traces or not budgets:
        return 0.0
    keymap = {
        "max_tokens": "tokens",
        "max_cost_usd": "cost_usd",
        "max_latency_ms": "latency_ms",
        "max_steps": "steps",
    }

    def over(t: dict) -> bool:
        u = t.get("usage") or {}
        tokens = u.get("total_tokens", (u.get("input_tokens") or 0) + (u.get("output_tokens") or 0))
        vals = {
            "tokens": tokens,
            "cost_usd": u.get("cost_usd"),
            "latency_ms": u.get("latency_ms"),
            "steps": u.get("steps"),
        }
        return any(
            vals[keymap[b]] is not None and vals[keymap[b]] > lim
            for b, lim in budgets.items()
            if b in keymap
        )

    return sum(over(t) for t in traces) / len(traces)


# ---- main entry -----------------------------------------------------------------------------
def find_candidates(
    traces: Sequence[dict],
    taxonomy: Sequence[dict],
    *,
    embed: Callable[[list[str]], list[Vector]] | None = None,
    min_size: int = 5,
    min_days: int = 2,
    density_threshold: float = 0.5,
    match_threshold: float = 0.6,
    cluster_threshold: float = 0.45,
    max_per_week: int = 3,
    emitted_this_week: int = 0,
    sut_family: str | None = None,
    judge_candidates: Sequence[dict] = (),
    budgets: dict | None = None,
    existing_keys: Sequence[str] = (),
) -> list[dict]:
    """Emit candidate failure modes from failing/flagged traces.

    A cluster becomes a candidate when it is dense (mean cosine to its centroid >=
    ``density_threshold``), large (>= ``min_size``), recurring over >= ``min_days`` distinct days
    and unmatched (max cosine to every taxonomy centroid < ``match_threshold``). At most
    ``max_per_week - emitted_this_week`` are returned, densest-and-largest first.

    ``traces``: ``{id, text, day, ...}``. ``taxonomy``: ``{key, name, examples? | centroid?}``.
    """
    budget = max(0, max_per_week - emitted_this_week)
    if budget == 0 or not traces:
        return []
    embed = embed or (lambda texts: [hash_embed(t) for t in texts])
    sample = sorted(traces, key=lambda t: str(t["id"]))[:MAX_TRACES]
    vecs = embed([t["text"] for t in sample])
    centers: list[tuple[str, Vector]] = []
    for tax in taxonomy:
        if tax.get("centroid"):
            centers.append((tax["key"], list(tax["centroid"])))
        elif tax.get("examples"):
            centers.append((tax["key"], centroid(embed(list(tax["examples"])))))
    out: list[dict] = []
    for members in agglomerative_cosine(vecs, cluster_threshold):
        if len(members) < min_size:
            continue
        c_vecs = [vecs[i] for i in members]
        cen = centroid(c_vecs)
        density = sum(cosine(v, cen) for v in c_vecs) / len(c_vecs)
        days = sorted({_to_day(sample[i]["day"]) for i in members})
        nearest_key, nearest = max(
            ((k, cosine(cen, c)) for k, c in centers), key=lambda kv: kv[1], default=(None, 0.0)
        )
        if density < density_threshold or len(days) < min_days or nearest >= match_threshold:
            continue
        texts = [sample[i]["text"] for i in members]
        terms = top_terms(texts, 3)
        ids = sorted(str(sample[i]["id"]) for i in members)
        digest = hashlib.sha1(",".join(ids).encode(), usedforsecurity=False).hexdigest()[:6]  # noqa: S324
        key = "-".join(["cand", *terms[:3], digest]) if terms else f"cand-{digest}"
        if key in existing_keys:
            continue
        cand = {
            "key": key,
            "name": "Candidate: " + " / ".join(terms or ["unlabelled cluster"]),
            "definition": (
                f"Recurring failure pattern across {len(members)} flagged traces on {len(days)} "
                f"days; common terms: {', '.join(top_terms(texts, 6))}."
            ),
            "pass_criterion": "The output does not exhibit the pattern shown by the example traces.",
            "status": "candidate",
            "example_trace_ids": ids[:10],
            "size": len(members),
            "days": [d.isoformat() for d in days],
            "density": round(density, 4),
            "nearest_taxonomy": nearest_key,
            "nearest_similarity": round(nearest, 4),
        }
        cand["evaluator_draft"] = draft_evaluator(
            cand,
            texts,
            [sample[i] for i in members],
            sut_family=sut_family,
            judge_candidates=judge_candidates,
            budgets=budgets,
        )
        out.append(cand)
    out.sort(key=lambda c: (-(c["size"] * c["density"]), c["key"]))
    return out[:budget]
