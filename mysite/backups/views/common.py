"""What every circle backups view shares: the admin check and the error shape."""

from __future__ import annotations

from rest_framework.response import Response

from mysite.circles.access import require_circle_admin_or_404
from mysite.notification_utils import create_message, error_response

from ..services import BackupError


def require_backup_admin(user, circle_id) -> None:
    """404 outside the circle, 403 for members who aren't its admins."""
    require_circle_admin_or_404(user, circle_id, "Only circle admins can manage backups.")


def error(code: str, status_code: int) -> Response:
    key = f"backups.{code}"
    return error_response(key, [create_message(key)], status_code)


def refusal(exc: BackupError) -> Response:
    return error(exc.code, exc.status_code)
