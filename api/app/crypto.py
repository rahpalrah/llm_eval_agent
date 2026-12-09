"""Fernet encryption for target/webhook secrets."""

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings

_DEV_KEY = "evalplane-dev-only-secret-key-not-for-production"


def _fernet() -> Fernet:
    s = get_settings()
    raw = s.secret_key
    if not raw:
        if s.is_prod:
            raise RuntimeError("EVALPLANE_SECRET_KEY is required when EVALPLANE_ENV=prod")
        raw = _DEV_KEY
    try:
        return Fernet(raw.encode())
    except (ValueError, TypeError):
        return Fernet(base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest()))


def encrypt(text: str) -> str:
    return _fernet().encrypt(text.encode()).decode()


def decrypt(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken as exc:
        raise ValueError(
            "secret cannot be decrypted with the configured EVALPLANE_SECRET_KEY"
        ) from exc
