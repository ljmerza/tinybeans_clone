"""Circle backups API for circle admins: Google Drive backup, export zips, imports.

Mounted under ``/api/users/circles/<circle_id>/backups/`` with the other
per-circle admin APIs (plus the one Drive callback, which isn't per circle).
JWT only, real circle admins only. Error codes are ``backups.<code>`` i18n keys.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import uuid

from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import Http404
from django.utils.decorators import method_decorator
from django_ratelimit.decorators import ratelimit
from drf_spectacular.utils import OpenApiResponse, OpenApiTypes, extend_schema
from rest_framework import status
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.authentication import JWTAuthentication

from mysite.albums.views import is_circle_admin
from mysite.audit import AuditEvent, log_audit_event
from mysite.circles.models import CircleMembership
from mysite.notification_utils import create_message, error_response, rate_limit_response

from . import archive, export, google_oauth, media_io, sync, tasks
from .drive import DriveClient, DriveError, DriveNotFound
from .models import (
    ACTIVE_JOB_STATUSES,
    CircleDriveConnection,
    CircleExport,
    CircleImport,
    DriveBackupItem,
    DriveConnectionStatus,
    JobStatus,
)
from .serializers import (
    DriveCallbackSerializer,
    DriveConnectSerializer,
    DriveFolderSerializer,
    DriveUpdateSerializer,
)

logger = logging.getLogger(__name__)

CONNECT_RATE = "10/h"
SYNC_RATE = "6/h"
EXPORT_RATE = "3/h"
IMPORT_RATE = "3/h"
# The statuses an admin can resume from without connecting again or choosing a folder again.
RESUMABLE_STATUSES = {DriveConnectionStatus.PAUSED, DriveConnectionStatus.DRIVE_FULL}


def require_backup_admin(user, circle_id):
    """404 outside the circle, 403 for members who aren't its admins."""
    if not CircleMembership.objects.filter(circle_id=circle_id, user=user).exists():
        raise Http404
    if not is_circle_admin(user, circle_id):
        raise PermissionDenied("Only circle admins can manage backups.")


def _error(code: str, status_code: int) -> Response:
    key = f"backups.{code}"
    return error_response(key, [create_message(key)], status_code)


def _audit(action: str, user, circle_id: int, **metadata):
    log_audit_event(
        AuditEvent(
            action=action,
            actor_type="user",
            actor_id=str(user.pk),
            target_type="circle",
            target_id=str(circle_id),
            metadata=metadata,
        )
    )


def _picker_config() -> dict | None:
    if settings.GOOGLE_PICKER_API_KEY and settings.GOOGLE_CLOUD_PROJECT_NUMBER:
        return {
            "api_key": settings.GOOGLE_PICKER_API_KEY,
            "app_id": settings.GOOGLE_CLOUD_PROJECT_NUMBER,
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
        }
    return None


def drive_payload(circle_id: int, user) -> dict:
    connection = (
        CircleDriveConnection.objects.select_related("connected_by", "circle").filter(circle_id=circle_id).first()
    )
    if connection is None:
        return {"available": google_oauth.configured(), "connected": False, "picker": _picker_config()}
    run = sync.running_run(circle_id)
    return {
        "available": google_oauth.configured(),
        "connected": True,
        "google_email": connection.google_email,
        "connected_by": (
            {"id": connection.connected_by_id, "name": connection.connected_by.display_name}
            if connection.connected_by
            else None
        ),
        "is_connector": connection.connected_by_id == user.pk,
        "folder": {"id": connection.folder_id, "name": connection.folder_name} if connection.folder_id else None,
        "status": connection.status,
        "last_error": connection.last_error,
        "last_run_at": connection.last_run_at,
        "last_success_at": connection.last_success_at,
        "backed_up_posts": connection.backed_up_posts,
        "total_posts": connection.circle.keeps.count(),
        "running": (
            {"full": run.full, "started_at": run.started_at, "counts": run.counts} if run is not None else None
        ),
        "picker": _picker_config(),
    }


def _account_used_elsewhere(connection: CircleDriveConnection, email: str | None = None) -> bool:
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


def _remove_quietly(path: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.remove(path)


def _connection_or_404(circle_id: int) -> CircleDriveConnection:
    connection = CircleDriveConnection.objects.select_related("circle").filter(circle_id=circle_id).first()
    if connection is None:
        raise Http404
    return connection


class CircleDriveBackupView(APIView):
    authentication_classes = [JWTAuthentication]

    @extend_schema(
        summary="Google Drive backup status",
        description="Whether the circle backs up to Google Drive, whose Drive and which folder, and how the last "
        "run went. `available: false` when the server has no Google OAuth client. Circle admins only.",
        responses={200: OpenApiResponse(response=OpenApiTypes.OBJECT)},
    )
    def get(self, request, circle_id):
        require_backup_admin(request.user, circle_id)
        return Response(drive_payload(circle_id, request.user))

    @extend_schema(
        summary="Pause or resume the Google Drive backup",
        request=DriveUpdateSerializer,
        responses={
            200: OpenApiResponse(response=OpenApiTypes.OBJECT, description="The status, as GET returns it"),
            400: OpenApiResponse(description="`backups.folder_required` or `backups.reconnect_required`"),
        },
    )
    def put(self, request, circle_id):
        require_backup_admin(request.user, circle_id)
        connection = _connection_or_404(circle_id)
        serializer = DriveUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        if serializer.validated_data["paused"]:
            if connection.status == DriveConnectionStatus.ACTIVE:
                connection.status = DriveConnectionStatus.PAUSED
                connection.save(update_fields=["status", "updated_at"])
        elif connection.status != DriveConnectionStatus.ACTIVE:
            if connection.status not in RESUMABLE_STATUSES:
                code = (
                    "folder_required"
                    if connection.status in (DriveConnectionStatus.NEEDS_FOLDER, DriveConnectionStatus.FOLDER_MISSING)
                    else "reconnect_required"
                )
                return _error(code, status.HTTP_400_BAD_REQUEST)
            connection.status = DriveConnectionStatus.ACTIVE
            connection.last_error = ""
            connection.save(update_fields=["status", "last_error", "updated_at"])
            tasks.start_backup(circle_id)
        _audit("circle.drive_backup.update", request.user, circle_id, paused=serializer.validated_data["paused"])
        return Response(drive_payload(circle_id, request.user))

    @extend_schema(
        summary="Disconnect Google Drive",
        description="Stops the backup, asks Google to revoke the app's access and forgets the token. "
        "The files already in Drive stay there.",
        responses={204: None},
    )
    def delete(self, request, circle_id):
        require_backup_admin(request.user, circle_id)
        connection = _connection_or_404(circle_id)
        token = connection.refresh_token
        if token and not _account_used_elsewhere(connection):
            google_oauth.revoke(token)
        DriveBackupItem.objects.filter(circle_id=circle_id).delete()
        connection.delete()
        _audit("circle.drive_backup.disconnect", request.user, circle_id)
        return Response(status=status.HTTP_204_NO_CONTENT)


class CircleDriveConnectView(APIView):
    authentication_classes = [JWTAuthentication]

    @extend_schema(
        summary="Start connecting Google Drive",
        description="Returns Google's consent URL for the admin to open. Google sends them back to "
        "`redirect_uri` (the SPA's `/drive/callback`), which posts the code to the callback endpoint.",
        request=DriveConnectSerializer,
        responses={
            200: OpenApiResponse(response=OpenApiTypes.OBJECT, description="`{auth_url}`"),
            400: OpenApiResponse(description="`backups.invalid_redirect_uri`"),
            404: OpenApiResponse(description="Not a member, or Google OAuth isn't configured"),
        },
    )
    @method_decorator(ratelimit(key="user", rate=CONNECT_RATE, method="POST", block=False))
    def post(self, request, circle_id):
        if getattr(request, "limited", False):
            return rate_limit_response("errors.rate_limit_later")
        require_backup_admin(request.user, circle_id)
        if not google_oauth.configured():
            raise Http404
        serializer = DriveConnectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            url = google_oauth.start(circle_id, request.user, serializer.validated_data["redirect_uri"])
        except google_oauth.DriveAuthError as exc:
            return _error(exc.code, status.HTTP_400_BAD_REQUEST)
        return Response({"auth_url": url})


class DriveCallbackView(APIView):
    authentication_classes = [JWTAuthentication]

    @extend_schema(
        summary="Finish connecting Google Drive",
        description="The SPA posts Google's `code` and `state` here. The state must be one this admin started "
        "in the last few minutes. Connecting the same Google account again keeps the folder and what is "
        "already backed up; another account starts over.",
        request=DriveCallbackSerializer,
        responses={
            200: OpenApiResponse(response=OpenApiTypes.OBJECT, description="`{circle_id, status}`"),
            400: OpenApiResponse(
                description="`backups.invalid_state`, `backups.drive_scope_missing`, `backups.exchange_failed`, ..."
            ),
        },
    )
    @method_decorator(ratelimit(key="user", rate=CONNECT_RATE, method="POST", block=False))
    def post(self, request):
        if getattr(request, "limited", False):
            return rate_limit_response("errors.rate_limit_later")
        serializer = DriveCallbackSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            state = google_oauth.claim_state(serializer.validated_data["state"], request.user)
        except google_oauth.DriveAuthError as exc:
            return _error(exc.code, status.HTTP_400_BAD_REQUEST)
        circle_id = state.circle_id
        require_backup_admin(request.user, circle_id)
        try:
            result = google_oauth.exchange_code(serializer.validated_data["code"], state)
        except google_oauth.DriveAuthError as exc:
            return _error(exc.code, status.HTTP_400_BAD_REQUEST)

        connection = CircleDriveConnection.objects.filter(circle_id=circle_id).first()
        old_token = connection.refresh_token if connection else None
        old_email = connection.google_email if connection else ""
        same_account = bool(connection and result.email and connection.google_email.lower() == result.email.lower())
        if connection is None:
            connection = CircleDriveConnection(circle_id=circle_id)
        if not same_account:
            # Another Google account can't see what the first one made: start over.
            connection.forget_backup()
            connection.folder_id = connection.folder_name = ""
        connection.connected_by = request.user
        connection.google_email = result.email
        connection.refresh_token = result.refresh_token
        connection.last_error = ""
        connection.status = DriveConnectionStatus.ACTIVE if connection.folder_id else DriveConnectionStatus.NEEDS_FOLDER
        connection.save()
        if old_token and not same_account and not _account_used_elsewhere(connection, old_email):
            google_oauth.revoke(old_token)
        if connection.status == DriveConnectionStatus.ACTIVE:
            tasks.start_backup(circle_id)
        _audit("circle.drive_backup.connect", request.user, circle_id, same_account=same_account)
        return Response({"circle_id": circle_id, "status": connection.status})


class CircleDriveFolderView(APIView):
    authentication_classes = [JWTAuthentication]

    @extend_schema(
        summary="Choose the Google Drive folder",
        description="Either `folder_id` (picked with the Google Picker) or `create_name` (a new folder in the "
        "top of the admin's Drive). The circle's backup goes in a folder named after the circle inside it. "
        "Choosing a folder starts the first full backup.",
        request=DriveFolderSerializer,
        responses={
            200: OpenApiResponse(response=OpenApiTypes.OBJECT, description="The status, as GET returns it"),
            400: OpenApiResponse(description="`backups.folder_not_usable`, `backups.reauth_required`"),
        },
    )
    def put(self, request, circle_id):
        require_backup_admin(request.user, circle_id)
        connection = _connection_or_404(circle_id)
        serializer = DriveFolderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        client = DriveClient(connection.refresh_token or "")
        try:
            if serializer.validated_data.get("folder_id"):
                meta = client.folder_usable(serializer.validated_data["folder_id"])
                folder_id, folder_name = meta["id"], meta.get("name", "")
            else:
                folder_name = archive.safe_name(serializer.validated_data["create_name"], 100, "Circles backup")
                folder_id = client.create_folder(folder_name)
        except google_oauth.TokenRevoked:
            connection.mark_problem(DriveConnectionStatus.REAUTH_REQUIRED)
            return _error("reauth_required", status.HTTP_400_BAD_REQUEST)
        except (DriveNotFound, DriveError, google_oauth.DriveAuthError):
            return _error("folder_not_usable", status.HTTP_400_BAD_REQUEST)

        if folder_id != connection.folder_id:
            connection.forget_backup()
        connection.folder_id = folder_id
        connection.folder_name = folder_name
        connection.status = DriveConnectionStatus.ACTIVE
        connection.last_error = ""
        connection.save()
        tasks.start_backup(circle_id, full=True)
        _audit("circle.drive_backup.folder", request.user, circle_id)
        return Response(drive_payload(circle_id, request.user))


class CircleDrivePickerTokenView(APIView):
    authentication_classes = [JWTAuthentication]

    @extend_schema(
        summary="Access token for the Google folder picker",
        description="A short-lived Google access token for the Picker in the browser. Only the admin who "
        "connected Drive gets one: it is their Google account.",
        request=None,
        responses={200: OpenApiResponse(response=OpenApiTypes.OBJECT, description="`{access_token}`")},
    )
    def post(self, request, circle_id):
        require_backup_admin(request.user, circle_id)
        connection = _connection_or_404(circle_id)
        if connection.connected_by_id != request.user.pk:
            raise PermissionDenied("Only the admin who connected Google Drive can pick its folder.")
        try:
            token = DriveClient(connection.refresh_token or "").access_token()
        except google_oauth.TokenRevoked:
            connection.mark_problem(DriveConnectionStatus.REAUTH_REQUIRED)
            return _error("reauth_required", status.HTTP_400_BAD_REQUEST)
        except google_oauth.DriveAuthError:
            return _error("google_unreachable", status.HTTP_502_BAD_GATEWAY)
        return Response({"access_token": token})


class CircleDriveSyncView(APIView):
    authentication_classes = [JWTAuthentication]

    @extend_schema(
        summary="Back up to Google Drive now",
        description="Queues a run for posts changed since the last one (a full one if there was none).",
        request=None,
        responses={
            202: OpenApiResponse(response=OpenApiTypes.OBJECT, description="`{queued: true}`"),
            400: OpenApiResponse(description="`backups.not_active`"),
            409: OpenApiResponse(description="`backups.run_in_progress`"),
        },
    )
    @method_decorator(ratelimit(key="user", rate=SYNC_RATE, method="POST", block=False))
    def post(self, request, circle_id):
        if getattr(request, "limited", False):
            return rate_limit_response("errors.rate_limit_later")
        require_backup_admin(request.user, circle_id)
        connection = _connection_or_404(circle_id)
        if connection.status != DriveConnectionStatus.ACTIVE:
            return _error("not_active", status.HTTP_400_BAD_REQUEST)
        if not tasks.start_backup(circle_id):
            return _error("run_in_progress", status.HTTP_409_CONFLICT)
        return Response({"queued": True}, status=status.HTTP_202_ACCEPTED)


def export_payload(item: CircleExport) -> dict:
    return {
        "id": str(item.id),
        "status": item.status,
        "error": item.error,
        "post_count": item.post_count,
        "file_size": item.file_size,
        "created_at": item.created_at,
        "finished_at": item.finished_at,
        "expires_at": item.expires_at,
    }


def import_payload(item: CircleImport) -> dict:
    return {
        "id": str(item.id),
        "status": item.status,
        "error": item.error,
        "original_filename": item.original_filename,
        "counts": item.counts,
        "created_at": item.created_at,
        "finished_at": item.finished_at,
    }


class CircleExportListView(APIView):
    authentication_classes = [JWTAuthentication]

    @extend_schema(summary="Recent exports of the circle", responses={200: OpenApiResponse(OpenApiTypes.OBJECT)})
    def get(self, request, circle_id):
        require_backup_admin(request.user, circle_id)
        exports = CircleExport.objects.filter(circle_id=circle_id)[:5]
        return Response({"results": [export_payload(item) for item in exports]})

    @extend_schema(
        summary="Export the circle",
        description="Makes a zip of every post, photo, video and comment in the backup format, in the "
        "background. It can be downloaded for a few days.",
        request=None,
        responses={
            202: OpenApiResponse(OpenApiTypes.OBJECT, description="The new export"),
            409: OpenApiResponse(description="`backups.export_in_progress`"),
        },
    )
    @method_decorator(ratelimit(key="user", rate=EXPORT_RATE, method="POST", block=False))
    def post(self, request, circle_id):
        if getattr(request, "limited", False):
            return rate_limit_response("errors.rate_limit_later")
        require_backup_admin(request.user, circle_id)
        try:
            # The database allows one export in progress per circle.
            with transaction.atomic():
                item = CircleExport.objects.create(circle_id=circle_id, requested_by=request.user)
        except IntegrityError:
            return _error("export_in_progress", status.HTTP_409_CONFLICT)
        tasks.build_export.delay(str(item.id))
        item.refresh_from_db()
        _audit("circle.export.create", request.user, circle_id)
        return Response(export_payload(item), status=status.HTTP_202_ACCEPTED)


class CircleExportDownloadView(APIView):
    authentication_classes = [JWTAuthentication]

    @extend_schema(
        summary="Download link for an export",
        responses={200: OpenApiResponse(OpenApiTypes.OBJECT, description="`{url}`, valid for an hour")},
    )
    def get(self, request, circle_id, export_id):
        require_backup_admin(request.user, circle_id)
        item = CircleExport.objects.select_related("circle").filter(pk=export_id, circle_id=circle_id).first()
        if item is None or item.status != JobStatus.READY or not item.storage_key:
            raise Http404
        url = media_io.download_url(item.storage_key, export.download_name(item))
        if not url:
            raise Http404
        _audit("circle.export.download", request.user, circle_id)
        return Response({"url": url})


class CircleImportListView(APIView):
    authentication_classes = [JWTAuthentication]
    parser_classes = [MultiPartParser]

    @extend_schema(summary="Recent imports into the circle", responses={200: OpenApiResponse(OpenApiTypes.OBJECT)})
    def get(self, request, circle_id):
        require_backup_admin(request.user, circle_id)
        imports = CircleImport.objects.filter(circle_id=circle_id)[:5]
        return Response({"results": [import_payload(item) for item in imports]})

    @extend_schema(
        summary="Import an export zip into the circle",
        description="Multipart field `file`: a zip made by Export (from this circle or another). Posts already "
        "imported from the same circle are skipped. Runs in the background.",
        request={"multipart/form-data": OpenApiTypes.OBJECT},
        responses={
            202: OpenApiResponse(OpenApiTypes.OBJECT, description="The new import"),
            400: OpenApiResponse(description="`backups.file_required` or `backups.not_a_zip`"),
            409: OpenApiResponse(description="`backups.import_in_progress`"),
            413: OpenApiResponse(description="`backups.file_too_large`"),
        },
    )
    @method_decorator(ratelimit(key="user", rate=IMPORT_RATE, method="POST", block=False))
    def post(self, request, circle_id):
        if getattr(request, "limited", False):
            return rate_limit_response("errors.rate_limit_later")
        require_backup_admin(request.user, circle_id)
        upload = request.FILES.get("file")
        if upload is None:
            return _error("file_required", status.HTTP_400_BAD_REQUEST)
        if upload.size > settings.CIRCLE_IMPORT_MAX_BYTES:
            return _error("file_too_large", status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
        if not upload.name.lower().endswith(".zip"):
            return _error("not_a_zip", status.HTTP_400_BAD_REQUEST)
        if CircleImport.objects.filter(circle_id=circle_id, status__in=ACTIVE_JOB_STATUSES).exists():
            return _error("import_in_progress", status.HTTP_409_CONFLICT)

        # Park it where the worker can read it (the web container's own temp dir isn't shared).
        path = os.path.join(media_io.temp_dir(), f"import-{uuid.uuid4().hex}.zip")
        try:
            temporary = getattr(upload, "temporary_file_path", None)
            if temporary:
                shutil.move(temporary(), path)
            else:
                with open(path, "wb") as target:
                    for chunk in upload.chunks():
                        target.write(chunk)
            # The database allows one import in progress per circle; the check above
            # only spares a second upload the copy.
            with transaction.atomic():
                item = CircleImport.objects.create(
                    circle_id=circle_id,
                    requested_by=request.user,
                    original_filename=upload.name[:255],
                    temp_path=path,
                )
        except IntegrityError:
            _remove_quietly(path)
            return _error("import_in_progress", status.HTTP_409_CONFLICT)
        except BaseException:
            _remove_quietly(path)
            raise
        tasks.run_import.delay(str(item.id))
        item.refresh_from_db()
        _audit("circle.import.create", request.user, circle_id)
        return Response(import_payload(item), status=status.HTTP_202_ACCEPTED)
