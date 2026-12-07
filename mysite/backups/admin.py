from django.contrib import admin

from .models import CircleDriveConnection, CircleExport, CircleImport, DriveBackupRun


@admin.register(CircleDriveConnection)
class CircleDriveConnectionAdmin(admin.ModelAdmin):
    list_display = ("circle", "google_email", "folder_name", "status", "last_success_at", "backed_up_posts")
    list_filter = ("status",)
    # Never shows the encrypted token.
    fields = (
        "circle",
        "connected_by",
        "google_email",
        "folder_id",
        "folder_name",
        "root_folder_id",
        "status",
        "last_error",
        "last_run_at",
        "last_success_at",
        "backed_up_posts",
    )
    readonly_fields = fields


@admin.register(DriveBackupRun)
class DriveBackupRunAdmin(admin.ModelAdmin):
    list_display = ("circle", "full", "status", "error", "started_at", "finished_at")
    list_filter = ("status", "full")
    readonly_fields = ("circle", "full", "since", "status", "counts", "error", "started_at", "finished_at")
    exclude = ("cursor_created_at", "cursor_keep_id")


@admin.register(CircleExport)
class CircleExportAdmin(admin.ModelAdmin):
    list_display = ("circle", "status", "post_count", "file_size", "created_at", "expires_at")
    list_filter = ("status",)


@admin.register(CircleImport)
class CircleImportAdmin(admin.ModelAdmin):
    list_display = ("circle", "status", "original_filename", "created_at", "finished_at")
    list_filter = ("status",)
