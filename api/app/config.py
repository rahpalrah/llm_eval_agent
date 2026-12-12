"""Environment configuration. Read at call time so tests and workers can override env."""

import os
from dataclasses import dataclass, field


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    database_url: str
    bootstrap_token: str
    secret_key: str
    env: str
    rate_limit_per_min: int
    target_allowlist: tuple[str, ...]
    otel_endpoint: str
    pool_max: int
    auto_migrate: bool
    oidc_jwks_url: str
    oidc_issuer: str
    oidc_audience: str
    oidc_project_claim: str
    oidc_role_claim: str
    max_body_bytes: int = 16 * 1024 * 1024
    key_default_ttl_days: int | None = None  # None = keys never expire

    default_spend_cap_usd: float | None = None
    extra: dict = field(default_factory=dict)

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"


def _positive_int_or_none(name: str) -> int | None:
    try:
        value = int(os.environ.get(name, "").strip())
    except ValueError:
        return None
    return value if value > 0 else None


def _usd(name: str) -> float | None:
    """A non-negative dollar amount, or None when unset or unusable."""
    try:
        value = float(os.environ.get(name, "").strip())
    except ValueError:
        return None
    return value if value >= 0 else None


def get_settings() -> Settings:
    allow = tuple(
        h.strip().lower()
        for h in os.environ.get("EVALPLANE_TARGET_ALLOWLIST", "").split(",")
        if h.strip()
    )
    return Settings(
        database_url=os.environ.get("DATABASE_URL", ""),
        bootstrap_token=os.environ.get("EVALPLANE_BOOTSTRAP_TOKEN", ""),
        secret_key=os.environ.get("EVALPLANE_SECRET_KEY", ""),
        env=os.environ.get("EVALPLANE_ENV", "dev").lower(),
        rate_limit_per_min=_int("EVALPLANE_RATE_LIMIT_PER_MIN", 600),
        target_allowlist=allow,
        otel_endpoint=os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").rstrip("/"),
        pool_max=_int("EVALPLANE_DB_POOL_MAX", 10),
        auto_migrate=os.environ.get("EVALPLANE_AUTO_MIGRATE", "0") == "1",
        oidc_jwks_url=os.environ.get("EVALPLANE_OIDC_JWKS_URL", ""),
        oidc_issuer=os.environ.get("EVALPLANE_OIDC_ISSUER", ""),
        oidc_audience=os.environ.get("EVALPLANE_OIDC_AUDIENCE", ""),
        oidc_project_claim=os.environ.get("EVALPLANE_OIDC_PROJECT_CLAIM", "evalplane_project"),
        oidc_role_claim=os.environ.get("EVALPLANE_OIDC_ROLE_CLAIM", "evalplane_role"),
        key_default_ttl_days=_positive_int_or_none("EVALPLANE_KEY_DEFAULT_TTL_DAYS"),
        default_spend_cap_usd=_usd("EVALPLANE_DEFAULT_SPEND_CAP_USD"),
    )
