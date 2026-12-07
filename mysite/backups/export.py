"""Build a circle's export zip: the backup format (see ``archive``) inside one top folder named after the circle."""

from __future__ import annotations

import logging
import os
import zipfile
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from mysite.keeps.models import Keep

from . import archive, media_io
from .models import CircleExport, JobStatus

logger = logging.getLogger(__name__)

ZIP_MIME = "application/zip"


def storage_key_for(export: CircleExport) -> str:
    return f"backups/exports/{export.circle_id}/{export.id}.zip"


def download_name(export: CircleExport) -> str:
    created = timezone.localtime(export.created_at)
    return f"{archive.safe_name(export.circle.name, 60, 'circle')} {created:%Y-%m-%d}.zip"


def write_zip(circle, path: str) -> tuple[int, int]:
    """Write the circle's backup to a zip at ``path``. Returns (posts, media files missing from storage)."""
    top = archive.safe_name(circle.name, 100, "Circle")
    posts = missing = 0
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as bundle:
        bundle.writestr(f"{top}/{archive.CIRCLE_FILE}", archive.dumps(archive.circle_document(circle)))
        keeps = archive.keeps_with_everything(Keep.objects.filter(circle=circle).order_by("created_at", "id"))
        for keep in keeps.iterator(chunk_size=50):
            year, folder = archive.post_year_and_folder(keep)
            base = f"{top}/{year}/{folder}"
            media_files = list(keep.media_files.all())
            names = archive.media_file_names(media_files)
            for media in media_files:
                with media_io.temp_path() as media_path:
                    try:
                        media_io.download_to_path(media.storage_key_original, media_path)
                    except FileNotFoundError:
                        logger.warning("Export of circle %s: media %s missing from storage", circle.id, media.id)
                        missing += 1
                        continue
                    # Photos and videos are already compressed.
                    bundle.write(media_path, f"{base}/{names[media.id]}", compress_type=zipfile.ZIP_STORED)
            bundle.writestr(f"{base}/{archive.POST_FILE}", archive.dumps(archive.post_document(keep, names)))
            posts += 1
    return posts, missing


def build(export_id) -> None:
    """Make the zip, store it, and mark the export ready (or failed)."""
    export = CircleExport.objects.select_related("circle").get(pk=export_id)
    if export.status not in (JobStatus.PENDING, JobStatus.RUNNING):
        return
    export.status = JobStatus.RUNNING
    export.save(update_fields=["status"])
    try:
        with media_io.temp_path(".zip") as path:
            posts, _missing = write_zip(export.circle, path)
            key = storage_key_for(export)
            media_io.upload_path(path, key, ZIP_MIME)
            export.file_size = os.path.getsize(path)
    except Exception:
        logger.exception("Export %s of circle %s failed", export.pk, export.circle_id)
        export.status = JobStatus.FAILED
        export.error = "export_failed"
        export.finished_at = timezone.now()
        export.save(update_fields=["status", "error", "finished_at"])
        return
    export.storage_key = key
    export.post_count = posts
    export.status = JobStatus.READY
    export.finished_at = timezone.now()
    export.expires_at = export.finished_at + timedelta(days=settings.CIRCLE_EXPORT_TTL_DAYS)
    export.save(update_fields=["storage_key", "post_count", "file_size", "status", "finished_at", "expires_at"])


def cleanup_expired() -> int:
    """Delete export zips past their expiry from storage; returns how many."""
    expired = CircleExport.objects.filter(status=JobStatus.READY, expires_at__lte=timezone.now())
    count = 0
    for export in expired:
        if export.storage_key:
            media_io.delete(export.storage_key)
        export.status = JobStatus.EXPIRED
        export.storage_key = ""
        export.save(update_fields=["status", "storage_key"])
        count += 1
    return count
