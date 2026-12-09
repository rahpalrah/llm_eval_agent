"""dag: decision graph of extract / binary / multi nodes with mapped scores."""

from __future__ import annotations

import re
from typing import Any

from ..base import EvaluatorError, as_text
from ..registry import register, schema
from ..types import EvalCase, EvalContext, EvalResult, Observation
from .common import JUDGE_SCHEMA, UNTRUSTED, JudgeEvaluator

_NODE = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "type": {"enum": ["extract", "binary", "multi"]},
        "prompt": {"type": "string"},
        "depends_on": {"type": "array", "items": {"type": "string"}},
        "when": {
            "type": "object",
            "properties": {"node": {"type": "string"}, "equals": {}},
            "required": ["node", "equals"],
        },
        "true_score": {"type": "number"},
        "false_score": {"type": "number"},
        "options": {"type": "object", "additionalProperties": {"type": "number"}},
    },
    "required": ["id", "type", "prompt"],
}


def topo_order(nodes: list[dict]) -> list[dict]:
    by_id = {n["id"]: n for n in nodes}
    if len(by_id) != len(nodes):
        raise EvaluatorError("duplicate node ids")
    deps: dict[str, set[str]] = {}
    for n in nodes:
        d = set(n.get("depends_on", []))
        if n.get("when"):
            d.add(n["when"]["node"])
        missing = d - by_id.keys()
        if missing:
            raise EvaluatorError(f"node {n['id']} depends on unknown {sorted(missing)}")
        deps[n["id"]] = d
    order: list[dict] = []
    done: set[str] = set()
    while len(order) < len(nodes):
        ready = [n for n in nodes if n["id"] not in done and deps[n["id"]] <= done]
        if not ready:
            raise EvaluatorError("cycle in DAG nodes")
        for n in ready:
            order.append(n)
            done.add(n["id"])
    return order


@register(
    "l3.dag",
    layer="L3",
    description=(
        "Deterministic decision graph of judge nodes: extract (pull a value), binary "
        "(yes/no mapped to a score), multi (choice mapped to a score); optional `when` branches."
    ),
    params_schema=schema(
        {
            "judge": JUDGE_SCHEMA,
            "nodes": {"type": "array", "items": _NODE, "minItems": 1},
            "aggregate": {"enum": ["mean", "min", "last"]},
            "pass_threshold": {"type": "number", "minimum": 0, "maximum": 1},
        },
        ["judge", "nodes"],
    ),
)
class Dag(JudgeEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        sess = self.session(case, ctx)
        values: dict[str, Any] = {}
        scores: list[float] = []
        trace: list[dict] = []
        base_vars = {
            "input": as_text(case.input),
            "output": as_text(obs.output),
            "reference": as_text(case.reference),
        }
        for node in topo_order(self.params["nodes"]):
            nid, ntype = node["id"], node["type"]
            when = node.get("when")
            if when and values.get(when["node"]) != when["equals"]:
                trace.append({"node": nid, "skipped": True})
                continue
            env = {**base_vars, **values}
            prompt = re.sub(
                r"\{\{(\w+)\}\}", lambda m, env=env: str(env.get(m.group(1), "")), node["prompt"]
            )
            user = (
                f"<INPUT>\n{base_vars['input']}\n</INPUT>\n<OUTPUT>\n{base_vars['output']}\n"
                f"</OUTPUT>\n<INSTRUCTION>\n{prompt}\n</INSTRUCTION>"
            )
            if ntype == "extract":
                data = sess.ask_json(
                    "[task:extract] Extract exactly what the INSTRUCTION asks from the data. "
                    'Reply with JSON {"value": "<extracted text>"}. ' + UNTRUSTED,
                    user,
                )
                values[nid] = str(data.get("value", ""))
            elif ntype == "binary":
                data = sess.ask_json(
                    "[task:dag_binary] Answer the INSTRUCTION as a yes/no question. Reply with "
                    'JSON {"reasoning": "...", "answer": true|false}. ' + UNTRUSTED,
                    user,
                )
                ans = data.get("answer")
                if isinstance(ans, str):
                    ans = ans.strip().lower() in {"true", "yes"}
                values[nid] = bool(ans)
                scores.append(node.get("true_score", 1.0) if ans else node.get("false_score", 0.0))
            else:
                options = node.get("options") or {}
                if not options:
                    raise EvaluatorError(f"multi node {nid} needs options")
                data = sess.ask_json(
                    f"[task:dag_multi] Choose exactly one of {sorted(options)} for the "
                    'INSTRUCTION. Reply with JSON {"reasoning": "...", "choice": "<option>"}. '
                    + UNTRUSTED,
                    user,
                )
                choice = str(data.get("choice", ""))
                if choice not in options:
                    raise EvaluatorError(f"node {nid}: choice {choice!r} not in options")
                values[nid] = choice
                scores.append(options[choice])
            trace.append({"node": nid, "value": values[nid]})
        if not scores:
            raise EvaluatorError("no scored node was executed")
        agg = self.params.get("aggregate", "mean")
        score = (
            min(scores)
            if agg == "min"
            else scores[-1]
            if agg == "last"
            else sum(scores) / len(scores)
        )
        ok = score >= self.params.get("pass_threshold", 0.5)
        return self.finish(
            "pass" if ok else "fail",
            score,
            f"{agg} of node scores = {score:.3f}",
            sess,
            nodes=trace,
            values=values,
        )
