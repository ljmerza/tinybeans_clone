"""The Drive consent flow and the Drive REST client, with every HTTP call mocked."""

from datetime import timedelta
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from django.utils import timezone

from mysite.backups import drive, google_oauth
from mysite.backups.models import DriveOAuthState

pytestmark = pytest.mark.django_db

REDIRECT = "http://localhost:3000/drive/callback"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"


def response(status=200, payload=None, text="", headers=None):
    mock = MagicMock()
    mock.status_code = status
    mock.json.return_value = payload or {}
    mock.text = text or (str(payload) if payload else "")
    mock.content = b"x" if payload else b""
    mock.headers = headers or {}
    return mock


def test_start_builds_an_offline_drive_consent_url_and_stores_an_encrypted_verifier(admin, circle):
    url = google_oauth.start(circle.id, admin, REDIRECT)

    query = parse_qs(urlparse(url).query)
    assert query["access_type"] == ["offline"] and query["prompt"] == ["consent"]
    assert DRIVE_SCOPE in query["scope"][0].split()
    assert query["code_challenge_method"] == ["S256"]
    state = DriveOAuthState.objects.get(state_token=query["state"][0])
    assert state.circle_id == circle.id and state.user == admin
    assert state.code_verifier and state.code_verifier not in state._code_verifier_encrypted


def test_start_refuses_a_redirect_uri_not_on_the_list(admin, circle):
    with pytest.raises(google_oauth.DriveAuthError) as exc:
        google_oauth.start(circle.id, admin, "https://evil.example/drive/callback")
    assert exc.value.code == "invalid_redirect_uri"


def test_state_is_single_use_bound_to_its_admin_and_expires(admin, member, circle):
    token = parse_qs(urlparse(google_oauth.start(circle.id, admin, REDIRECT)).query)["state"][0]

    with pytest.raises(google_oauth.DriveAuthError):
        google_oauth.claim_state(token, member)
    assert google_oauth.claim_state(token, admin).circle_id == circle.id
    with pytest.raises(google_oauth.DriveAuthError):
        google_oauth.claim_state(token, admin)

    token = parse_qs(urlparse(google_oauth.start(circle.id, admin, REDIRECT)).query)["state"][0]
    DriveOAuthState.objects.filter(state_token=token).update(expires_at=timezone.now() - timedelta(seconds=1))
    with pytest.raises(google_oauth.DriveAuthError):
        google_oauth.claim_state(token, admin)


def _claimed_state(admin, circle):
    token = parse_qs(urlparse(google_oauth.start(circle.id, admin, REDIRECT)).query)["state"][0]
    return google_oauth.claim_state(token, admin)


def test_exchange_returns_the_refresh_token_and_email(admin, circle):
    state = _claimed_state(admin, circle)
    tokens = {"access_token": "at", "refresh_token": "rt", "scope": f"openid {DRIVE_SCOPE}"}
    with (
        patch("mysite.backups.google_oauth.requests.post", return_value=response(payload=tokens)) as post,
        patch("mysite.backups.google_oauth.requests.get", return_value=response(payload={"email": "a@gmail.com"})),
    ):
        result = google_oauth.exchange_code("the-code", state)

    assert (result.refresh_token, result.email) == ("rt", "a@gmail.com")
    sent = post.call_args.kwargs["data"]
    assert sent["code_verifier"] == state.code_verifier and sent["redirect_uri"] == REDIRECT


@pytest.mark.parametrize(
    ("tokens", "code"),
    [
        ({"access_token": "at", "refresh_token": "rt", "scope": "openid"}, "drive_scope_missing"),
        ({"access_token": "at", "scope": DRIVE_SCOPE}, "no_refresh_token"),
    ],
)
def test_exchange_refuses_a_consent_without_drive_access_or_refresh_token(admin, circle, tokens, code):
    state = _claimed_state(admin, circle)
    with (
        patch("mysite.backups.google_oauth.requests.post", return_value=response(payload=tokens)),
        pytest.raises(google_oauth.DriveAuthError) as exc,
    ):
        google_oauth.exchange_code("the-code", state)
    assert exc.value.code == code


def test_refresh_maps_invalid_grant_to_token_revoked():
    with (
        patch(
            "mysite.backups.google_oauth.requests.post",
            return_value=response(400, text='{"error": "invalid_grant"}'),
        ),
        pytest.raises(google_oauth.TokenRevoked),
    ):
        google_oauth.refresh_access_token("rt")


@pytest.mark.parametrize(
    ("status", "reason", "error"),
    [
        (404, "notFound", drive.DriveNotFound),
        (403, "storageQuotaExceeded", drive.DriveFull),
        (403, "userRateLimitExceeded", drive.DriveRateLimited),
        (429, "", drive.DriveRateLimited),
        (503, "", drive.DriveUnavailable),
        (400, "badRequest", drive.DriveError),
    ],
)
def test_drive_errors_map_to_what_the_backup_reacts_to(status, reason, error):
    failed = response(status, payload={"error": {"errors": [{"reason": reason}]}})
    with pytest.raises(error):
        drive._raise_for(failed)


def test_client_refreshes_the_access_token_once_on_401():
    client = drive.DriveClient("rt", access_token="stale")
    with (
        patch("mysite.backups.google_oauth.refresh_access_token", return_value=("fresh", 3600)) as refresh,
        patch(
            "mysite.backups.drive.requests.request",
            side_effect=[response(401), response(payload={"id": "f1", "name": "x"})],
        ) as request,
    ):
        assert client.get("f1")["id"] == "f1"
    refresh.assert_called_once_with("rt")
    assert request.call_args.kwargs["headers"]["Authorization"] == "Bearer fresh"


def test_large_files_go_up_in_resumable_chunks(tmp_path, settings):
    settings.DRIVE_UPLOAD_CHUNK_BYTES = drive.CHUNK_UNIT
    path = tmp_path / "video.mp4"
    size = drive.SIMPLE_UPLOAD_MAX + drive.CHUNK_UNIT + 10
    path.write_bytes(b"v" * size)
    client = drive.DriveClient("rt", access_token="at")
    puts = []

    def put(url, data, headers, timeout):
        puts.append(headers["Content-Range"])
        end = int(headers["Content-Range"].split("-")[1].split("/")[0])
        if end + 1 >= size:
            return response(201, payload={"id": "video-id"})
        return response(308, headers={"Range": f"bytes=0-{end}"})

    with (
        patch(
            "mysite.backups.drive.requests.request",
            return_value=response(200, headers={"Location": "https://upload.test/session"}),
        ) as start,
        patch("mysite.backups.drive.requests.put", side_effect=put),
    ):
        assert client.upload_file("video.mp4", "parent", str(path), "video/mp4") == "video-id"

    assert start.call_args.kwargs["params"]["uploadType"] == "resumable"
    assert puts[0] == f"bytes 0-{drive.CHUNK_UNIT - 1}/{size}"
    assert puts[-1].endswith(f"-{size - 1}/{size}")
    assert len(puts) == -(-size // drive.CHUNK_UNIT)


def test_find_child_escapes_quotes_in_names():
    client = drive.DriveClient("rt", access_token="at")
    with patch("mysite.backups.drive.requests.request", return_value=response(payload={"files": []})) as request:
        assert client.find_child("root", "Mom's photos", folder=True) is None
    assert "name = 'Mom\\'s photos'" in request.call_args.kwargs["params"]["q"]
