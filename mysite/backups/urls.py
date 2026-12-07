"""Circle backups routes; included from ``mysite.users.urls`` under ``/api/users/``."""

from django.urls import path

from . import views

urlpatterns = [
    path("circles/<int:circle_id>/backups/drive/", views.CircleDriveBackupView.as_view(), name="circle-drive-backup"),
    path(
        "circles/<int:circle_id>/backups/drive/connect/",
        views.CircleDriveConnectView.as_view(),
        name="circle-drive-backup-connect",
    ),
    path(
        "circles/<int:circle_id>/backups/drive/folder/",
        views.CircleDriveFolderView.as_view(),
        name="circle-drive-backup-folder",
    ),
    path(
        "circles/<int:circle_id>/backups/drive/picker-token/",
        views.CircleDrivePickerTokenView.as_view(),
        name="circle-drive-backup-picker-token",
    ),
    path(
        "circles/<int:circle_id>/backups/drive/sync/",
        views.CircleDriveSyncView.as_view(),
        name="circle-drive-backup-sync",
    ),
    path("backups/drive/callback/", views.DriveCallbackView.as_view(), name="drive-backup-callback"),
    path("circles/<int:circle_id>/backups/exports/", views.CircleExportListView.as_view(), name="circle-export-list"),
    path(
        "circles/<int:circle_id>/backups/exports/<uuid:export_id>/download/",
        views.CircleExportDownloadView.as_view(),
        name="circle-export-download",
    ),
    path("circles/<int:circle_id>/backups/imports/", views.CircleImportListView.as_view(), name="circle-import-list"),
]
