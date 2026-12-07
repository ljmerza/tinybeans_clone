"""Circle backups: a circle's Google Drive connection, what has been copied there, export zips and imports."""

from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from . import crypto


class DriveConnectionStatus(models.TextChoices):
    """Where a circle's Drive backup stands. Anything but ``ACTIVE`` stops the scheduled runs."""

    NEEDS_FOLDER = "needs_folder", "Connected, no folder chosen yet"
    ACTIVE = "active", "Backing up"
    PAUSED = "paused", "Paused by an admin"
    REAUTH_REQUIRED = "reauth_required", "Google access was revoked or expired"
    CONNECTOR_NOT_ADMIN = "connector_not_admin", "Whoever connected Drive is no longer a circle admin"
    FOLDER_MISSING = "folder_missing", "The backup folder was deleted or is no longer reachable"
    DRIVE_FULL = "drive_full", "The Google Drive is full"


# The statuses that wait for an admin to choose a folder (again).
NEEDS_FOLDER_STATUSES = frozenset({DriveConnectionStatus.NEEDS_FOLDER, DriveConnectionStatus.FOLDER_MISSING})
# The statuses that wait for an admin to connect Google Drive again.
RECONNECT_STATUSES = frozenset({DriveConnectionStatus.REAUTH_REQUIRED, DriveConnectionStatus.CONNECTOR_NOT_ADMIN})
# The statuses an admin can resume from with the pause switch alone.
RESUMABLE_STATUSES = frozenset({DriveConnectionStatus.PAUSED, DriveConnectionStatus.DRIVE_FULL})


class ErrorCode(models.TextChoices):
    """The fixed codes a run, export or import records when it stops early (shown via i18n)."""

    STALE = "stale", "Stopped making progress; its worker died"
    SUPERSEDED = "superseded", "Replaced by a run for a new folder or account"
    DISCONNECTED = "disconnected", "Google Drive was disconnected"
    NOT_ACTIVE = "not_active", "The backup was paused or stopped"
    PARTIAL = "partial", "Some photos or videos couldn't be read"
    RETRIES_EXHAUSTED = "retries_exhausted", "Drive kept failing"
    QUEUE_UNAVAILABLE = "queue_unavailable", "The job couldn't be queued"
    EXPORT_FAILED = "export_failed", "The export failed"
    IMPORT_FAILED = "import_failed", "The import failed"


class CircleDriveConnection(models.Model):
    """A circle's Google Drive backup: whose Drive, which folder, and how the last run went.

    One per circle. The refresh token belongs to the admin who connected it
    (``connected_by``) and is stored Fernet-encrypted with the 2FA key. The
    backup lives in ``<folder>/<circle name>/`` (``root_folder_id``).

    Attributes:
        circle: The circle; also the primary key
        connected_by: The admin whose Google account holds the backup
        google_email: That Google account's address, shown to the other admins
        folder_id / folder_name: The Drive folder the admin chose
        root_folder_id: The circle's own folder inside it, made by the first run
        status: See ``DriveConnectionStatus``
        last_error: A fixed code from the last run; empty when it went fine
        last_run_at / last_success_at: When a run last ended, and last ended without an error
        backed_up_posts: How many posts the backup holds
    """

    circle = models.OneToOneField(
        "users.Circle", on_delete=models.CASCADE, primary_key=True, related_name="drive_connection"
    )
    connected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="drive_connections"
    )
    google_email = models.EmailField(blank=True)
    _refresh_token_encrypted = models.TextField(blank=True, db_column="refresh_token")
    folder_id = models.CharField(max_length=200, blank=True)
    folder_name = models.CharField(max_length=255, blank=True)
    root_folder_id = models.CharField(max_length=200, blank=True)
    status = models.CharField(
        max_length=30, choices=DriveConnectionStatus.choices, default=DriveConnectionStatus.NEEDS_FOLDER
    )
    last_error = models.CharField(max_length=40, blank=True)
    last_run_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    backed_up_posts = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "circle Google Drive connection"

    def __str__(self):
        return f"Drive backup of {self.circle} ({self.status})"

    @property
    def refresh_token(self) -> str | None:
        return crypto.decrypt(self._refresh_token_encrypted)

    @refresh_token.setter
    def refresh_token(self, value: str | None) -> None:
        self._refresh_token_encrypted = crypto.encrypt(value) if value else ""

    def forget_backup(self) -> None:
        """Forget what was copied to Drive, so the next run copies everything into a new circle folder.

        For a new folder or another Google account. Doesn't save the connection.
        """
        DriveBackupItem.objects.filter(circle_id=self.circle_id).delete()
        self.root_folder_id = ""
        self.backed_up_posts = 0

    def mark_problem(self, status: str) -> None:
        """Stop the scheduled runs with ``status``; the card explains it by the same code.

        A queryset update, so a worker holding a connection an admin just
        disconnected changes nothing instead of failing.
        """
        self.status = status
        self.last_error = status
        self.last_run_at = timezone.now()
        CircleDriveConnection.objects.filter(pk=self.pk).update(
            status=status, last_error=status, last_run_at=self.last_run_at, updated_at=self.last_run_at
        )


class DriveOAuthState(models.Model):
    """One "Connect Google Drive" attempt: binds Google's callback to the admin and circle that started it.

    The PKCE verifier is kept encrypted so the callback can finish the exchange;
    the row is single use and expires with ``OAUTH_STATE_EXPIRATION``.
    """

    state_token = models.CharField(max_length=128, unique=True)
    circle = models.ForeignKey("users.Circle", on_delete=models.CASCADE, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    _code_verifier_encrypted = models.TextField(db_column="code_verifier")
    redirect_uri = models.URLField()
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(db_index=True)
    used_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"Drive connect state for circle {self.circle_id}"

    @property
    def code_verifier(self) -> str | None:
        return crypto.decrypt(self._code_verifier_encrypted)

    @code_verifier.setter
    def code_verifier(self, value: str) -> None:
        self._code_verifier_encrypted = crypto.encrypt(value)

    def claim(self) -> bool:
        """Use this state once; ``False`` when it was already used (replay or double submit)."""
        now = timezone.now()
        claimed = type(self).objects.filter(pk=self.pk, used_at__isnull=True).update(used_at=now)
        if claimed:
            self.used_at = now
        return bool(claimed)


class DriveItemKind(models.TextChoices):
    FOLDER = "folder", "Folder"
    POST_FOLDER = "post_folder", "Post folder"
    POST_JSON = "post_json", "post.json"
    MEDIA = "media", "Photo or video"
    CIRCLE_JSON = "circle_json", "circle.json"


class DriveBackupItem(models.Model):
    """One file or folder the backup made in Drive, so a run updates it instead of adding another.

    ``key`` names what the item stands for: a keep id for a post folder or its
    post.json, a KeepMedia id for a photo or video, a year for a year folder.
    It is not a foreign key on purpose: deleting a post keeps its backup.

    Attributes:
        name: The name the item has in Drive, so a renamed post renames its folder
        parent_id: The Drive folder it sits in, so a post whose date moved can be moved
        content_hash: sha256 of what was uploaded (post.json and circle.json)
    """

    circle = models.ForeignKey("users.Circle", on_delete=models.CASCADE, related_name="drive_items")
    kind = models.CharField(max_length=20, choices=DriveItemKind.choices)
    key = models.CharField(max_length=64)
    drive_file_id = models.CharField(max_length=200)
    name = models.CharField(max_length=255)
    parent_id = models.CharField(max_length=200)
    content_hash = models.CharField(max_length=64, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["circle", "kind", "key"], name="backups_drive_item_unique"),
        ]

    def __str__(self):
        return f"{self.kind} {self.key} -> {self.drive_file_id}"


class RunStatus(models.TextChoices):
    RUNNING = "running", "Running"
    SUCCESS = "success", "Finished"
    FAILED = "failed", "Failed"


class DriveBackupRun(models.Model):
    """One pass over a circle's posts. A run longer than its time budget queues its own continuation.

    Attributes:
        full: Every post (the first backup and the nightly check), else only posts changed since ``since``
        since: Posts changed at or after this are in an incremental run
        cursor_created_at / cursor_keep_id: The last post done, so a continuation picks up after it
        counts: ``{posts, uploaded, updated, skipped, failed}``
        error: A fixed code when the run stopped early
        updated_at: Last progress; a running run with none for hours died with its worker

    At most one run per circle is running (a database constraint), so the
    beat, "Back up now" and resuming can't start two at once.
    """

    circle = models.ForeignKey("users.Circle", on_delete=models.CASCADE, related_name="drive_backup_runs")
    full = models.BooleanField(default=False)
    since = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=RunStatus.choices, default=RunStatus.RUNNING)
    cursor_created_at = models.DateTimeField(null=True, blank=True)
    cursor_keep_id = models.UUIDField(null=True, blank=True)
    counts = models.JSONField(default=dict)
    error = models.CharField(max_length=40, blank=True)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-started_at"]
        indexes = [models.Index(fields=["circle", "-started_at"])]
        constraints = [
            models.UniqueConstraint(
                fields=["circle"], condition=models.Q(status="running"), name="backups_one_running_run_per_circle"
            ),
        ]

    def __str__(self):
        kind = "full" if self.full else "incremental"
        return f"{kind} Drive backup of circle {self.circle_id} ({self.status})"


class JobStatus(models.TextChoices):
    PENDING = "pending", "Waiting"
    RUNNING = "running", "Running"
    READY = "ready", "Ready"
    FAILED = "failed", "Failed"
    EXPIRED = "expired", "Expired"


ACTIVE_JOB_STATUSES = (JobStatus.PENDING, JobStatus.RUNNING)
# One export and one import at a time per circle, enforced by the database.
_ONE_ACTIVE_JOB = models.Q(status__in=[status.value for status in ACTIVE_JOB_STATUSES])


class CircleExport(models.Model):
    """A zip of the whole circle in the backup format, made in the background and kept a few days.

    ``updated_at`` is the last progress; ``jobs.expire_stuck`` fails one whose worker died.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    circle = models.ForeignKey("users.Circle", on_delete=models.CASCADE, related_name="exports")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    status = models.CharField(max_length=10, choices=JobStatus.choices, default=JobStatus.PENDING)
    storage_key = models.CharField(max_length=500, blank=True)
    file_size = models.PositiveBigIntegerField(null=True, blank=True)
    post_count = models.PositiveIntegerField(default=0)
    error = models.CharField(max_length=40, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["circle"], condition=_ONE_ACTIVE_JOB, name="backups_one_active_export_per_circle"
            ),
        ]

    def __str__(self):
        return f"Export of {self.circle} ({self.status})"


class CircleImport(models.Model):
    """An uploaded export zip being read into a circle.

    Attributes:
        temp_path: Where the web process parked the upload for the worker (under UPLOAD_TEMP_DIR)
        updated_at: The last progress; ``jobs.expire_stuck`` fails one whose worker died
        counts: ``{posts, skipped, media, missing_media, comments, reactions, reassigned}``
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    circle = models.ForeignKey("users.Circle", on_delete=models.CASCADE, related_name="imports")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    status = models.CharField(max_length=10, choices=JobStatus.choices, default=JobStatus.PENDING)
    original_filename = models.CharField(max_length=255)
    temp_path = models.CharField(max_length=500, blank=True)
    counts = models.JSONField(default=dict)
    error = models.CharField(max_length=40, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["circle"], condition=_ONE_ACTIVE_JOB, name="backups_one_active_import_per_circle"
            ),
        ]

    def __str__(self):
        return f"Import into {self.circle} ({self.status})"


class ImportedKeep(models.Model):
    """Which exported post became which local post, so importing the same zip twice adds nothing.

    ``source`` is the exported circle's id plus the exported post's id.
    """

    circle = models.ForeignKey("users.Circle", on_delete=models.CASCADE, related_name="+")
    source_circle = models.CharField(max_length=64)
    source_keep_id = models.CharField(max_length=64)
    keep = models.ForeignKey("keeps.Keep", on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["circle", "source_circle", "source_keep_id"], name="backups_imported_keep_unique"
            ),
        ]

    def __str__(self):
        return f"{self.source_circle}/{self.source_keep_id} -> {self.keep_id}"
