"""Outbound HTTP to customer endpoints with an SSRF guard, allowlist, timeouts and size caps."""

from __future__ import annotations

import ipaddress
import json
import socket
import time
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

import httpx

from app.config import get_settings

MAX_RESPONSE_BYTES = 5 * 1024 * 1024


class SSRFBlocked(ValueError):
    pass


class TargetError(RuntimeError):
    pass


@dataclass
class ResolvedTarget:
    url: str
    host: str
    ip: str
    scheme: str


def _blocked(ip: ipaddress._BaseAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    )


def check_url(url: str, resolver=socket.getaddrinfo) -> ResolvedTarget:
    """Validate scheme/host and resolve; raise SSRFBlocked unless the destination is public or allow-listed.

    A host in EVALPLANE_TARGET_ALLOWLIST may resolve to private addresses (e.g. an in-VNet SUT).
    """
    s = get_settings()
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https"):
        raise SSRFBlocked(f"scheme '{parts.scheme}' is not allowed")
    if parts.username or parts.password:
        raise SSRFBlocked("credentials in URL are not allowed; use headers_secret_ref")
    host = (parts.hostname or "").lower()
    if not host:
        raise SSRFBlocked("URL has no host")
    if s.is_prod and parts.scheme != "https" and host not in s.target_allowlist:
        raise SSRFBlocked("https is required in prod")
    allowed = host in s.target_allowlist
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        infos = resolver(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, ValueError) as exc:
        raise SSRFBlocked(f"cannot resolve host '{host}'") from exc
    addrs = []
    for info in infos:
        raw = info[4][0].split("%")[0]
        addrs.append(ipaddress.ip_address(raw))
    if not addrs:
        raise SSRFBlocked(f"cannot resolve host '{host}'")
    if not allowed:
        for ip in addrs:
            if _blocked(ip):
                raise SSRFBlocked(f"destination {ip} is not a public address")
    return ResolvedTarget(url=url, host=host, ip=str(addrs[0]), scheme=parts.scheme)


def _pinned(url: str, t: ResolvedTarget) -> tuple[str, dict, dict]:
    """Connect to the validated IP (defeats DNS rebinding) while keeping Host/SNI."""
    parts = urlsplit(url)
    ip = f"[{t.ip}]" if ":" in t.ip else t.ip
    netloc = ip + (f":{parts.port}" if parts.port else "")
    ext = {"sni_hostname": t.host} if t.scheme == "https" else {}
    host_header = parts.netloc.rsplit("@", 1)[-1]
    return (
        urlunsplit((parts.scheme, netloc, parts.path, parts.query, "")),
        {"Host": host_header},
        ext,
    )


def http_request(
    method: str,
    url: str,
    *,
    headers: dict | None = None,
    json_body=None,
    timeout_s: float = 30.0,
    transport: httpx.BaseTransport | None = None,
    resolver=socket.getaddrinfo,
) -> tuple[int, bytes, dict]:
    """Guarded request. Never follows redirects. Returns (status, body, response headers)."""
    t = check_url(url, resolver)
    pinned_url, host_hdr, ext = _pinned(url, t)
    hdrs = {**(headers or {}), **host_hdr}
    try:
        with httpx.Client(
            timeout=httpx.Timeout(timeout_s, connect=min(timeout_s, 10.0)),
            follow_redirects=False,
            transport=transport,
        ) as client:
            with client.stream(
                method, pinned_url, headers=hdrs, json=json_body, extensions=ext
            ) as resp:
                chunks, size = [], 0
                for chunk in resp.iter_bytes():
                    size += len(chunk)
                    if size > MAX_RESPONSE_BYTES:
                        raise TargetError("response exceeds 5 MiB limit")
                    chunks.append(chunk)
                return resp.status_code, b"".join(chunks), dict(resp.headers)
    except httpx.TimeoutException as exc:
        raise TargetError(f"target timed out after {timeout_s}s") from exc
    except httpx.HTTPError as exc:
        raise TargetError(f"target request failed: {type(exc).__name__}") from exc


def call_target(
    url: str,
    headers: dict,
    payload: dict,
    timeout_s: float = 30.0,
    transport: httpx.BaseTransport | None = None,
    resolver=socket.getaddrinfo,
) -> dict:
    """POST the case to the SUT; returns an observation dict."""
    t0 = time.perf_counter()
    status, body, _ = http_request(
        "POST",
        url,
        headers={"Content-Type": "application/json", **headers},
        json_body=payload,
        timeout_s=timeout_s,
        transport=transport,
        resolver=resolver,
    )
    latency = (time.perf_counter() - t0) * 1000
    if status >= 300:
        raise TargetError(f"target returned HTTP {status}")
    try:
        data = json.loads(body)
    except ValueError:
        data = body.decode("utf-8", "replace")
    obs = (
        data
        if isinstance(data, dict)
        and any(
            k in data for k in ("output", "trajectory", "final_state", "transcript", "retrieved")
        )
        else {"output": data}
    )
    usage = dict(obs.get("usage") or {})
    usage.setdefault("latency_ms", latency)
    obs["usage"] = usage
    return obs


def call_target_multiturn(
    url: str,
    headers: dict,
    payload: dict,
    timeout_s: float = 30.0,
    max_turns: int = 8,
    transport: httpx.BaseTransport | None = None,
    resolver=socket.getaddrinfo,
) -> dict:
    """Multi-turn callback. Request carries `transcript` and the next user message under `case.input`;
    response is {message, done?, observation?}. Follow-up user turns come from case.metadata.user_turns."""
    case = payload.get("case", {})
    user_turns = list((case.get("metadata") or {}).get("user_turns") or [])
    first = case.get("input")
    transcript: list[dict] = []
    next_user = first if isinstance(first, str) else json.dumps(first, default=str)
    t0 = time.perf_counter()
    final_obs: dict | None = None
    for _ in range(max_turns):
        body = {**payload, "transcript": list(transcript), "case": {**case, "input": next_user}}
        status, raw, _ = http_request(
            "POST",
            url,
            headers={"Content-Type": "application/json", **headers},
            json_body=body,
            timeout_s=timeout_s,
            transport=transport,
            resolver=resolver,
        )
        if status >= 300:
            raise TargetError(f"target returned HTTP {status}")
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise TargetError(
                "multiturn target must return JSON {message, done?, observation?}"
            ) from exc
        transcript.append({"role": "user", "content": next_user})
        message = data.get("message", data.get("output", ""))
        transcript.append(
            {
                "role": "assistant",
                "content": message if isinstance(message, str) else json.dumps(message),
            }
        )
        if isinstance(data.get("observation"), dict):
            final_obs = data["observation"]
        if data.get("done") or not user_turns:
            break
        next_user = user_turns.pop(0)
    obs = dict(final_obs or {})
    obs.setdefault("output", transcript[-1]["content"] if transcript else None)
    obs["transcript"] = obs.get("transcript") or transcript
    usage = dict(obs.get("usage") or {})
    usage.setdefault("latency_ms", (time.perf_counter() - t0) * 1000)
    obs["usage"] = usage
    return obs
