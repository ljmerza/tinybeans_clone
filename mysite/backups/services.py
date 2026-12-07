"""What the circle backups API does, apart from HTTP.

Connecting Google Drive, choosing the folder, pausing and resuming,
disconnecting, and starting exports and imports. The views check who is
asking and shape the responses; everything here raises ``BackupError`` with a
fixed code (an i18n key under ``backups.``) when it refuses.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import uuid
from collections.abc import Iterator

from django.conf import settings
from django.db import IntegrityError, transaction
from rest_framework import status
from rest_framework.exceptions import PermissionDenied

from . import archive, google_oauth, jobs, media_io, sync, tasks
from .drive import DriveClient, DriveError, DriveNotFound
from .models import (
    ACTIVE_JOB_STATUSES,
    NEEDS_FOLDER_STATUSES,
    RESUMABLE_STATUSES,
    CircleDriveConnection,
    CircleExport,
    CircleImport,
    DriveBackupItem,
    DriveConnectionStatus,
    ErrorCode,
)

logger = logging.getLogger(__name__)


class BackupError(Exception):
    """A refusal the API passes on as ``backups.<code>`` with ``status_code``."""

    def __init__(self, code: str, status_code: int = status.HTTP_400_BAD_REQUEST):
        super().__init__(code)
        self.code = code
        self.status_code = status_code


@contextlib.contextmanager
def google_access(connection: CircleDriveConnection) -> Iterator[None]:
    """Google revoked or expired the access: the backup waits for a reconnect, and the admin is told."""
    try:
        yield
    except google_oauth.TokenRevoked as exc:
        connection.mark_problem(DriveConnectionStatus.REAUTH_REQUIRED)
        raise BackupError("reauth_required") from exc


def account_used_elsewhere(connection: CircleDriveConnection, email: str | None = None) -> bool:
    """Whether another circle backs up to the same Google account.

    Revoking a token revokes the account's whole grant to this app, which
    would cut off that other circle's backup too, so it is skipped then.
    """
    email = email if email is not None else connection.google_email
    if not email:
        return False
    return (
        CircleDriveConnection.objects.filter(google_email__iexact=email)
        .exclude(circle_id=connection.circle_id)
        .exists()
    )


def restart_backup(circle_id: int) -> None:
    """Replace any running run with a full one, for a new folder."""
    sync.stop_running_run(circle_id, ErrorCode.SUPERSEDED)
    tasks.start_backup(circle_id, full=True)


# -- Drive -------------------------------------------------------------------

DEFAULT_FOLDER_NAME = "Circles backup"


def _default_folder(connection: CircleDriveConnection) -> tuple[str, str] | None:
    """The folder a new connection backs up into, without asking the admin.

    Another circle backed up from the same Google account shares its folder (each circle gets its
    own subfolder); else a "Circles backup" folder this app made earlier at the top of the Drive;
    else a new one. ``None`` when Drive refuses, so the admin can choose one instead.
    """
    client = DriveClient(connection.refresh_token or "")
    sibling = (
        CircleDriveConnection.objects.filter(google_email__iexact=connection.google_email)
        .exclude(circle_id=connection.circle_id)
        .exclude(folder_id="")
        .values_list("folder_id", flat=True)
        .first()
    )
    try:
        if sibling:
            try:
                meta = client.folder_usable(sibling)
                return meta["id"], meta.get("name", "")
            except DriveNotFound:
                pass
        folder_id = client.find_child("root", DEFAULT_FOLDER_NAME, folder=True) or client.create_folder(
            DEFAULT_FOLDER_NAME
        )
        return folder_id, DEFAULT_FOLDER_NAME
    except (DriveError, google_oauth.DriveAuthError):
        logger.warning("Could not make the default Drive folder for circle %s", connection.circle_id, exc_info=True)
        return None


def connect(user, code: str, state_token: str, require_admin) -> tuple[CircleDriveConnection, bool]:
    """Finish connecting with what Google sent back. Returns the connection and whether it was the same account.

    The same Google account keeps the folder and what is already backed up;
    another account can't see what the first one made, so it starts over.
    ``require_admin(user, circle_id)`` runs once the circle is known.
    """
    try:
        state = google_oauth.claim_state(state_token, user)
    except google_oauth.DriveAuthError as exc:
        raise BackupError(exc.code) from exc
    circle_id = state.circle_id
    require_admin(user, circle_id)
    try:
        result = google_oauth.exchange_code(code, state)
    except google_oauth.DriveAuthError as exc:
        raise BackupError(exc.code) from exc

    connection = CircleDriveConnection.objects.filter(circle_id=circle_id).first()
    old_token = connection.refresh_token if connection else None
    old_email = connection.google_email if connection else ""
    same_account = bool(connection and result.email and connection.google_email.lower() == result.email.lower())
    if connection is None:
        connection = CircleDriveConnection(circle_id=circle_id)
    if not same_account:
        sync.stop_running_run(circle_id, ErrorCode.SUPERSEDED)
        connection.forget_backup()
        connection.folder_id = connection.folder_name = ""
    connection.connected_by = user
    connection.google_email = result.email
    connection.refresh_token = result.refresh_token
    connection.last_error = ""
    if not connection.folder_id and (folder := _default_folder(connection)):
        connection.folder_id, connection.folder_name = folder
    connection.status = DriveConnectionStatus.ACTIVE if connection.folder_id else DriveConnectionStatus.NEEDS_FOLDER
    connection.save()
    if old_token and not same_account and not account_used_elsewhere(connection, old_email):
        google_oauth.revoke(old_token)
    if connection.status == DriveConnectionStatus.ACTIVE:
        tasks.start_backup(circle_id, full=not same_account)
    return connection, same_account


def choose_folder(connection: CircleDriveConnection, folder_id: str | None, create_name: str | None) -> None:
    """Use a picked folder, or make one by name, and start a full backup into it."""
    client = DriveClient(connection.refresh_token or "")
    with google_access(connection):
        try:
            if folder_id:
                meta = client.folder_usable(folder_id)
                folder_id, folder_name = meta["id"], meta.get("name", "")
            else:
                folder_name = archive.safe_name(create_name or "", 100, "Circles backup")
                folder_id = client.create_folder(folder_name)
        except google_oauth.TokenRevoked:
            raise
        except (DriveNotFound, DriveError, google_oauth.DriveAuthError) as exc:
            raise BackupError("folder_not_usable") from exc

    if folder_id != connection.folder_id:
        connection.forget_backup()
    connection.folder_id = folder_id
    connection.folder_name = folder_name
    connection.status = DriveConnectionStatus.ACTIVE
    connection.last_error = ""
    connection.save()
    restart_backup(connection.circle_id)


def rename_folder(connection: CircleDriveConnection, name: str) -> None:
    """Rename the backup folder in Drive. Same folder, so nothing is copied again."""
    if not connection.folder_id:
        raise BackupError("folder_required")
    name = archive.safe_name(name, 100, DEFAULT_FOLDER_NAME)
    client = DriveClient(connection.refresh_token or "")
    with google_access(connection):
        try:
            client.update_metadata(connection.folder_id, name=name)
        except google_oauth.TokenRevoked:
            raise
        except (DriveNotFound, DriveError, google_oauth.DriveAuthError) as exc:
            raise BackupError("folder_not_usable") from exc
    # Circles backed up from the same account can share the folder.
    CircleDriveConnection.objects.filter(folder_id=connection.folder_id).update(folder_name=name)
    connection.folder_name = name


def set_paused(connection: CircleDriveConnection, paused: bool) -> None:
    """Pause, or resume (which backs up right away). A running run stops at its next batch."""
    if paused:
        if connection.status == DriveConnectionStatus.ACTIVE:
            connection.status = DriveConnectionStatus.PAUSED
            connection.save(update_fields=["status", "updated_at"])
        return
    if connection.status == DriveConnectionStatus.ACTIVE:
        return
    if connection.status not in RESUMABLE_STATUSES:
        raise BackupError("folder_required" if connection.status in NEEDS_FOLDER_STATUSES else "reconnect_required")
    connection.status = DriveConnectionStatus.ACTIVE
    connection.last_error = ""
    connection.save(update_fields=["status", "last_error", "updated_at"])
    tasks.start_backup(connection.circle_id)


def back_up_now(connection: CircleDriveConnection) -> None:
    if connection.status != DriveConnectionStatus.ACTIVE:
        raise BackupError("not_active")
    if not tasks.start_backup(connection.circle_id):
        raise BackupError("run_in_progress", status.HTTP_409_CONFLICT)


def picker_token(connection: CircleDriveConnection, user) -> str:
    """A short-lived access token for the Google folder picker; only for the admin whose account it is."""
    if connection.connected_by_id != user.pk:
        raise PermissionDenied("Only the admin who connected Google Drive can pick its folder.")
    with google_access(connection):
        try:
            return DriveClient(connection.refresh_token or "").access_token()
        except google_oauth.TokenRevoked:
            raise
        except google_oauth.DriveAuthError as exc:
            raise BackupError("google_unreachable", status.HTTP_502_BAD_GATEWAY) from exc


def disconnect(connection: CircleDriveConnection) -> None:
    """Stop the backup, revoke the app's access at Google and forget the token. Drive keeps the files."""
    sync.stop_running_run(connection.circle_id, ErrorCode.DISCONNECTED)
    token = connection.refresh_token
    if token and not account_used_elsewhere(connection):
        google_oauth.revoke(token)
    DriveBackupItem.objects.filter(circle_id=connection.circle_id).delete()
    connection.delete()


# -- exports and imports -----------------------------------------------------


def start_export(circle_id: int, user) -> CircleExport:
    jobs.expire_stuck(CircleExport, circle_id)
    try:
        # The database allows one export in progress per circle.
        with transaction.atomic():
            item = CircleExport.objects.create(circle_id=circle_id, requested_by=user)
    except IntegrityError as exc:
        raise BackupError("export_in_progress", status.HTTP_409_CONFLICT) from exc
    jobs.enqueue(item, tasks.build_export)
    item.refresh_from_db()
    return item


def import_enabled() -> bool:
    """Import is switched off until it is ready (see the feature doc); export always works."""
    return settings.CIRCLE_IMPORT_ENABLED


def _remove_quietly(path: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.remove(path)


def start_import(circle_id: int, user, upload) -> CircleImport:
    """Park the uploaded zip where the worker can read it and queue the import."""
    if upload is None:
        raise BackupError("file_required")
    if upload.size > settings.CIRCLE_IMPORT_MAX_BYTES:
        raise BackupError("file_too_large", status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
    if not upload.name.lower().endswith(".zip"):
        raise BackupError("not_a_zip")
    jobs.expire_stuck(CircleImport, circle_id)
    if CircleImport.objects.filter(circle_id=circle_id, status__in=ACTIVE_JOB_STATUSES).exists():
        # Spares a second upload the copy; the database constraint below is what decides.
        raise BackupError("import_in_progress", status.HTTP_409_CONFLICT)

    # The web container's own temp dir isn't shared with the worker.
    path = os.path.join(media_io.temp_dir(), f"import-{uuid.uuid4().hex}.zip")
    try:
        temporary = getattr(upload, "temporary_file_path", None)
        if temporary:
            shutil.move(temporary(), path)
        else:
            with open(path, "wb") as target:
                for chunk in upload.chunks():
                    target.write(chunk)
        with transaction.atomic():
            item = CircleImport.objects.create(
                circle_id=circle_id, requested_by=user, original_filename=upload.name[:255], temp_path=path
            )
    except IntegrityError as exc:
        _remove_quietly(path)
        raise BackupError("import_in_progress", status.HTTP_409_CONFLICT) from exc
    except BaseException:
        _remove_quietly(path)
        raise
    if not jobs.enqueue(item, tasks.run_import):
        _remove_quietly(path)
    item.refresh_from_db()
    return item
