"""A small Google Drive v3 client: folders, small files, resumable uploads of large ones.

Plain ``requests`` against the REST API (no Google client library), so tests
mock one function. Every call refreshes the access token when it runs out and
maps Drive's failures onto the few errors the backup reacts to.
"""

from __future__ import annotations

import json
import os
import time
from typing import BinaryIO

import requests
from django.conf import settings

from . import google_oauth

API = "https://www.googleapis.com/drive/v3/files"
UPLOAD_API = "https://www.googleapis.com/upload/drive/v3/files"
FOLDER_MIME = "application/vnd.google-apps.folder"
# Folders picked from a shared drive work too.
COMMON_PARAMS = {"supportsAllDrives": "true"}
# Google requires resumable chunks in multiples of 256 KiB.
CHUNK_UNIT = 256 * 1024
# Files up to this size go in one multipart request.
SIMPLE_UPLOAD_MAX = 5 * 1024 * 1024


class DriveError(Exception):
    """A Drive call failed in a way the run can't fix by itself. ``code`` is a fixed string."""

    code = "drive_error"

    def __init__(self, detail: str = "", status: int | None = None):
        super().__init__(detail or self.code)
        self.status = status


class DriveNotFound(DriveError):
    code = "not_found"


class DriveFull(DriveError):
    code = "drive_full"


class DriveRateLimited(DriveError):
    code = "rate_limited"


class DriveUnavailable(DriveError):
    """A network failure or a 5xx: worth trying again later."""

    code = "drive_unavailable"


def _reasons(response: requests.Response) -> set[str]:
    try:
        errors = response.json().get("error", {}).get("errors", [])
    except ValueError:
        return set()
    return {error.get("reason", "") for error in errors}


def _raise_for(response: requests.Response) -> None:
    status = response.status_code
    if status < 400:
        return
    detail = response.text[:300]
    reasons = _reasons(response)
    if status == 404:
        raise DriveNotFound(detail, status)
    if status == 403 and "storageQuotaExceeded" in reasons:
        raise DriveFull(detail, status)
    if status == 429 or (status == 403 and reasons & {"rateLimitExceeded", "userRateLimitExceeded"}):
        raise DriveRateLimited(detail, status)
    if status >= 500:
        raise DriveUnavailable(detail, status)
    raise DriveError(detail, status)


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


class DriveClient:
    """Drive calls as one Google account, from its refresh token."""

    def __init__(self, refresh_token: str, access_token: str | None = None):
        self.refresh_token = refresh_token
        self._access_token = access_token
        self._expires_at = time.monotonic() + 3000 if access_token else 0.0
        self.timeout = settings.DRIVE_REQUEST_TIMEOUT_SECONDS

    # -- plumbing -----------------------------------------------------------

    def access_token(self) -> str:
        """A current access token (also what the folder picker in the browser gets)."""
        if not self._access_token or time.monotonic() >= self._expires_at:
            token, lifetime = google_oauth.refresh_access_token(self.refresh_token)
            self._access_token = token
            self._expires_at = time.monotonic() + max(lifetime - 120, 60)
        return self._access_token

    def _request(self, method: str, url: str, *, params=None, headers=None, **kwargs) -> requests.Response:
        """One call, retried once with a new access token on a 401."""
        query = {**COMMON_PARAMS, **(params or {})}
        for attempt in range(2):
            all_headers = {"Authorization": f"Bearer {self.access_token()}", **(headers or {})}
            try:
                response = requests.request(
                    method, url, params=query, headers=all_headers, timeout=self.timeout, **kwargs
                )
            except requests.RequestException as exc:
                raise DriveUnavailable(str(exc)) from exc
            if response.status_code == 401 and attempt == 0:
                self._access_token = None
                continue
            return response
        return response

    def _json(self, method: str, url: str, **kwargs) -> dict:
        response = self._request(method, url, **kwargs)
        _raise_for(response)
        return response.json() if response.content else {}

    # -- folders and metadata ----------------------------------------------

    def get(self, file_id: str, fields: str = "id,name,mimeType,trashed") -> dict:
        return self._json("GET", f"{API}/{file_id}", params={"fields": fields})

    def folder_usable(self, folder_id: str) -> dict:
        """The folder's metadata. ``DriveNotFound`` when it is gone, in the trash, or not a folder."""
        meta = self.get(folder_id, fields="id,name,mimeType,trashed,capabilities(canAddChildren)")
        if meta.get("trashed") or meta.get("mimeType") != FOLDER_MIME:
            raise DriveNotFound(f"{folder_id} is not a usable folder")
        if not meta.get("capabilities", {}).get("canAddChildren", True):
            raise DriveError(f"no permission to add files to {folder_id}", 403)
        return meta

    def create_folder(self, name: str, parent_id: str | None = None, app_properties: dict | None = None) -> str:
        body = {"name": name, "mimeType": FOLDER_MIME}
        if parent_id:
            body["parents"] = [parent_id]
        if app_properties:
            body["appProperties"] = app_properties
        return self._json("POST", API, params={"fields": "id"}, json=body)["id"]

    def find_child(self, parent_id: str, name: str, folder: bool | None = None) -> str | None:
        """The id of a non-trashed child of ``parent_id`` called ``name``, if this app can see one."""
        query = f"'{_escape(parent_id)}' in parents and name = '{_escape(name)}' and trashed = false"
        if folder is True:
            query += f" and mimeType = '{FOLDER_MIME}'"
        elif folder is False:
            query += f" and mimeType != '{FOLDER_MIME}'"
        found = self._json(
            "GET",
            API,
            params={"q": query, "fields": "files(id)", "pageSize": "1", "includeItemsFromAllDrives": "true"},
        )
        files = found.get("files") or []
        return files[0]["id"] if files else None

    def update_metadata(
        self, file_id: str, *, name: str | None = None, add_parent: str | None = None, remove_parent: str | None = None
    ) -> None:
        params = {"fields": "id"}
        if add_parent:
            params["addParents"] = add_parent
        if remove_parent:
            params["removeParents"] = remove_parent
        self._json("PATCH", f"{API}/{file_id}", params=params, json={"name": name} if name else {})

    # -- file contents ------------------------------------------------------

    def upload_bytes(
        self, name: str, parent_id: str, data: bytes, mime_type: str, app_properties: dict | None = None
    ) -> str:
        """Create a small file in one multipart request; returns its id."""
        metadata = {"name": name, "parents": [parent_id]}
        if app_properties:
            metadata["appProperties"] = app_properties
        boundary = "circles-backup-boundary"
        body = (
            (
                f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(metadata)}\r\n"
                f"--{boundary}\r\nContent-Type: {mime_type}\r\n\r\n"
            ).encode()
            + data
            + f"\r\n--{boundary}--".encode()
        )
        return self._json(
            "POST",
            UPLOAD_API,
            params={"uploadType": "multipart", "fields": "id"},
            headers={"Content-Type": f"multipart/related; boundary={boundary}"},
            data=body,
        )["id"]

    def replace_bytes(self, file_id: str, data: bytes, mime_type: str) -> None:
        """Overwrite a small file's contents in place (same id, so links to it keep working)."""
        self._json(
            "PATCH",
            f"{UPLOAD_API}/{file_id}",
            params={"uploadType": "media", "fields": "id"},
            headers={"Content-Type": mime_type},
            data=data,
        )

    def upload_file(
        self, name: str, parent_id: str, path: str, mime_type: str, app_properties: dict | None = None
    ) -> str:
        """Upload a file from disk: one request when small, a resumable session in chunks when large."""
        size = os.path.getsize(path)
        if size <= SIMPLE_UPLOAD_MAX:
            with open(path, "rb") as handle:
                return self.upload_bytes(name, parent_id, handle.read(), mime_type, app_properties)
        with open(path, "rb") as handle:
            return self._resumable_upload(name, parent_id, handle, size, mime_type, app_properties)

    def _resumable_upload(
        self, name: str, parent_id: str, handle: BinaryIO, size: int, mime_type: str, app_properties: dict | None
    ) -> str:
        metadata = {"name": name, "parents": [parent_id]}
        if app_properties:
            metadata["appProperties"] = app_properties
        start = self._request(
            "POST",
            UPLOAD_API,
            params={"uploadType": "resumable", "fields": "id"},
            headers={
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Type": mime_type,
                "X-Upload-Content-Length": str(size),
            },
            json=metadata,
        )
        _raise_for(start)
        session_url = start.headers["Location"]
        chunk = max(CHUNK_UNIT, settings.DRIVE_UPLOAD_CHUNK_BYTES // CHUNK_UNIT * CHUNK_UNIT)
        offset = 0
        while True:
            handle.seek(offset)
            data = handle.read(chunk)
            end = offset + len(data) - 1
            try:
                # The session URL carries its own authorization.
                response = requests.put(
                    session_url,
                    data=data,
                    headers={"Content-Length": str(len(data)), "Content-Range": f"bytes {offset}-{end}/{size}"},
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:
                raise DriveUnavailable(str(exc)) from exc
            if response.status_code in (200, 201):
                return response.json()["id"]
            if response.status_code != 308:
                _raise_for(response)
                raise DriveError(f"unexpected upload status {response.status_code}", response.status_code)
            # 308: Google says how much it has; carry on from there.
            received = response.headers.get("Range")
            offset = int(received.rsplit("-", 1)[1]) + 1 if received else 0
