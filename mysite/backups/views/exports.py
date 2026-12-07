"""Export zips of a circle, and imports of them (switched off for now: ``CIRCLE_IMPORT_ENABLED``)."""

from __future__ import annotations

from django.http import Http404
from django.utils.decorators import method_decorator
from django_ratelimit.decorators import ratelimit
from drf_spectacular.utils import OpenApiResponse, OpenApiTypes, extend_schema
from rest_framework import status
from rest_framework.parsers import MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.authentication import JWTAuthentication

from mysite.audit import log_circle_admin_action
from mysite.notification_utils import rate_limit_response

from .. import export, jobs, media_io, services
from ..models import CircleExport, CircleImport, JobStatus
from ..services import BackupError
from .common import refusal, require_backup_admin

EXPORT_RATE = "3/h"
IMPORT_RATE = "3/h"
RECENT_JOBS = 5


def job_payload(item, **extra) -> dict:
    """An export or import as the cards show it."""
    return {
        "id": str(item.id),
        "status": item.status,
        "error": item.error,
        "created_at": item.created_at,
        "finished_at": item.finished_at,
        **extra,
    }


def export_payload(item: CircleExport) -> dict:
    return job_payload(item, post_count=item.post_count, file_size=item.file_size, expires_at=item.expires_at)


def import_payload(item: CircleImport) -> dict:
    return job_payload(item, original_filename=item.original_filename, counts=item.counts)


class CircleExportListView(APIView):
    authentication_classes = [JWTAuthentication]

    @extend_schema(summary="Recent exports of the circle", responses={200: OpenApiResponse(OpenApiTypes.OBJECT)})
    def get(self, request, circle_id):
        require_backup_admin(request.user, circle_id)
        jobs.expire_stuck(CircleExport, circle_id)
        exports = CircleExport.objects.filter(circle_id=circle_id)[:RECENT_JOBS]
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
            item = services.start_export(circle_id, request.user)
        except BackupError as exc:
            return refusal(exc)
        log_circle_admin_action("circle.export.create", request.user, circle_id)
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
        log_circle_admin_action("circle.export.download", request.user, circle_id)
        return Response({"url": url})


class CircleImportListView(APIView):
    authentication_classes = [JWTAuthentication]
    parser_classes = [MultiPartParser]

    @extend_schema(
        summary="Recent imports into the circle",
        description="`enabled: false` (and no imports) while import is switched off.",
        responses={200: OpenApiResponse(OpenApiTypes.OBJECT)},
    )
    def get(self, request, circle_id):
        require_backup_admin(request.user, circle_id)
        if not services.import_enabled():
            return Response({"enabled": False, "results": []})
        jobs.expire_stuck(CircleImport, circle_id)
        imports = CircleImport.objects.filter(circle_id=circle_id)[:RECENT_JOBS]
        return Response({"enabled": True, "results": [import_payload(item) for item in imports]})

    @extend_schema(
        summary="Import an export zip into the circle",
        description="Multipart field `file`: a zip made by Export. Posts already imported from the same circle, "
        "or still in this one, are skipped. Runs in the background. 404 while import is switched off.",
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
        if not services.import_enabled():
            raise Http404
        try:
            item = services.start_import(circle_id, request.user, request.FILES.get("file"))
        except BackupError as exc:
            return refusal(exc)
        log_circle_admin_action("circle.import.create", request.user, circle_id)
        return Response(import_payload(item), status=status.HTTP_202_ACCEPTED)
