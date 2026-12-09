"""exact_match, regex, json_schema, contains, forbidden."""

from __future__ import annotations

import json
import re

import jsonschema

from ..base import BaseEvaluator, as_text
from ..registry import register, schema
from ..types import EvalCase, EvalContext, EvalResult, Observation

_FLAGS = {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL, "x": re.VERBOSE}


def _norm(text: str, *, case_sensitive: bool, strip: bool, collapse_ws: bool) -> str:
    if strip:
        text = text.strip()
    if collapse_ws:
        text = re.sub(r"\s+", " ", text)
    return text if case_sensitive else text.lower()


@register(
    "l1.exact_match",
    layer="L1",
    description="Output equals the expected string (params.expected or case.reference).",
    params_schema=schema(
        {
            "expected": {"type": ["string", "number", "boolean"]},
            "case_sensitive": {"type": "boolean"},
            "strip": {"type": "boolean"},
            "collapse_whitespace": {"type": "boolean"},
            "target": {"enum": ["output", "input"]},
        }
    ),
)
class ExactMatch(BaseEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        p = self.params
        expected = p.get("expected", case.reference)
        if expected is None:
            return self.result("error", None, "no expected value (params.expected or reference)")
        kw = {
            "case_sensitive": p.get("case_sensitive", True),
            "strip": p.get("strip", True),
            "collapse_ws": p.get("collapse_whitespace", False),
        }
        got = _norm(self.text_of(case, obs), **kw)
        want = _norm(as_text(expected), **kw)
        ok = got == want
        return self.result(
            "pass" if ok else "fail",
            1.0 if ok else 0.0,
            "exact match" if ok else "output differs from expected",
        )


@register(
    "l1.regex",
    layer="L1",
    description="Output matches (or, with must_match=false, must not match) a regex.",
    params_schema=schema(
        {
            "pattern": {"type": "string"},
            "flags": {"type": "string", "pattern": "^[imsx]*$"},
            "must_match": {"type": "boolean"},
            "target": {"enum": ["output", "input"]},
        },
        ["pattern"],
    ),
)
class RegexEval(BaseEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        p = self.params
        flags = 0
        for ch in p.get("flags", ""):
            flags |= _FLAGS[ch]
        found = re.search(p["pattern"], self.text_of(case, obs), flags) is not None
        must = p.get("must_match", True)
        ok = found == must
        why = "pattern found" if found else "pattern not found"
        return self.result("pass" if ok else "fail", 1.0 if ok else 0.0, why)


def _parse_json(text: str):
    text = text.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    return json.loads(text)


@register(
    "l1.json_schema",
    layer="L1",
    description="Output parses as JSON and validates against a JSON Schema.",
    params_schema=schema({"schema": {"type": ["object", "boolean"]}}, ["schema"]),
)
class JsonSchemaEval(BaseEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        out = obs.output
        try:
            data = _parse_json(out) if isinstance(out, str) else out
        except json.JSONDecodeError as exc:
            return self.result("fail", 0.0, f"output is not valid JSON: {exc.msg}")
        validator = jsonschema.Draft202012Validator(self.params["schema"])
        errors = sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path))
        if errors:
            msgs = [
                f"{'/'.join(map(str, e.absolute_path)) or '$'}: {e.message}" for e in errors[:5]
            ]
            return self.result("fail", 0.0, "; ".join(msgs), metadata={"error_count": len(errors)})
        return self.result("pass", 1.0, "valid against schema")


_VALUES = {"type": "array", "items": {"type": "string"}, "minItems": 1}


@register(
    "l1.contains",
    layer="L1",
    description="Output contains all (or any) of the given strings.",
    params_schema=schema(
        {
            "values": _VALUES,
            "mode": {"enum": ["all", "any"]},
            "case_sensitive": {"type": "boolean"},
            "target": {"enum": ["output", "input"]},
        },
        ["values"],
    ),
)
class Contains(BaseEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        p = self.params
        cs = p.get("case_sensitive", False)
        text = self.text_of(case, obs)
        hay = text if cs else text.lower()
        hits = [v for v in p["values"] if (v if cs else v.lower()) in hay]
        ok = len(hits) == len(p["values"]) if p.get("mode", "all") == "all" else bool(hits)
        missing = [v for v in p["values"] if v not in hits]
        return self.result(
            "pass" if ok else "fail",
            len(hits) / len(p["values"]),
            "" if ok else f"missing: {missing}",
            metadata={"missing": missing},
        )


@register(
    "l1.forbidden",
    layer="L1",
    description="Output must not contain any forbidden string or regex.",
    params_schema=schema(
        {
            "values": {"type": "array", "items": {"type": "string"}},
            "patterns": {"type": "array", "items": {"type": "string"}},
            "case_sensitive": {"type": "boolean"},
            "target": {"enum": ["output", "input"]},
        },
    ),
)
class Forbidden(BaseEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        p = self.params
        if not p.get("values") and not p.get("patterns"):
            return self.result("error", None, "values or patterns required")
        cs = p.get("case_sensitive", False)
        text = self.text_of(case, obs)
        hay = text if cs else text.lower()
        hits = [v for v in p.get("values", []) if (v if cs else v.lower()) in hay]
        flags = 0 if cs else re.IGNORECASE
        hits += [r for r in p.get("patterns", []) if re.search(r, text, flags)]
        ok = not hits
        return self.result(
            "pass" if ok else "fail",
            1.0 if ok else 0.0,
            "" if ok else f"forbidden content present: {hits}",
            metadata={"hits": hits},
        )
