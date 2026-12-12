"""API-key auth (ep_live_ prefix, sha256 at rest), roles, optional OIDC JWT, per-key rate limit."""

import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app import db
from app.config import get_settings
from app.errors import ApiError

KEY_PREFIX = "ep_live_"
EXPIRY_WARNING = timedelta(days=14)
ROLES = ("admin", "operator", "annotator", "ingest")
bearer = HTTPBearer(
    auto_error=False,
    scheme_name="ApiKey",
    description="Project API key `ep_live_...` (or an OIDC JWT when configured).",
)


@dataclass
class Principal:
    project_id: str
    role: str
    actor: str
    key_id: str | None = None

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def generate_key() -> tuple[str, str, str]:
    """Returns (plaintext, prefix, hash)."""
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    return key, key[: len(KEY_PREFIX) + 4], hash_key(key)


# ---- token bucket (in process; each replica enforces its own bucket) ----


class _Bucket:
    __slots__ = ("tokens", "stamp")

    def __init__(self, tokens: float, stamp: float):
        self.tokens, self.stamp = tokens, stamp


_buckets: dict[str, _Bucket] = {}
_bucket_lock = threading.Lock()


def take_token(identity: str, per_min: int, now: float | None = None) -> float:
    """Returns 0.0 when allowed, else seconds until a token is available."""
    now = time.monotonic() if now is None else now
    rate = per_min / 60.0
    with _bucket_lock:
        b = _buckets.get(identity)
        if b is None:
            b = _buckets[identity] = _Bucket(float(per_min), now)
        b.tokens = min(float(per_min), b.tokens + (now - b.stamp) * rate)
        b.stamp = now
        if b.tokens >= 1.0:
            b.tokens -= 1.0
            return 0.0
        return (1.0 - b.tokens) / rate


def reset_rate_limits() -> None:
    with _bucket_lock:
        _buckets.clear()


def _oidc_principal(token: str) -> Principal:
    import jwt  # PyJWT

    s = get_settings()
    try:
        signing_key = jwt.PyJWKClient(s.oidc_jwks_url).get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256", "ES256"],
            audience=s.oidc_audience or None,
            issuer=s.oidc_issuer or None,
            options={"verify_aud": bool(s.oidc_audience)},
        )
    except Exception as exc:
        raise ApiError(401, "invalid_token", "Invalid or expired token") from exc
    project_id, role = claims.get(s.oidc_project_claim), claims.get(s.oidc_role_claim)
    if not project_id or role not in ROLES:
        raise ApiError(403, "forbidden", "Token lacks project or role claims")
    if not db.fetchone("SELECT 1 FROM projects WHERE id = %s", (project_id,)):
        raise ApiError(403, "forbidden", "Unknown project in token")
    return Principal(str(project_id), role, f"oidc:{claims.get('sub', 'unknown')}")


def authenticate(
    request: Request,
    response: Response,
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
) -> Principal:
    if creds is None:
        raise ApiError(
            401, "unauthorized", "Missing bearer API key", headers={"WWW-Authenticate": "Bearer"}
        )
    token = creds.credentials.strip()
    s = get_settings()
    if token.startswith(KEY_PREFIX):
        row = db.fetchone(
            "UPDATE api_keys SET last_used_at = CASE WHEN last_used_at IS NULL OR "
            "last_used_at < now() - interval '60 seconds' THEN now() ELSE last_used_at END "
            "WHERE key_hash = %s AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > now()) "
            "RETURNING id, project_id, role, name, expires_at",
            (hash_key(token),),
        )
        if not row:
            if db.fetchone(
                "SELECT 1 FROM api_keys WHERE key_hash = %s AND revoked_at IS NULL "
                "AND expires_at <= now()",
                (hash_key(token),),
            ):
                raise ApiError(
                    401,
                    "key_expired",
                    "API key has expired; rotate or create a new key",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            raise ApiError(
                401,
                "unauthorized",
                "Invalid or revoked API key",
                headers={"WWW-Authenticate": "Bearer"},
            )
        p = Principal(str(row["project_id"]), row["role"], f"key:{row['name']}", str(row["id"]))
        exp = row["expires_at"]
        if exp is not None and exp - datetime.now(UTC) <= EXPIRY_WARNING:
            response.headers["X-EvalPlane-Key-Expires"] = exp.astimezone(UTC).isoformat()
    elif s.oidc_jwks_url:
        p = _oidc_principal(token)
    else:
        raise ApiError(
            401, "unauthorized", "Invalid API key", headers={"WWW-Authenticate": "Bearer"}
        )
    wait = take_token(p.key_id or p.actor, s.rate_limit_per_min)
    if wait > 0:
        raise ApiError(
            429,
            "rate_limited",
            "Rate limit exceeded",
            {"retry_after_seconds": round(wait, 2)},
            headers={"Retry-After": str(max(1, int(wait + 0.999)))},
        )
    request.state.principal = p
    return p


def require(*roles: str):
    """Dependency factory: authenticate, then require one of `roles` (admin always allowed)."""
    allowed = set(roles) | {"admin"}

    def dep(p: Principal = Depends(authenticate)) -> Principal:
        if p.role not in allowed:
            raise ApiError(
                403,
                "forbidden",
                f"Role '{p.role}' cannot perform this action",
                {"required_any_of": sorted(allowed)},
            )
        return p

    return dep


ADMIN = require()
OPERATOR = require("operator")
READER = require("operator", "annotator")
ANNOTATOR = require("operator", "annotator")
INGEST = require("operator", "ingest")


def bootstrap_ok(presented: str | None) -> bool:
    expected = get_settings().bootstrap_token
    return bool(expected) and bool(presented) and hmac.compare_digest(presented, expected)
