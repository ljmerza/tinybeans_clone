from django.apps import AppConfig


class BackupsConfig(AppConfig):
    """Circle backups: Google Drive backup, export zips and imports, for circle admins."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "mysite.backups"
    verbose_name = "Circle backups"
