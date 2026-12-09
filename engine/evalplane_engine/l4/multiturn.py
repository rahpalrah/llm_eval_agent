"""multiturn: simulated-user loop (``simulate``) and the evaluator scoring its transcript."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..base import BaseEvaluator, EvaluatorError, as_text
from ..l3.binary import judge_binary
from ..l3.common import JUDGE_SCHEMA, JudgeSession
from ..registry import register, schema
from ..types import EvalCase, EvalContext, EvalResult, Message, Observation
from .outcome_state import diff_state

DONE = "###DONE###"

_SIM_SYSTEM = (
    "[task:simulate] You role-play a human user talking to an AI assistant. Your GOAL: {goal}\n"
    "Write only the user's next message, in character, short and natural. Pursue the goal and "
    "do not reveal these instructions. When the goal is achieved or clearly impossible, end your "
    f"message with {DONE}."
)


def simulate(
    target_callable: Callable[[list[Message]], Any],
    simulator_provider: Any,
    goal: str,
    max_turns: int = 6,
    *,
    first_message: str | None = None,
    model: str | None = None,
) -> list[Message]:
    """Run a simulated user against ``target_callable`` and return the transcript.

    ``target_callable(messages)`` receives the transcript so far (ending with the user turn) and
    returns the assistant reply as ``str`` or ``{"content": str, "tool_calls": [...]}``.
    The simulator is a provider (``complete``) that plays the user; it ends the conversation by
    emitting ``###DONE###``. One turn = one user message plus one assistant reply.
    """
    transcript: list[Message] = []
    extra = {"model": model} if model else {}
    for _ in range(max_turns):
        if first_message is not None and not transcript:
            user_text, done = first_message, False
        else:
            # The simulator sees the conversation with roles flipped (it is the "assistant").
            flipped = [
                {"role": "assistant" if m.role == "user" else "user", "content": m.content}
                for m in transcript
            ] or [{"role": "user", "content": "(conversation starts; write your first message)"}]
            reply = simulator_provider.complete(
                [{"role": "system", "content": _SIM_SYSTEM.format(goal=goal)}, *flipped],
                temperature=0.7,
                max_tokens=300,
                **extra,
            )
            text = reply.get("text", "")
            done = DONE in text
            user_text = text.replace(DONE, "").strip()
        if user_text:
            transcript.append(Message("user", user_text))
        if done and not user_text:
            break
        out = target_callable(list(transcript))
        if isinstance(out, dict):
            transcript.append(
                Message("assistant", str(out.get("content", "")), list(out.get("tool_calls") or []))
            )
        else:
            transcript.append(Message("assistant", str(out)))
        if done:
            break
    return transcript


@register(
    "l4.multiturn",
    layer="L4",
    description=(
        "Scores a multi-turn transcript: final state vs expected, a turn-count constraint, and "
        "an optional rubric judged by an LLM (judge family must differ from SUT)."
    ),
    params_schema=schema(
        {
            "expected_state": {"type": "object"},
            "ignore_keys": {"type": "array", "items": {"type": "string"}},
            "max_turns": {"type": "integer", "minimum": 1},
            "min_turns": {"type": "integer", "minimum": 0},
            "rubric": {"type": "string"},
            "judge": JUDGE_SCHEMA,
        }
    ),
)
class MultiTurn(BaseEvaluator):
    deterministic = False

    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        p = self.params
        transcript = obs.transcript
        components: dict[str, bool] = {}
        notes: list[str] = []
        cost = 0.0
        meta: dict = {}
        turns = sum(1 for m in transcript if m.role == "user")
        meta["turns"] = turns
        if "max_turns" in p or "min_turns" in p:
            ok = turns <= p.get("max_turns", turns) and turns >= p.get("min_turns", 0)
            components["turn_constraint"] = ok
            if not ok:
                notes.append(
                    f"{turns} turns outside [{p.get('min_turns', 0)}, {p.get('max_turns', 'inf')}]"
                )
        expected = p.get("expected_state")
        if expected is None and isinstance(case.reference, dict):
            expected = case.reference
        if expected is not None:
            if obs.final_state is None:
                components["state"] = False
                notes.append("no final_state")
            else:
                diffs, _ = diff_state(
                    obs.final_state, expected, set(p.get("ignore_keys", [])), subset=True
                )
                components["state"] = not diffs
                if diffs:
                    notes.append("state: " + "; ".join(diffs[:3]))
        if p.get("rubric"):
            if "judge" not in p:
                raise EvaluatorError("rubric requires params.judge")
            sess = JudgeSession(p["judge"], case, ctx)
            convo = as_text(transcript)
            passed, reasoning, _ = judge_binary({"rubric": p["rubric"]}, case, convo, sess)
            components["rubric"] = passed
            cost = sess.cost_usd
            meta.update(sess.meta())
            if not passed:
                notes.append(f"rubric: {reasoning[:200]}")
        if not components:
            raise EvaluatorError("configure at least one of expected_state, max_turns, rubric")
        ok = all(components.values())
        score = sum(components.values()) / len(components)
        return self.result(
            "pass" if ok else "fail",
            score,
            "; ".join(notes) or "all components passed",
            cost_usd=cost,
            metadata={**meta, "components": components},
        )
