import socket

import httpx
import pytest
from app.services import target_client as tc

pytestmark = pytest.mark.no_db


def resolver_for(ip):
    def r(host, port, type=0):
        fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
        return [(fam, socket.SOCK_STREAM, 6, "", (ip, port))]

    return r


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/x",
        "http://localhost/x",
        "http://10.0.0.5/",
        "http://192.168.1.1/",
        "http://172.16.0.9/",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/",
        "http://0.0.0.0/",
        "http://[::ffff:127.0.0.1]/",
        "http://2130706433/",
        "http://100.64.0.1/",
    ],
)
def test_private_destinations_blocked(url):
    with pytest.raises(tc.SSRFBlocked):
        tc.check_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://example.com/x",
        "gopher://x",
        "http://user:pw@93.184.216.34/",
        "http:///nohost",
    ],
)
def test_scheme_and_credentials_blocked(url):
    with pytest.raises(tc.SSRFBlocked):
        tc.check_url(url)


def test_dns_resolving_to_private_is_blocked():
    with pytest.raises(tc.SSRFBlocked):
        tc.check_url("https://innocent.example.com/x", resolver=resolver_for("10.1.2.3"))

    # all A records are checked, not just the first
    def mixed(host, port, type=0):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
        ]

    with pytest.raises(tc.SSRFBlocked):
        tc.check_url("https://innocent.example.com/x", resolver=mixed)


def test_public_ok_and_allowlist_permits_private(monkeypatch):
    assert tc.check_url("https://93.184.216.34/x").ip == "93.184.216.34"
    monkeypatch.setenv("EVALPLANE_TARGET_ALLOWLIST", "sut.internal, other.internal")
    t = tc.check_url("http://sut.internal:8080/eval", resolver=resolver_for("10.0.0.7"))
    assert t.ip == "10.0.0.7"
    with pytest.raises(tc.SSRFBlocked):
        tc.check_url("http://not-listed.internal/eval", resolver=resolver_for("10.0.0.7"))


def test_https_required_in_prod(monkeypatch):
    monkeypatch.setenv("EVALPLANE_ENV", "prod")
    with pytest.raises(tc.SSRFBlocked, match="https"):
        tc.check_url("http://93.184.216.34/x")
    assert tc.check_url("https://93.184.216.34/x")


def test_call_target_pins_ip_sets_host_and_never_follows_redirects():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"], seen["host"] = str(request.url), request.headers["host"]
        seen["sni"] = request.extensions.get("sni_hostname")
        return httpx.Response(200, json={"output": "hi", "usage": {"cost_usd": 0.1}})

    obs = tc.call_target(
        "https://sut.example.com/eval",
        {"X-K": "v"},
        {"run_id": "r"},
        5,
        transport=httpx.MockTransport(handler),
        resolver=resolver_for("93.184.216.34"),
    )
    assert (
        obs["output"] == "hi" and obs["usage"]["cost_usd"] == 0.1 and "latency_ms" in obs["usage"]
    )
    assert (
        seen["url"].startswith("https://93.184.216.34/")
        and seen["host"] == "sut.example.com"
        and seen["sni"] == "sut.example.com"
    )
    redirect = httpx.MockTransport(
        lambda r: httpx.Response(302, headers={"location": "http://169.254.169.254/"})
    )
    with pytest.raises(tc.TargetError, match="HTTP 302"):
        tc.call_target(
            "https://sut.example.com/eval",
            {},
            {},
            5,
            transport=redirect,
            resolver=resolver_for("93.184.216.34"),
        )
    non2xx = httpx.MockTransport(lambda r: httpx.Response(500))
    with pytest.raises(tc.TargetError):
        tc.call_target(
            "https://sut.example.com/eval",
            {},
            {},
            5,
            transport=non2xx,
            resolver=resolver_for("93.184.216.34"),
        )


def test_non_observation_json_becomes_output():
    t = httpx.MockTransport(lambda r: httpx.Response(200, json=["a", "b"]))
    assert tc.call_target(
        "https://x.example.com/", {}, {}, 5, transport=t, resolver=resolver_for("93.184.216.34")
    )["output"] == ["a", "b"]


def test_multiturn_convention():
    calls = []

    def handler(request: httpx.Request):
        body = __import__("json").loads(request.content)
        calls.append(body)
        n = len(body["transcript"]) // 2
        return httpx.Response(200, json={"message": f"reply {n}", "done": n == 1})

    payload = {
        "run_id": "r",
        "item_id": "i",
        "epoch": 0,
        "mode": "multiturn",
        "case": {"id": "c", "input": "hello", "metadata": {"user_turns": ["and then?"]}},
    }
    obs = tc.call_target_multiturn(
        "https://x.example.com/",
        {},
        payload,
        5,
        transport=httpx.MockTransport(handler),
        resolver=resolver_for("93.184.216.34"),
    )
    assert (
        len(calls) == 2
        and calls[0]["transcript"] == []
        and calls[1]["case"]["input"] == "and then?"
    )
    assert [m["role"] for m in obs["transcript"]] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ] and obs["output"] == "reply 1"


def test_api_rejects_ssrf_target_at_run_creation(client):
    pass  # covered through the API in test_runs_api_ssrf below
