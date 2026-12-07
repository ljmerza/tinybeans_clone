"""Background work for circle backups, all on the ``backups`` queue.

The default 30s/40s Celery limits are far too short for Drive uploads and
zips; each task here sets its own.
"""

from __future__ import annotations

from celery import shared_task
from celery.exceptions import MaxRetriesExceededError
from celery.utils.log import get_task_logger
from django.conf import settings

from mysite import project_logging

from . import export, importer, jobs, sync
from .models import CircleDriveConnection, CircleExport, CircleImport, DriveConnectionStatus

logger = get_task_logger(__name__)

# Long enough for one budget plus the slowest single video upload.
RUN_SOFT_LIMIT = settings.DRIVE_BACKUP_RUN_BUDGET_SECONDS + 45 * 60
RETRY_DELAYS = [60, 5 * 60, 15 * 60, 30 * 60, 60 * 60]


@shared_task(bind=True, soft_time_limit=RUN_SOFT_LIMIT, time_limit=RUN_SOFT_LIMIT + 300, max_retries=len(RETRY_DELAYS))
def backup_circle(self, run_id: int):
    """Work on a Drive backup run for one budget, then queue the rest. Drive hiccups retry with backoff."""
    with project_logging.log_context(task="backups.backup_circle", run_id=run_id):
        try:
            more = sync.continue_run(run_id)
        except sync.RetryLater as exc:
            try:
                raise self.retry(countdown=RETRY_DELAYS[min(self.request.retries, len(RETRY_DELAYS) - 1)]) from exc
            except MaxRetriesExceededError:
                sync.give_up(run_id)
                return False
        if more:
            backup_circle.delay(run_id)
        return more


def start_backup(circle_id: int, full: bool = False) -> bool:
    """Queue a run for the circle unless one is going. ``True`` when one was queued."""
    run = sync.start_run(circle_id, full=full)
    if run is None:
        return False
    backup_circle.delay(run.pk)
    return True


@shared_task
def schedule_drive_backups(full: bool = False):
    """Run by beat: a backup run for every circle whose Drive backup is active."""
    started = 0
    circle_ids = CircleDriveConnection.objects.filter(status=DriveConnectionStatus.ACTIVE).values_list(
        "circle_id", flat=True
    )
    for circle_id in circle_ids:
        started += start_backup(circle_id, full=full)
    logger.info("Started %s Drive backup runs (full=%s)", started, full)
    return started


@shared_task(soft_time_limit=3 * 60 * 60, time_limit=3 * 60 * 60 + 300)
def build_export(export_id: str):
    with project_logging.log_context(task="backups.build_export", export_id=export_id):
        export.build(export_id)


@shared_task(soft_time_limit=3 * 60 * 60, time_limit=3 * 60 * 60 + 300)
def run_import(import_id: str):
    with project_logging.log_context(task="backups.run_import", import_id=import_id):
        importer.run(import_id)


@shared_task
def cleanup_expired_exports():
    """Nightly: delete expired export zips, and fail exports and imports whose worker died."""
    jobs.expire_stuck(CircleExport)
    jobs.expire_stuck(CircleImport)
    return export.cleanup_expired()
