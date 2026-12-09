"""Sync and async EvalPlane clients. Both share one method table (`_Api`); the transport decides
whether a call returns a value (EvalPlane) or an awaitable (AsyncEvalPlane)."""

from __future__ import annotations

import asyncio
import email.utils
import os
import random
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any
from urllib.parse import quote

import httpx

from .errors import EvalPlaneError

RETRY_STATUS = {429, 500, 502, 503, 504}
TERMINAL = {"succeeded", "failed", "cancelled"}


def parse_retry_after(value: str | None, now: float | None = None) -> float | None:
    """Retry-After (seconds or HTTP date) -> seconds, else None."""
    if value is None or value == "":
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        dt = email.utils.parsedate_to_datetime(value)
        return max(0.0, dt.timestamp() - (now if now is not None else time.time()))
    except (TypeError, ValueError):
        return None


def _q(v: Any) -> str:
    return quote(str(v), safe="")


def _clean(params: dict[str, Any] | None) -> dict[str, Any]:
    return {k: v for k, v in (params or {}).items() if v is not None}


def _error(resp: httpx.Response) -> EvalPlaneError:
    code, message, details = "unknown", resp.reason_phrase or f"HTTP {resp.status_code}", None
    try:
        env = resp.json().get("error") or {}
        code = env.get("code", code)
        message = env.get("message", message)
        details = env.get("details")
    except (ValueError, AttributeError):  # non-JSON body, or JSON that is not an object
        pass
    return EvalPlaneError(
        resp.status_code, code, message, details, resp.headers.get("X-Request-ID")
    )


def _decode(resp: httpx.Response) -> Any:
    if resp.status_code == 204 or not resp.content:
        return None
    return resp.json()


class _Api:
    """All endpoint methods. Subclasses implement _call(method, path, ...) and _iter(path, query)."""

    # -- to be provided by transports
    def _call(
        self,
        method: str,
        path: str,
        *,
        query=None,
        body=None,
        headers=None,
        idempotency_key=None,
        auth=True,
        raw=False,
    ):  # pragma: no cover
        raise NotImplementedError

    def _iter(self, path: str, query=None):  # pragma: no cover
        raise NotImplementedError

    def _get(self, path, query=None):
        return self._call("GET", path, query=query)

    def _post(self, path, body=None, idempotency_key=None):
        return self._call(
            "POST", path, body=body if body is not None else {}, idempotency_key=idempotency_key
        )

    # Health / projects / keys
    def health(self):
        return self._call("GET", "/health/ready", auth=False)

    def create_project(self, name, bootstrap_token, settings=None):
        return self._call(
            "POST",
            "/v1/projects",
            body={"name": name, "settings": settings or {}},
            headers={"Authorization": f"Bearer {bootstrap_token}"},
            auth=False,
        )

    def me(self):
        return self._get("/v1/projects/me")

    def create_api_key(self, name, role):
        return self._post("/v1/api-keys", {"name": name, "role": role})

    def list_api_keys(self, **q):
        return self._iter("/v1/api-keys", q)

    def revoke_api_key(self, key_id):
        return self._call("DELETE", f"/v1/api-keys/{_q(key_id)}")

    # Traces
    def ingest_traces(self, traces: list[dict]):
        """POST /v1/traces. Callers with >500 traces should use ingest_traces_batched (sync client)."""
        return self._post("/v1/traces", {"traces": traces})

    def list_traces(self, **q):
        return self._iter("/v1/traces", q)

    def get_trace(self, trace_id):
        return self._get(f"/v1/traces/{_q(trace_id)}")

    def trace_feedback(self, trace_id, feedback: dict):
        return self._post(f"/v1/traces/{_q(trace_id)}/feedback", feedback)

    # Datasets
    def create_dataset(self, name, kind="golden", **extra):
        return self._post("/v1/datasets", {"name": name, "kind": kind, **extra})

    def list_datasets(self, **q):
        return self._iter("/v1/datasets", q)

    def add_dataset_items(self, dataset_id, items):
        return self._post(f"/v1/datasets/{_q(dataset_id)}/items", {"items": items})

    def freeze_dataset_version(self, dataset_id, version):
        return self._post(f"/v1/datasets/{_q(dataset_id)}/versions/{_q(version)}/freeze")

    def list_dataset_items(self, dataset_id, **q):
        return self._iter(f"/v1/datasets/{_q(dataset_id)}/items", q)

    def dataset_items_from_traces(self, dataset_id, **body):
        return self._post(f"/v1/datasets/{_q(dataset_id)}/items/from-traces", body)

    # Evaluators
    def evaluator_types(self):
        return self._get("/v1/evaluator-types")

    def create_evaluator(self, **body):
        return self._post("/v1/evaluators", body)

    def list_evaluators(self, **q):
        return self._iter("/v1/evaluators", q)

    def update_evaluator(self, evaluator_id, **patch):
        return self._call("PATCH", f"/v1/evaluators/{_q(evaluator_id)}", body=patch)

    def set_evaluator_status(self, evaluator_id, status, **extra):
        return self._post(f"/v1/evaluators/{_q(evaluator_id)}/status", {"status": status, **extra})

    def calibrate_evaluator(self, evaluator_id, split="dev", targets=None):
        return self._post(
            f"/v1/evaluators/{_q(evaluator_id)}/calibrate", {"split": split, "targets": targets}
        )

    def list_calibrations(self, evaluator_id, **q):
        return self._iter(f"/v1/evaluators/{_q(evaluator_id)}/calibrations", q)

    # Evaluate (sync)
    def evaluate(self, case: dict, observation: dict, evaluators: list, mode: str | None = None):
        return self._call(
            "POST",
            "/v1/evaluate",
            body={"case": case, "observation": observation, "evaluators": evaluators},
            query={"mode": mode},
        )

    def guardrail(self, case: dict, observation: dict, evaluators: list):
        return self.evaluate(case, observation, evaluators, mode="guardrail")

    # Runs
    def create_run(self, **body):
        return self._post("/v1/runs", body)

    def list_runs(self, **q):
        """Assumed endpoint (not in the contract table): GET /v1/runs?label=&status=&limit=."""
        return self._iter("/v1/runs", q)

    def get_run(self, run_id):
        return self._get(f"/v1/runs/{_q(run_id)}")

    def list_run_results(self, run_id, **q):
        return self._iter(f"/v1/runs/{_q(run_id)}/results", q)

    def cancel_run(self, run_id):
        return self._post(f"/v1/runs/{_q(run_id)}/cancel")

    def push_observations(self, run_id, observations: list[dict]):
        return self._post(f"/v1/runs/{_q(run_id)}/observations", {"observations": observations})

    def complete_run(self, run_id):
        return self._post(f"/v1/runs/{_q(run_id)}/complete")

    def corrected_rates(self, run_id):
        return self._get(f"/v1/runs/{_q(run_id)}/corrected-rates")

    # Gates
    def evaluate_gate(self, candidate_run_id, policy, baseline_run_id=None):
        return self._post(
            "/v1/gates/evaluate",
            {
                "candidate_run_id": candidate_run_id,
                "baseline_run_id": baseline_run_id,
                "policy": policy,
            },
        )

    def get_gate(self, gate_id):
        return self._get(f"/v1/gates/{_q(gate_id)}")

    # Calibration labels / annotations / online
    def add_calibration_labels(self, labels):
        return self._post("/v1/calibration/labels", {"labels": labels})

    def list_calibration_labels(self, **q):
        return self._iter("/v1/calibration/labels", q)

    def annotation_queue(self, **q):
        return self._iter("/v1/annotations/queue", q)

    def annotate(self, item_id, label, critique=None, failure_mode_key=None):
        return self._post(
            f"/v1/annotations/{_q(item_id)}",
            {"label": label, "critique": critique, "failure_mode_key": failure_mode_key},
        )

    def create_online_rule(self, **body):
        return self._post("/v1/online-rules", body)

    def list_online_rules(self, **q):
        return self._iter("/v1/online-rules", q)

    def update_online_rule(self, rule_id, **patch):
        return self._call("PATCH", f"/v1/online-rules/{_q(rule_id)}", body=patch)

    # L6
    def run_l6(self):
        return self._post("/v1/l6/run")

    def list_recommendations(self, **q):
        return self._iter("/v1/recommendations", q)

    def approve_recommendation(self, rec_id, reason=None):
        return self._post(f"/v1/recommendations/{_q(rec_id)}/approve", {"reason": reason})

    def reject_recommendation(self, rec_id, reason):
        if not reason:
            raise ValueError("A reason is required to reject a recommendation")
        return self._post(f"/v1/recommendations/{_q(rec_id)}/reject", {"reason": reason})

    def apply_recommendation(self, rec_id):
        return self._post(f"/v1/recommendations/{_q(rec_id)}/apply")

    def list_failure_modes(self, **q):
        return self._iter("/v1/failure-modes", q)

    def create_failure_mode(self, **body):
        return self._post("/v1/failure-modes", body)

    def failure_mode_action(self, fm_id, action, **body):
        if action not in ("accept", "merge", "reject"):
            raise ValueError(f"unknown action {action}")
        return self._post(f"/v1/failure-modes/{_q(fm_id)}/{action}", body)

    def list_watch_items(self, **q):
        return self._iter("/v1/watch-items", q)

    def create_watch_item(self, **body):
        return self._post("/v1/watch-items", body)

    def l6_audit(self):
        return self._get("/v1/l6/audit")


class _Config:
    def __init__(self, api_key, base_url, max_retries, timeout, backoff_base):
        self.api_key = api_key or os.environ.get("EVALPLANE_API_KEY")
        self.base_url = (
            base_url or os.environ.get("EVALPLANE_API_URL") or "http://localhost:8000"
        ).rstrip("/")
        self.max_retries = max_retries
        self.timeout = timeout
        self.backoff_base = backoff_base

    def prepare(self, method, path, query, body, headers, idempotency_key, auth):
        h = {"Accept": "application/json", **(headers or {})}
        if auth and self.api_key:
            h["Authorization"] = f"Bearer {self.api_key}"
        if method not in ("GET", "HEAD"):
            h["Idempotency-Key"] = idempotency_key or str(uuid.uuid4())  # reused across retries
        kwargs: dict[str, Any] = {"headers": h, "params": _clean(query) or None}
        if body is not None:
            kwargs["json"] = body
        return self.base_url + path, kwargs

    def delay(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return retry_after
        exp = self.backoff_base * (2**attempt)
        return exp / 2 + random.random() * exp / 2


class EvalPlane(_Api):
    """Synchronous client. Use as a context manager or call .close()."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        *,
        max_retries: int = 3,
        timeout: float = 30.0,
        backoff_base: float = 0.25,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._cfg = _Config(api_key, base_url, max_retries, timeout, backoff_base)
        self._http = httpx.Client(timeout=timeout, transport=transport)
        self._sleep = sleep

    api_key = property(lambda self: self._cfg.api_key)
    base_url = property(lambda self: self._cfg.base_url)

    def close(self):
        self._http.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def _call(
        self,
        method,
        path,
        *,
        query=None,
        body=None,
        headers=None,
        idempotency_key=None,
        auth=True,
        raw=False,
    ):
        url, kwargs = self._cfg.prepare(method, path, query, body, headers, idempotency_key, auth)
        attempt = 0
        while True:
            try:
                resp = self._http.request(method, url, **kwargs)
            except httpx.TransportError:
                if attempt >= self._cfg.max_retries:
                    raise
                self._sleep(self._cfg.delay(attempt, None))
                attempt += 1
                continue
            if resp.is_success:
                return resp if raw else _decode(resp)
            if resp.status_code in RETRY_STATUS and attempt < self._cfg.max_retries:
                self._sleep(
                    self._cfg.delay(attempt, parse_retry_after(resp.headers.get("Retry-After")))
                )
                attempt += 1
                continue
            raise _error(resp)

    def _iter(self, path, query=None) -> Iterator[dict]:
        cursor = (query or {}).get("cursor")
        while True:
            page = self._call("GET", path, query={"limit": 100, **(query or {}), "cursor": cursor})
            yield from page.get("data", [])
            cursor = page.get("next_cursor")
            if not cursor:
                return

    def ingest_traces_batched(self, traces: list[dict], batch_size: int = 500) -> list[dict]:
        return [
            self.ingest_traces(traces[i : i + batch_size])
            for i in range(0, len(traces), batch_size)
        ]

    def export_run(self, run_id, format="jsonl") -> str:
        return self._call(
            "GET", f"/v1/runs/{_q(run_id)}/export", query={"format": format}, raw=True
        ).text

    def wait_for_run(self, run_id, interval: float = 2.0, timeout: float = 1800.0) -> dict:
        start = time.monotonic()
        while True:
            run = self.get_run(run_id)
            if run.get("status") in TERMINAL:
                return run
            if time.monotonic() - start > timeout:
                raise TimeoutError(f"run {run_id} did not finish within {timeout}s")
            self._sleep(interval)


class AsyncEvalPlane(_Api):
    """Asynchronous client; every endpoint method returns an awaitable, list_* return async iterators."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        *,
        max_retries: int = 3,
        timeout: float = 30.0,
        backoff_base: float = 0.25,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Any] | None = None,
    ) -> None:
        self._cfg = _Config(api_key, base_url, max_retries, timeout, backoff_base)
        self._http = httpx.AsyncClient(timeout=timeout, transport=transport)
        self._sleep = sleep or asyncio.sleep

    api_key = property(lambda self: self._cfg.api_key)
    base_url = property(lambda self: self._cfg.base_url)

    async def aclose(self):
        await self._http.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        await self.aclose()

    async def _call(
        self,
        method,
        path,
        *,
        query=None,
        body=None,
        headers=None,
        idempotency_key=None,
        auth=True,
        raw=False,
    ):
        url, kwargs = self._cfg.prepare(method, path, query, body, headers, idempotency_key, auth)
        attempt = 0
        while True:
            try:
                resp = await self._http.request(method, url, **kwargs)
            except httpx.TransportError:
                if attempt >= self._cfg.max_retries:
                    raise
                await self._sleep(self._cfg.delay(attempt, None))
                attempt += 1
                continue
            if resp.is_success:
                return resp if raw else _decode(resp)
            if resp.status_code in RETRY_STATUS and attempt < self._cfg.max_retries:
                await self._sleep(
                    self._cfg.delay(attempt, parse_retry_after(resp.headers.get("Retry-After")))
                )
                attempt += 1
                continue
            raise _error(resp)

    async def _iter(self, path, query=None) -> AsyncIterator[dict]:
        cursor = (query or {}).get("cursor")
        while True:
            page = await self._call(
                "GET", path, query={"limit": 100, **(query or {}), "cursor": cursor}
            )
            for item in page.get("data", []):
                yield item
            cursor = page.get("next_cursor")
            if not cursor:
                return

    async def ingest_traces_batched(self, traces: list[dict], batch_size: int = 500) -> list[dict]:
        return [
            await self.ingest_traces(traces[i : i + batch_size])
            for i in range(0, len(traces), batch_size)
        ]

    async def export_run(self, run_id, format="jsonl") -> str:
        return (
            await self._call(
                "GET", f"/v1/runs/{_q(run_id)}/export", query={"format": format}, raw=True
            )
        ).text

    async def wait_for_run(self, run_id, interval: float = 2.0, timeout: float = 1800.0) -> dict:
        start = time.monotonic()
        while True:
            run = await self.get_run(run_id)
            if run.get("status") in TERMINAL:
                return run
            if time.monotonic() - start > timeout:
                raise TimeoutError(f"run {run_id} did not finish within {timeout}s")
            await self._sleep(interval)
