"""The life of an export or import job: queued, running, then ready or failed.

Both models carry ``status``, ``error``, ``updated_at`` (last progress) and
``finished_at``, and the database allows one active job of each kind per
circle. So a job whose worker died must be failed, or it would block that
circle for good: ``expire_stuck`` does that once a job has shown no progress
for longer than its task may run.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.utils import timezone

from .models import ACTIVE_JOB_STATUSES, ErrorCode, JobStatus

logger = logging.getLogger(__name__)

# Longer than the export and import tasks' 3h hard limit.
STUCK_JOB_AFTER = timedelta(hours=4)


def claim(job) -> bool:
    """Mark a queued job running. ``False`` when it already finished (a duplicate delivery)."""
    if job.status not in ACTIVE_JOB_STATUSES:
        return False
    job.status = JobStatus.RUNNING
    job.save(update_fields=["status", "updated_at"])
    return True


def finish(job, error: str = "", **fields) -> None:
    """Mark a job ready, or failed with ``error``, saving ``fields`` along with it."""
    for name, value in fields.items():
        setattr(job, name, value)
    job.status = JobStatus.FAILED if error else JobStatus.READY
    job.error = error
    job.finished_at = timezone.now()
    job.save(update_fields=["status", "error", "finished_at", "updated_at", *fields])


def expire_stuck(model, circle_id: int | None = None) -> int:
    """Fail jobs with no progress for ``STUCK_JOB_AFTER``; returns how many."""
    stuck = model.objects.filter(status__in=ACTIVE_JOB_STATUSES, updated_at__lt=timezone.now() - STUCK_JOB_AFTER)
    if circle_id is not None:
        stuck = stuck.filter(circle_id=circle_id)
    now = timezone.now()
    count = stuck.update(status=JobStatus.FAILED, error=ErrorCode.STALE, finished_at=now, updated_at=now)
    if count:
        logger.warning("Failed %s stuck %s job(s)", count, model._meta.verbose_name)
    return count


def enqueue(job, task) -> bool:
    """Queue ``task`` for the job; when the queue can't be reached, fail the job so it doesn't block."""
    try:
        task.delay(str(job.pk))
    except Exception:
        logger.exception("Could not queue %s %s", job._meta.verbose_name, job.pk)
        finish(job, ErrorCode.QUEUE_UNAVAILABLE)
        return False
    return True
