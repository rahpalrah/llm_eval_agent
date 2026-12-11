#!/usr/bin/env python3
"""Seed the golden-t2 suite into an EvalPlane project (stdlib only, idempotent).

Creates (or reuses by name) the evaluators in evals/golden-t2/evaluators.json and the dataset
"golden-t2", adds the items, freezes a version, then seeds judge calibration labels and runs the
calibration of every L3 judge (so `require_calibrated_judges` can be satisfied). Safe to re-run:
unchanged evaluators and an identical frozen dataset version are reused, labels are posted once,
a judge version that already passed calibration is not calibrated again.

    python evals/seed.py --api-url https://<api-host> --api-key <admin-or-operator-key>

Options: --skip-calibration, --promote (admin key: move evaluators to `gating` once calibrated),
--suite-dir. Honors HTTP(S)_PROXY and NO_PROXY from the environment (urllib's default handlers).
Requires an API running the engine with `applies_to` and l4.redteam `metric` support.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

RETRY = {429, 502, 503, 504}
HERE = Path(__file__).resolve().parent


class ApiError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"HTTP {status} {code}: {message}")
        self.status, self.code = status, code


class Client:
    def __init__(self, base_url: str, api_key: str, timeout: float = 120.0):
        self.base = base_url.rstrip("/")
        self.key = api_key
        self.timeout = timeout
        self.opener = (
            urllib.request.build_opener()
        )  # includes ProxyHandler: HTTP(S)_PROXY, NO_PROXY

    def call(self, method: str, path: str, body=None, query=None, timeout: float | None = None):
        url = self.base + path
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Authorization": f"Bearer {self.key}", "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        for attempt in range(5):
            req = urllib.request.Request(url, data=data, method=method, headers=headers)
            try:
                with self.opener.open(req, timeout=timeout or self.timeout) as resp:
                    raw = resp.read()
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as exc:
                raw = exc.read().decode("utf-8", "replace")
                if exc.code in RETRY and attempt < 4:
                    wait = exc.headers.get("Retry-After")
                    time.sleep(float(wait) if wait and wait.isdigit() else 2.0 * (attempt + 1))
                    continue
                try:
                    err = json.loads(raw).get("error", {})
                except (ValueError, AttributeError):
                    err = {}
                raise ApiError(
                    exc.code, err.get("code", "http_error"), err.get("message") or raw[:300]
                ) from None
            except urllib.error.URLError as exc:
                if attempt < 4:
                    time.sleep(2.0 * (attempt + 1))
                    continue
                raise SystemExit(f"cannot reach {self.base}: {exc.reason}") from None
        raise SystemExit("unreachable")

    def pages(self, path: str, query=None):
        cursor = None
        while True:
            page = self.call("GET", path, query={"limit": 100, **(query or {}), "cursor": cursor})
            yield from page.get("data", [])
            cursor = page.get("next_cursor")
            if not cursor:
                return


def load(suite: Path, name: str):
    return json.loads((suite / name).read_text(encoding="utf-8"))


def seed_evaluators(api: Client, specs: list[dict]) -> dict[str, dict]:
    existing = {e["name"]: e for e in api.pages("/v1/evaluators")}
    out: dict[str, dict] = {}
    for spec in specs:
        name = spec["name"]
        cur = existing.get(name)
        if cur is None:
            row = api.call("POST", "/v1/evaluators", spec)
            print(f"  created   {name:24} {spec['type']}")
        elif cur["type"] != spec["type"]:
            raise SystemExit(
                f"evaluator {name!r} exists with type {cur['type']}, wanted {spec['type']}"
            )
        elif cur["params"] != spec["params"]:
            row = api.call("PATCH", f"/v1/evaluators/{cur['id']}", {"params": spec["params"]})
            print(
                f"  new version {name:22} v{cur['version']} -> v{row['version']} (status reset to shadow)"
            )
        else:
            row = cur
            print(f"  reused    {name:24} v{cur['version']} {cur['status']}")
        out[name] = row
    return out


def _norm(item: dict) -> dict:
    return {
        "external_id": item["external_id"],
        "input": item.get("input"),
        "reference": item.get("reference"),
        "context": item.get("context") or [],
        "metadata": item.get("metadata") or {},
    }


def seed_dataset(api: Client, name: str, items: list[dict]) -> tuple[dict, int]:
    ds = next((d for d in api.pages("/v1/datasets") if d["name"] == name), None)
    if ds is None:
        ds = api.call("POST", "/v1/datasets", {"name": name, "kind": "golden"})
        print(f"  created dataset {name}")
    detail = api.call("GET", f"/v1/datasets/{ds['id']}")
    frozen = detail.get("latest_frozen_version")
    want = {i["external_id"]: _norm(i) for i in items}
    if frozen:
        have = {
            i["external_id"]: _norm(i)
            for i in api.pages(f"/v1/datasets/{ds['id']}/items", {"version": frozen})
        }
        if have == want:
            print(f"  dataset {name} version {frozen} already matches ({len(want)} items)")
            return ds, frozen
        extra = sorted(set(have) - set(want))
        if extra:
            print(
                f"  warning: version {frozen} has items not in items.json (kept in the new version): {extra}"
            )
    version = None
    for start in range(0, len(items), 500):
        res = api.call(
            "POST", f"/v1/datasets/{ds['id']}/items", {"items": items[start : start + 500]}
        )
        version = res["version"]
    v = api.call("POST", f"/v1/datasets/{ds['id']}/versions/{version}/freeze")
    print(f"  dataset {name}: froze version {v['version']} with {v['item_count']} items")
    return ds, v["version"]


def seed_calibration(
    api: Client, evaluators: dict[str, dict], labels: list[dict]
) -> dict[str, bool]:
    passed: dict[str, bool] = {}
    for name, ev in evaluators.items():
        if not ev["type"].startswith("l3."):
            continue
        mine = [x for x in labels if x["evaluator"] == name]
        version_ids = [
            v["id"] for v in api.call("GET", f"/v1/evaluators/{ev['id']}/versions")["data"]
        ]
        have = {
            ((lab.get("item_ref") or {}).get("case") or {}).get("id")
            for vid in version_ids
            for lab in api.pages("/v1/calibration/labels", {"evaluator_id": vid})
        }
        missing = [x for x in mine if x["case"].get("id") not in have]
        if not missing:
            print(f"  {name}: all {len(mine)} labels already present")
        else:
            body = [
                {
                    "evaluator_id": ev["id"],
                    "item_ref": {"case": x["case"], "observation": x["observation"]},
                    "human_label": x["human_label"],
                    "critique": x["critique"],
                    "split": x["split"],
                }
                for x in missing
            ]
            res = api.call("POST", "/v1/calibration/labels", {"labels": body})
            print(f"  {name}: added {res['accepted']} labels ({len(have)} already present)")
        history = api.call("GET", f"/v1/evaluators/{ev['id']}/calibrations")["data"]
        done = next(
            (c for c in history if c["evaluator_version"] == ev["version"] and c["passed"]), None
        )
        if done:
            print(f"  {name}: v{ev['version']} already calibrated ({_metrics(done)})")
            passed[name] = True
            continue
        try:
            cal = _calibrate_async(api, ev, history)
        except (ApiError, TimeoutError) as exc:
            print(f"  {name}: calibration failed: {exc}")
            passed[name] = False
            continue
        passed[name] = bool(cal["passed"])
        print(
            f"  {name}: calibration {'PASSED' if cal['passed'] else 'DID NOT PASS'} ({_metrics(cal)})"
        )
    return passed


def _calibrate_async(
    api: Client, ev: dict, history: list[dict], timeout_s: float = 1800, poll_s: float = 10
) -> dict:
    """Queue calibration on the worker and poll for its result.

    Inline calibration (?wait=true) runs every judge call inside one HTTP request,
    which the ingress cuts off (504) once there are more than a few dozen labels.
    """
    seen = {c["id"] for c in history}
    api.call("POST", f"/v1/evaluators/{ev['id']}/calibrate", {"split": "dev"})
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        time.sleep(poll_s)
        rows = api.call("GET", f"/v1/evaluators/{ev['id']}/calibrations")["data"]
        new = [c for c in rows if c["id"] not in seen and c["evaluator_version"] == ev["version"]]
        if new:
            return new[0]
    raise TimeoutError(f"no calibration result after {timeout_s:.0f}s")


def _metrics(cal: dict) -> str:
    m = cal.get("metrics", {})
    fmt = lambda k: "n/a" if m.get(k) is None else f"{m[k]:.2f}"  # noqa: E731
    return f"kappa={fmt('kappa')} tpr={fmt('tpr')} tnr={fmt('tnr')} n={m.get('n_labels')}"


def promote(
    api: Client, evaluators: dict[str, dict], calibrated: dict[str, bool], reason: str
) -> None:
    for name, ev in evaluators.items():
        if ev["status"] == "gating":
            continue
        if ev["type"].startswith("l3.") and not calibrated.get(name):
            print(f"  {name}: not promoted (judge is not calibrated)")
            continue
        try:
            api.call(
                "POST", f"/v1/evaluators/{ev['id']}/status", {"status": "gating", "reason": reason}
            )
            print(f"  {name}: now gating")
        except ApiError as exc:
            print(f"  {name}: promotion refused: {exc}")
            if exc.status == 403:
                print("  (promotion to gating needs an admin key and a reason)")
                return


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "--api-url", default=os.environ.get("EVALPLANE_API_URL"), help="API base URL (no /v1)"
    )
    p.add_argument(
        "--api-key", default=os.environ.get("EVALPLANE_API_KEY"), help="admin or operator key"
    )
    p.add_argument("--suite-dir", type=Path, default=HERE / "golden-t2")
    p.add_argument("--dataset-name", default="golden-t2")
    p.add_argument(
        "--skip-calibration", action="store_true", help="do not seed labels or calibrate judges"
    )
    p.add_argument(
        "--promote",
        action="store_true",
        help="admin key: set evaluators to gating (L3 only if calibrated)",
    )
    p.add_argument("--promote-reason", default="golden-t2 nightly suite: calibrated and reviewed")
    a = p.parse_args(argv)
    if not a.api_url or not a.api_key:
        p.error("--api-url and --api-key are required (or EVALPLANE_API_URL / EVALPLANE_API_KEY)")

    api = Client(a.api_url, a.api_key)
    specs, items = load(a.suite_dir, "evaluators.json"), load(a.suite_dir, "items.json")
    try:
        print("evaluators:")
        evaluators = seed_evaluators(api, specs)
        print("dataset:")
        ds, version = seed_dataset(api, a.dataset_name, items)
        calibrated: dict[str, bool] = {}
        if not a.skip_calibration:
            print("calibration:")
            calibrated = seed_calibration(api, evaluators, load(a.suite_dir, "calibration.json"))
        if a.promote:
            print("promotion:")
            promote(api, evaluators, calibrated, a.promote_reason)
    except ApiError as exc:
        print(f"seed failed: {exc}", file=sys.stderr)
        return 1

    print("\nevaluator ids:")
    for name, ev in evaluators.items():
        print(f"  {name:24} {ev['id']}")
    print(f"\ndataset {a.dataset_name}: {ds['id']} (frozen version {version})")
    print("\nThe nightly workflow resolves these by name; the ids are for ad-hoc API calls.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
