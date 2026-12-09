"""exec_python: run candidate code plus tests in an isolated subprocess with a timeout.

Isolation: fresh temp directory, ``python -I`` (no user site, no env, no cwd on sys.path),
minimal environment and a prelude that blocks outbound sockets. This is defence in depth for
trusted-ish datasets, not a security boundary: run untrusted code in a container.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from ..base import BaseEvaluator
from ..registry import register, schema
from ..types import EvalCase, EvalContext, EvalResult, Observation

_NO_NET = (
    "import socket as _s\n"
    "def _blocked(*a, **k):\n    raise OSError('network disabled by evalplane sandbox')\n"
    "_s.socket.connect = _blocked\n_s.create_connection = _blocked\n_s.getaddrinfo = _blocked\n"
    "del _s, _blocked\n"
)
_FENCE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.DOTALL)


def extract_code(text: str) -> str:
    blocks = _FENCE.findall(text)
    return "\n\n".join(blocks) if blocks else text


def run_python(source: str, timeout_s: float) -> dict:
    """Run ``source`` with ``python -I`` in a temp dir. Returns exit code, streams, timed_out."""
    with tempfile.TemporaryDirectory(prefix="evalplane_exec_") as tmp:
        script = Path(tmp) / "main.py"
        script.write_text(source, encoding="utf-8")
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "PATH") if k in os.environ}
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            proc = subprocess.run(
                [sys.executable, "-I", str(script)],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_s,
                stdin=subprocess.DEVNULL,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"returncode": None, "stdout": "", "stderr": "", "timed_out": True}
        return {
            "returncode": proc.returncode,
            "stdout": proc.stdout[-4000:],
            "stderr": proc.stderr[-4000:],
            "timed_out": False,
        }


@register(
    "l1.exec_python",
    layer="L1",
    description=(
        "Runs the output's Python code plus tests (params.tests, or case.reference when tests_from_reference) in an "
        "isolated `python -I` subprocess with a timeout; pass when exit code is 0."
    ),
    params_schema=schema(
        {
            "tests": {"type": "string"},
            "timeout_s": {"type": "number", "exclusiveMinimum": 0},
            "block_network": {"type": "boolean"},
            "extract_fenced": {"type": "boolean"},
            "expected_stdout": {"type": "string"},
            "tests_from_reference": {"type": "boolean"},
        }
    ),
)
class ExecPython(BaseEvaluator):
    def _evaluate(self, case: EvalCase, obs: Observation, ctx: EvalContext) -> EvalResult:
        p = self.params
        code = self.text_of(case, obs)
        if p.get("extract_fenced", True):
            code = extract_code(code)
        tests = p.get("tests")
        if tests is None and p.get("tests_from_reference") and isinstance(case.reference, str):
            tests = case.reference
        parts = [_NO_NET] if p.get("block_network", True) else []
        parts += [code, tests or ""]
        timeout = min(float(p.get("timeout_s", 10.0)), ctx.timeout_s)
        run = run_python("\n\n".join(parts), timeout)
        meta = {k: run[k] for k in ("returncode", "stdout", "stderr", "timed_out")}
        if run["timed_out"]:
            return self.result("fail", 0.0, f"timed out after {timeout:g}s", metadata=meta)
        ok = run["returncode"] == 0
        expected = p.get("expected_stdout")
        if ok and expected is not None and run["stdout"].strip() != expected.strip():
            ok = False
        why = "exit code 0" if ok else (run["stderr"].strip().splitlines() or ["non-zero exit"])[-1]
        return self.result("pass" if ok else "fail", 1.0 if ok else 0.0, why, metadata=meta)
