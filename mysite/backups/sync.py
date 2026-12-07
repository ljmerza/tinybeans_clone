"""Copy a circle into its Google Drive folder, and keep the copy current.

A run walks the circle's posts oldest first. For each post it makes sure the
post's folder exists (renaming or moving it when the title or date changed),
uploads any photo or video not uploaded yet, and rewrites ``post.json`` when
its text, comments, reactions or tags changed. ``DriveBackupItem`` remembers
what is already in Drive, so a run only sends what is new.

* The first run after a folder is chosen, and the nightly run, are *full*:
  every post is checked. That also catches removed comments, reactions and
  people tags, changed reactions and edited photo captions, which leave no
  timestamp behind. A circle with no full run in ``FULL_RUN_EVERY`` gets one
  from the next scheduled run, so a skipped nightly run is made up.
* The 15-minute runs are *incremental*: only posts edited, given new or
  edited comments, new reactions, new people tags or new media since the last
  run started. The journal importer
  writes posts without going through the API, so this scan (not a hook in the
  views) is what picks them up.
* Deleting a post or a photo in Circles leaves its backup in Drive.

A run works for ``DRIVE_BACKUP_RUN_BUDGET_SECONDS`` and then asks its task to
queue a continuation, which starts after the last post it finished. Between
batches it checks it is still wanted: pausing, disconnecting or a new folder
stops it there.
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from enum import StrEnum

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from mysite.albums.views import is_circle_admin
from mysite.keeps.models import Keep

from . import archive, media_io
from .drive import DriveClient, DriveError, DriveFull, DriveNotFound, DriveRateLimited, DriveUnavailable
from .google_oauth import DriveAuthError, TokenRevoked
from .models import (
    CircleDriveConnection,
    DriveBackupItem,
    DriveBackupRun,
    DriveConnectionStatus,
    DriveItemKind,
    ErrorCode,
    RunStatus,
)

logger = logging.getLogger(__name__)

# Incremental runs look this far before the previous run's start, so a post
# saved while that run was reading the database isn't missed.
SINCE_OVERLAP = timedelta(minutes=5)
# A running run with no progress for this long died with its worker. Longer
# than all the retry backoffs together, so a run waiting out Google isn't cut.
STALE_RUN_AFTER = timedelta(hours=6)
# A scheduled run becomes a full one when the last full run finished longer ago than this.
FULL_RUN_EVERY = timedelta(hours=23)
BATCH_SIZE = 50
APP_PROPERTY = "circlesBackup"


class RetryLater(Exception):
    """Drive is rate limiting or unreachable; the run keeps its place and its task tries again."""


class Outcome(StrEnum):
    """What backing up one post did; also the run's ``counts`` keys."""

    UPLOADED = "uploaded"
    UPDATED = "updated"
    SKIPPED = "skipped"
    FAILED = "failed"


def _lock_key(circle_id: int) -> str:
    return f"backups:drive-run:{circle_id}"


def running_run(circle_id: int) -> DriveBackupRun | None:
    run = DriveBackupRun.objects.filter(circle_id=circle_id, status=RunStatus.RUNNING).first()
    if run and run.updated_at < timezone.now() - STALE_RUN_AFTER:
        _finish(run, RunStatus.FAILED, ErrorCode.STALE)
        return None
    return run


def start_run(circle_id: int, full: bool = False) -> DriveBackupRun | None:
    """A new run for the circle, or ``None`` when one is already going.

    An incremental run becomes a full one when there was no full run in
    ``FULL_RUN_EVERY``. The database allows one running run per circle, so
    two callers racing here get one run between them.
    """
    if running_run(circle_id):
        return None
    since = None
    if not full:
        succeeded = DriveBackupRun.objects.filter(circle_id=circle_id, status=RunStatus.SUCCESS)
        previous = succeeded.order_by("-started_at").first()
        recent_full = succeeded.filter(full=True, finished_at__gte=timezone.now() - FULL_RUN_EVERY).exists()
        if previous is None or not recent_full:
            full = True
        else:
            since = previous.started_at - SINCE_OVERLAP
    try:
        with transaction.atomic():
            return DriveBackupRun.objects.create(circle_id=circle_id, full=full, since=since)
    except IntegrityError:
        return None


def _finish(run: DriveBackupRun, status: str, error: str = "") -> None:
    run.status = status
    run.error = error
    run.finished_at = timezone.now()
    run.save(update_fields=["status", "error", "finished_at", "counts", "updated_at"])


def stop_running_run(circle_id: int, error: str) -> None:
    """Close the circle's running run, if any; its worker notices before its next batch."""
    DriveBackupRun.objects.filter(circle_id=circle_id, status=RunStatus.RUNNING).update(
        status=RunStatus.FAILED, error=error, finished_at=timezone.now(), updated_at=timezone.now()
    )


def backed_up_posts(circle_id: int) -> int:
    """How many of the circle's current posts are in Drive (Drive also keeps deleted ones)."""
    keys = set(
        DriveBackupItem.objects.filter(circle_id=circle_id, kind=DriveItemKind.POST_JSON).values_list("key", flat=True)
    )
    return sum(
        1 for keep_id in Keep.objects.filter(circle_id=circle_id).values_list("id", flat=True) if str(keep_id) in keys
    )


def candidate_keeps(run: DriveBackupRun):
    """The run's posts after its cursor, oldest first."""
    keeps = Keep.objects.filter(circle_id=run.circle_id)
    if not run.full and run.since:
        since = run.since
        keeps = keeps.filter(
            Q(updated_at__gte=since)
            | Q(created_at__gte=since)
            | Q(comments__updated_at__gte=since)
            | Q(reactions__created_at__gte=since)
            | Q(person_tags__added_at__gte=since)
            | Q(media_files__created_at__gte=since)
        ).distinct()
    if run.cursor_created_at:
        keeps = keeps.filter(
            Q(created_at__gt=run.cursor_created_at) | Q(created_at=run.cursor_created_at, id__gt=run.cursor_keep_id)
        )
    return keeps.order_by("created_at", "id")


class CircleBackup:
    """One invocation of a run: holds the Drive client and the circle's root folder."""

    def __init__(self, connection: CircleDriveConnection, run: DriveBackupRun, client: DriveClient | None = None):
        self.connection = connection
        self.run = run
        self.circle_id = connection.circle_id
        self.client = client or DriveClient(connection.refresh_token or "")
        self.counts = {"posts": 0, **{outcome.value: 0 for outcome in Outcome}, **(run.counts or {})}

    # -- items --------------------------------------------------------------

    def _item(self, kind: str, key) -> DriveBackupItem | None:
        return DriveBackupItem.objects.filter(circle_id=self.circle_id, kind=kind, key=str(key)).first()

    def _remember(self, kind: str, key, file_id: str, name: str, parent_id: str, content_hash: str = ""):
        DriveBackupItem.objects.update_or_create(
            circle_id=self.circle_id,
            kind=kind,
            key=str(key),
            defaults={"drive_file_id": file_id, "name": name, "parent_id": parent_id, "content_hash": content_hash},
        )

    def _forget(self, kind: str, key) -> None:
        DriveBackupItem.objects.filter(circle_id=self.circle_id, kind=kind, key=str(key)).delete()

    def _app_properties(self, kind: str, key) -> dict:
        return {APP_PROPERTY: f"{self.circle_id}:{kind}:{key}"}

    # -- folders ------------------------------------------------------------

    def ensure_root(self) -> str:
        """The circle's folder inside the chosen folder, made (again) when missing.

        When it has to be made again, everything remembered is dropped and the
        run starts over as a full one, so the new folder gets every post, even
        those the run had already passed.
        """
        connection = self.connection
        if connection.root_folder_id:
            try:
                meta = self.client.get(connection.root_folder_id)
                if not meta.get("trashed"):
                    return connection.root_folder_id
            except DriveNotFound:
                pass
        try:
            self.client.folder_usable(connection.folder_id)
        except DriveNotFound as exc:
            raise FolderMissing() from exc
        name = archive.safe_name(connection.circle.name, 100, "Circle")
        root_id = self.client.find_child(connection.folder_id, name, folder=True) or self.client.create_folder(
            name, connection.folder_id, self._app_properties("root", self.circle_id)
        )
        DriveBackupItem.objects.filter(circle_id=self.circle_id).delete()
        connection.root_folder_id = root_id
        connection.save(update_fields=["root_folder_id", "updated_at"])
        self.run.full = True
        self.run.cursor_created_at = None
        self.run.cursor_keep_id = None
        self.run.save(update_fields=["full", "cursor_created_at", "cursor_keep_id", "updated_at"])
        return root_id

    def ensure_folder(self, kind: str, key, name: str, parent_id: str) -> str:
        """A remembered folder, moved or renamed to match, or a new one."""
        item = self._item(kind, key)
        if item:
            if item.name != name or item.parent_id != parent_id:
                self.client.update_metadata(
                    item.drive_file_id,
                    name=name if item.name != name else None,
                    add_parent=parent_id if item.parent_id != parent_id else None,
                    remove_parent=item.parent_id if item.parent_id != parent_id else None,
                )
                self._remember(kind, key, item.drive_file_id, name, parent_id)
            return item.drive_file_id
        file_id = self.client.create_folder(name, parent_id, self._app_properties(kind, key))
        self._remember(kind, key, file_id, name, parent_id)
        return file_id

    # -- files --------------------------------------------------------------

    def put_json(self, kind: str, key, name: str, parent_id: str, document: dict) -> bool:
        """Write a JSON file when it changed; ``True`` when something was sent."""
        data = archive.dumps(document)
        digest = archive.content_hash(data)
        item = self._item(kind, key)
        if item and item.content_hash == digest and item.parent_id == parent_id:
            return False
        if item and item.parent_id == parent_id:
            try:
                self.client.replace_bytes(item.drive_file_id, data, archive.JSON_MIME)
                self._remember(kind, key, item.drive_file_id, name, parent_id, digest)
                return True
            except DriveNotFound:
                pass
        file_id = self.client.upload_bytes(name, parent_id, data, archive.JSON_MIME, self._app_properties(kind, key))
        self._remember(kind, key, file_id, name, parent_id, digest)
        return True

    def put_media(self, media, name: str, parent_id: str) -> bool:
        """Upload a photo or video once; ``True`` when it was uploaded now."""
        item = self._item(DriveItemKind.MEDIA, media.id)
        if item and item.parent_id == parent_id:
            return False
        suffix = "." + name.rsplit(".", 1)[1] if "." in name else ""
        with media_io.temp_path(suffix) as path:
            media_io.download_to_path(media.storage_key_original, path)
            file_id = self.client.upload_file(
                name,
                parent_id,
                path,
                media.content_type or "application/octet-stream",
                self._app_properties(DriveItemKind.MEDIA, media.id),
            )
        self._remember(DriveItemKind.MEDIA, media.id, file_id, name, parent_id)
        return True

    # -- posts --------------------------------------------------------------

    def _media_names(self, media_files, post_folder_id: str) -> dict[int, str]:
        """File names for the post's media: what is already in Drive keeps its name.

        Names number the files in order, so removing a photo would otherwise
        shift the names of the ones after it while their Drive files keep the
        old ones, and post.json would point at the wrong files.
        """
        names = archive.media_file_names(media_files)
        existing = {
            int(item.key): item.name
            for item in DriveBackupItem.objects.filter(
                circle_id=self.circle_id,
                kind=DriveItemKind.MEDIA,
                parent_id=post_folder_id,
                key__in=[str(m.id) for m in media_files],
            )
        }
        used = {name.lower() for name in existing.values()}
        for media in media_files:
            if media.id in existing:
                names[media.id] = existing[media.id]
                continue
            name = names[media.id]
            if name.lower() in used:
                stem, dot, ext = name.rpartition(".")
                name = f"{stem} ({media.id}).{ext}" if dot else f"{name} ({media.id})"
                names[media.id] = name
            used.add(name.lower())
        return names

    def backup_keep(self, keep: Keep, root_id: str) -> Outcome:
        """Bring one post's folder up to date."""
        year, folder_name = archive.post_year_and_folder(keep)
        year_id = self.ensure_folder(DriveItemKind.FOLDER, f"year:{year}", year, root_id)
        post_id = self.ensure_folder(DriveItemKind.POST_FOLDER, keep.id, folder_name, year_id)

        media_files = list(keep.media_files.all())
        names = self._media_names(media_files, post_id)
        uploaded = 0
        for media in media_files:
            try:
                uploaded += self.put_media(media, names[media.id], post_id)
            except FileNotFoundError:
                # Missing from storage: there is nothing to back up; post.json still lists it.
                logger.warning("Media %s of keep %s missing from storage", media.id, keep.id)
                self.counts[Outcome.FAILED] += 1
        changed = self.put_json(
            DriveItemKind.POST_JSON, keep.id, archive.POST_FILE, post_id, archive.post_document(keep, names)
        )
        if uploaded:
            return Outcome.UPLOADED
        return Outcome.UPDATED if changed else Outcome.SKIPPED

    def forget_keep(self, keep: Keep, year: str) -> None:
        """Drop what is remembered about a post (and its year folder) whose Drive folder vanished."""
        self._forget(DriveItemKind.POST_FOLDER, keep.id)
        self._forget(DriveItemKind.POST_JSON, keep.id)
        self._forget(DriveItemKind.FOLDER, f"year:{year}")
        DriveBackupItem.objects.filter(
            circle_id=self.circle_id, kind=DriveItemKind.MEDIA, key__in=[str(m.id) for m in keep.media_files.all()]
        ).delete()

    def backup_keep_with_repair(self, keep: Keep, root_id: str) -> Outcome:
        """``backup_keep``, once more from scratch when someone deleted its folder in Drive."""
        try:
            return self.backup_keep(keep, root_id)
        except DriveNotFound:
            year, _ = archive.post_year_and_folder(keep)
            self.forget_keep(keep, year)
            return self.backup_keep(keep, root_id)

    def write_circle_file(self, root_id: str) -> None:
        self.put_json(
            DriveItemKind.CIRCLE_JSON,
            "circle",
            archive.CIRCLE_FILE,
            root_id,
            archive.circle_document(self.connection.circle),
        )

    def still_wanted(self) -> bool:
        """Whether the run is still the circle's running run and its backup still active."""
        return (
            DriveBackupRun.objects.filter(pk=self.run.pk, status=RunStatus.RUNNING).exists()
            and CircleDriveConnection.objects.filter(
                circle_id=self.circle_id, status=DriveConnectionStatus.ACTIVE
            ).exists()
        )

    def step(self, deadline: float) -> bool:
        """Work until done or past ``deadline``. ``True`` when posts are left for a continuation.

        Raises ``NoLongerWanted`` when an admin paused, disconnected or chose a
        new folder meanwhile.
        """
        root_id = self.ensure_root()
        self.write_circle_file(root_id)
        while True:
            if not self.still_wanted():
                raise NoLongerWanted()
            batch = list(archive.keeps_with_everything(candidate_keeps(self.run))[:BATCH_SIZE])
            if not batch:
                return False
            for keep in batch:
                try:
                    outcome = self.backup_keep_with_repair(keep, root_id)
                except (DriveRateLimited, DriveUnavailable, DriveFull, DriveAuthError, FolderMissing):
                    raise
                except DriveNotFound as exc:
                    # Still not found after a repair: the backup folder itself went away.
                    raise FolderMissing() from exc
                except DriveError:
                    logger.exception("Drive backup of keep %s failed", keep.id)
                    outcome = Outcome.FAILED
                self.counts["posts"] += 1
                self.counts[outcome] += 1
                self.run.cursor_created_at = keep.created_at
                self.run.cursor_keep_id = keep.id
                self.run.counts = self.counts
                self.run.save(update_fields=["cursor_created_at", "cursor_keep_id", "counts", "updated_at"])
                if time.monotonic() >= deadline:
                    return True


class FolderMissing(Exception):
    """The chosen folder is gone, in the trash, or no longer reachable."""


class NoLongerWanted(Exception):
    """The run was closed, or the backup paused or disconnected, while it worked."""


# Errors that stop the backup until an admin acts, and the status each one leaves.
STOPPING_ERRORS = {
    TokenRevoked: DriveConnectionStatus.REAUTH_REQUIRED,
    DriveFull: DriveConnectionStatus.DRIVE_FULL,
    FolderMissing: DriveConnectionStatus.FOLDER_MISSING,
}


def continue_run(run_id: int, client: DriveClient | None = None) -> bool:
    """Do one budget's worth of a run. ``True`` when it should be continued.

    Raises ``RetryLater`` when Drive asks to slow down or can't be reached;
    the run keeps its place.
    """
    run = DriveBackupRun.objects.select_related("circle").get(pk=run_id)
    if run.status != RunStatus.RUNNING:
        return False
    connection = CircleDriveConnection.objects.select_related("circle").filter(circle_id=run.circle_id).first()
    if connection is None or connection.status != DriveConnectionStatus.ACTIVE:
        _finish(run, RunStatus.FAILED, ErrorCode.NOT_ACTIVE)
        return False
    if connection.connected_by_id is None or not is_circle_admin(connection.connected_by, run.circle_id):
        _finish(run, RunStatus.FAILED, DriveConnectionStatus.CONNECTOR_NOT_ADMIN)
        connection.mark_problem(DriveConnectionStatus.CONNECTOR_NOT_ADMIN)
        return False

    budget = settings.DRIVE_BACKUP_RUN_BUDGET_SECONDS
    if not cache.add(_lock_key(run.circle_id), run.pk, budget + 600):
        # Another worker is on this circle right now; try again shortly.
        raise RetryLater()
    backup = CircleBackup(connection, run, client)
    try:
        more = backup.step(time.monotonic() + budget)
    except tuple(STOPPING_ERRORS) as exc:
        problem = next(status for error, status in STOPPING_ERRORS.items() if isinstance(exc, error))
        _finish(run, RunStatus.FAILED, problem)
        connection.mark_problem(problem)
        return False
    except NoLongerWanted:
        _stop_unwanted(run, backup.counts)
        return False
    except (DriveRateLimited, DriveUnavailable) as exc:
        run.counts = backup.counts
        run.save(update_fields=["counts", "updated_at"])
        raise RetryLater() from exc
    except DriveAuthError as exc:
        # Google's token endpoint failed for another reason: try again later.
        raise RetryLater() from exc
    finally:
        cache.delete(_lock_key(run.circle_id))

    if more:
        return True
    _finish(run, RunStatus.SUCCESS)
    # A queryset update: an admin may have disconnected since the last batch.
    CircleDriveConnection.objects.filter(circle_id=run.circle_id).update(
        last_run_at=run.finished_at,
        last_success_at=run.finished_at,
        last_error=ErrorCode.PARTIAL if backup.counts.get(Outcome.FAILED) else "",
        backed_up_posts=backed_up_posts(run.circle_id),
        updated_at=run.finished_at,
    )
    return False


def _stop_unwanted(run: DriveBackupRun, counts: dict) -> None:
    """End a run an admin stopped; after a disconnect, drop what it remembered meanwhile."""
    DriveBackupRun.objects.filter(pk=run.pk, status=RunStatus.RUNNING).update(
        status=RunStatus.FAILED, error=ErrorCode.NOT_ACTIVE, finished_at=timezone.now(), updated_at=timezone.now()
    )
    DriveBackupRun.objects.filter(pk=run.pk).update(counts=counts)
    if not CircleDriveConnection.objects.filter(circle_id=run.circle_id).exists():
        DriveBackupItem.objects.filter(circle_id=run.circle_id).delete()


def give_up(run_id: int) -> None:
    """Close a run whose retries ran out, and say so on the connection."""
    run = DriveBackupRun.objects.filter(pk=run_id, status=RunStatus.RUNNING).first()
    if run is None:
        return
    _finish(run, RunStatus.FAILED, ErrorCode.RETRIES_EXHAUSTED)
    CircleDriveConnection.objects.filter(circle_id=run.circle_id).update(
        last_error=ErrorCode.RETRIES_EXHAUSTED, last_run_at=timezone.now()
    )
