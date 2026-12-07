"""Encrypt the secrets the backups keep (a Drive refresh token, a PKCE verifier) with the 2FA Fernet key."""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings


def _cipher() -> Fernet:
    return Fernet(settings.TWOFA_ENCRYPTION_KEY.encode())


def encrypt(value: str) -> str:
    return _cipher().encrypt(value.encode()).decode()


def decrypt(value: str) -> str | None:
    """The plaintext, or ``None`` when empty or not readable with the current key."""
    if not value:
        return None
    try:
        return _cipher().decrypt(value.encode()).decode()
    except (InvalidToken, ValueError):
        return None
