"""The Google Drive backup endpoints: status, connect, folder, pause, back up now, disconnect."""

from __future__ import annotations

from django.conf import settings
from django.http import Http404
from django.utils.decorators import method_decorator
from django_ratelimit.decorators import ratelimit
from drf_spectacular.utils import OpenApiResponse, OpenApiTypes, extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.authentication import JWTAuthentication

from mysite.audit import log_circle_admin_action
from mysite.notification_utils import rate_limit_response

from .. import google_oauth, services, sync
from ..models import NEEDS_FOLDER_STATUSES, RECONNECT_STATUSES, CircleDriveConnection
from ..serializers import (
    DriveCallbackSerializer,
    DriveConnectSerializer,
    DriveFolderRenameSerializer,
    DriveFolderSerializer,
    DriveUpdateSerializer,
)
from ..services import BackupError
from .common import error, refusal, require_backup_admin

CONNECT_RATE = "10/h"
SYNC_RATE = "6/h"


def _picker_config() -> dict | None:
    if settings.GOOGLE_PICKER_API_KEY and settings.GOOGLE_CLOUD_PROJECT_NUMBER:
        return {"api_key": settings.GOOGLE_PICKER_API_KEY, "app_id": settings.GOOGLE_CLOUD_PROJECT_NUMBER}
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
        "needs_folder": connection.status in NEEDS_FOLDER_STATUSES,
        "needs_reconnect": connection.status in RECONNECT_STATUSES,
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
        paused = serializer.validated_data["paused"]
        try:
            services.set_paused(connection, paused)
        except BackupError as exc:
            return refusal(exc)
        log_circle_admin_action("circle.drive_backup.update", request.user, circle_id, paused=paused)
        return Response(drive_payload(circle_id, request.user))

    @extend_schema(
        summary="Disconnect Google Drive",
        description="Stops the backup (a run in progress stops before its next batch), asks Google to revoke the "
        "app's access and forgets the token. The files already in Drive stay there.",
        responses={204: None},
    )
    def delete(self, request, circle_id):
        require_backup_admin(request.user, circle_id)
        services.disconnect(_connection_or_404(circle_id))
        log_circle_admin_action("circle.drive_backup.disconnect", request.user, circle_id)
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
            return error(exc.code, status.HTTP_400_BAD_REQUEST)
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
            connection, same_account = services.connect(
                request.user,
                serializer.validated_data["code"],
                serializer.validated_data["state"],
                require_backup_admin,
            )
        except BackupError as exc:
            return refusal(exc)
        log_circle_admin_action(
            "circle.drive_backup.connect", request.user, connection.circle_id, same_account=same_account
        )
        return Response({"circle_id": connection.circle_id, "status": connection.status})


class CircleDriveFolderView(APIView):
    authentication_classes = [JWTAuthentication]

    @extend_schema(
        summary="Choose the Google Drive folder",
        description="Either `folder_id` (picked with the Google Picker) or `create_name` (a new folder in the "
        'top of the admin\'s Drive). Connecting already chose a "Circles backup" folder; this moves the '
        "backup. The circle's backup goes in a folder named after the circle inside it. "
        "Choosing a folder starts a full backup, replacing any run in progress.",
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
        try:
            services.choose_folder(
                connection, serializer.validated_data.get("folder_id"), serializer.validated_data.get("create_name")
            )
        except BackupError as exc:
            return refusal(exc)
        log_circle_admin_action("circle.drive_backup.folder", request.user, circle_id)
        return Response(drive_payload(circle_id, request.user))

    @extend_schema(
        summary="Rename the Google Drive folder",
        description="Renames the backup folder in Drive. It stays the same folder, so nothing is copied again.",
        request=DriveFolderRenameSerializer,
        responses={
            200: OpenApiResponse(response=OpenApiTypes.OBJECT, description="The status, as GET returns it"),
            400: OpenApiResponse(
                description="`backups.folder_required`, `backups.folder_not_usable`, `backups.reauth_required`"
            ),
        },
    )
    def patch(self, request, circle_id):
        require_backup_admin(request.user, circle_id)
        connection = _connection_or_404(circle_id)
        serializer = DriveFolderRenameSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            services.rename_folder(connection, serializer.validated_data["name"])
        except BackupError as exc:
            return refusal(exc)
        log_circle_admin_action("circle.drive_backup.rename_folder", request.user, circle_id)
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
        try:
            token = services.picker_token(_connection_or_404(circle_id), request.user)
        except BackupError as exc:
            return refusal(exc)
        return Response({"access_token": token})


class CircleDriveSyncView(APIView):
    authentication_classes = [JWTAuthentication]

    @extend_schema(
        summary="Back up to Google Drive now",
        description="Queues a run for posts changed since the last one (a full one if there was none lately).",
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
        try:
            services.back_up_now(_connection_or_404(circle_id))
        except BackupError as exc:
            return refusal(exc)
        return Response({"queued": True}, status=status.HTTP_202_ACCEPTED)
