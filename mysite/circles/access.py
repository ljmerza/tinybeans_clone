"""Who may manage a circle: the check the per-circle admin APIs share."""

from django.http import Http404
from rest_framework.exceptions import PermissionDenied

from mysite.circles.models import CircleMembership
from mysite.users.models import UserRole


def require_circle_admin_or_404(user, circle_id, message: str = "Only circle admins can do this.") -> None:
    """404 for anyone outside the circle (its existence isn't revealed), 403 for members who aren't admins."""
    role = CircleMembership.objects.filter(circle_id=circle_id, user=user).values_list("role", flat=True).first()
    if role is None:
        raise Http404
    if role != UserRole.CIRCLE_ADMIN:
        raise PermissionDenied(message)
