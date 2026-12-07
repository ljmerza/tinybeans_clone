"""The "Connect Google Drive" consent: authorization URL, code exchange, token refresh and revocation.

Same Google OAuth client and PKCE shape as sign-in (``mysite.auth.services.oauth``),
but it asks for offline access to ``drive.file`` and keeps the refresh token, and
it is bound to a circle and its admin instead of a login.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlencode

import requests
from django.conf import settings
from django.utils import timezone

from .models import DriveOAuthState

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
TIMEOUT_SECONDS = 20


class DriveAuthError(Exception):
    """The consent or a token call failed. ``code`` is a fixed string the API returns."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


class TokenRevoked(DriveAuthError):
    """Google refused the refresh token: the admin revoked access, or it expired."""

    def __init__(self, detail: str = ""):
        super().__init__("reauth_required", detail)


@dataclass(frozen=True)
class ConnectResult:
    refresh_token: str
    access_token: str
    email: str
    granted_scopes: frozenset


def configured() -> bool:
    return bool(settings.GOOGLE_OAUTH_CLIENT_ID and settings.GOOGLE_OAUTH_CLIENT_SECRET)


def _pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def start(circle_id: int, user, redirect_uri: str) -> str:
    """Record a connect attempt and return the Google consent URL to send the admin to."""
    if redirect_uri not in settings.GOOGLE_DRIVE_REDIRECT_URIS:
        raise DriveAuthError("invalid_redirect_uri")
    verifier, challenge = _pkce_pair()
    state = DriveOAuthState(
        state_token=secrets.token_urlsafe(64),
        circle_id=circle_id,
        user=user,
        redirect_uri=redirect_uri,
        expires_at=timezone.now() + timedelta(seconds=settings.OAUTH_STATE_EXPIRATION),
    )
    state.code_verifier = verifier
    state.save()
    params = {
        "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(settings.GOOGLE_DRIVE_SCOPES),
        "state": state.state_token,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        # A refresh token is the point: backups run when nobody is signed in.
        "access_type": "offline",
        # Without consent, Google only sends a refresh token the first time an account connects.
        "prompt": "consent",
        "include_granted_scopes": "false",
    }
    return f"{AUTH_URL}?{urlencode(params)}"


def claim_state(state_token: str, user) -> DriveOAuthState:
    """The unused, unexpired state this admin started, claimed so it can't be used again."""
    state = DriveOAuthState.objects.filter(state_token=state_token, user=user).first()
    if state is None or state.expires_at <= timezone.now() or not state.claim():
        raise DriveAuthError("invalid_state")
    return state


def _post(url: str, data: dict) -> requests.Response:
    try:
        return requests.post(url, data=data, timeout=TIMEOUT_SECONDS)
    except requests.RequestException as exc:
        raise DriveAuthError("google_unreachable", str(exc)) from exc


def exchange_code(code: str, state: DriveOAuthState) -> ConnectResult:
    """Trade the consent's code for tokens, check Drive access was granted, and look up the account's email."""
    response = _post(
        TOKEN_URL,
        {
            "code": code,
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
            "redirect_uri": state.redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": state.code_verifier or "",
        },
    )
    if response.status_code != 200:
        raise DriveAuthError("exchange_failed", response.text[:200])
    payload = response.json()
    scopes = frozenset((payload.get("scope") or "").split())
    if "https://www.googleapis.com/auth/drive.file" not in scopes:
        # The consent screen lets the admin untick Drive access.
        raise DriveAuthError("drive_scope_missing")
    refresh_token = payload.get("refresh_token")
    if not refresh_token:
        raise DriveAuthError("no_refresh_token")
    access_token = payload["access_token"]
    try:
        info = requests.get(USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"}, timeout=TIMEOUT_SECONDS)
        email = info.json().get("email", "") if info.status_code == 200 else ""
    except (requests.RequestException, ValueError):
        email = ""
    return ConnectResult(refresh_token=refresh_token, access_token=access_token, email=email, granted_scopes=scopes)


def refresh_access_token(refresh_token: str) -> tuple[str, int]:
    """A fresh access token and its lifetime in seconds. ``TokenRevoked`` when Google refuses the refresh token."""
    response = _post(
        TOKEN_URL,
        {
            "refresh_token": refresh_token,
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
            "grant_type": "refresh_token",
        },
    )
    if response.status_code == 400 and "invalid_grant" in response.text:
        raise TokenRevoked(response.text[:200])
    if response.status_code != 200:
        raise DriveAuthError("refresh_failed", response.text[:200])
    payload = response.json()
    return payload["access_token"], int(payload.get("expires_in", 3600))


def revoke(refresh_token: str) -> bool:
    """Ask Google to forget the grant. Best effort: disconnecting goes ahead either way."""
    try:
        response = requests.post(REVOKE_URL, data={"token": refresh_token}, timeout=TIMEOUT_SECONDS)
    except requests.RequestException:
        return False
    return response.status_code == 200
