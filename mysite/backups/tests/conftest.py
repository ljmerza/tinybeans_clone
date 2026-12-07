"""Shared fixtures for the backups tests. No real Google or MinIO call is ever made."""

from datetime import datetime
from datetime import timezone as dt_timezone
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from rest_framework.test import APIClient

from mysite.backups.models import CircleDriveConnection, DriveConnectionStatus
from mysite.circles.models import Circle, CircleMembership
from mysite.keeps.models import Keep, KeepComment, KeepMedia, KeepPerson, KeepReaction, Person

from .fakes import FakeDrive, FakeStorage

User = get_user_model()


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def no_network():
    """Fail loudly on any unmocked Google call."""
    with (
        patch("mysite.backups.google_oauth.requests.post", side_effect=AssertionError("unmocked Google call")),
        patch("mysite.backups.google_oauth.requests.get", side_effect=AssertionError("unmocked Google call")),
        patch("mysite.backups.drive.requests.request", side_effect=AssertionError("unmocked Drive call")),
        patch("mysite.backups.drive.requests.put", side_effect=AssertionError("unmocked Drive call")),
    ):
        yield


@pytest.fixture(autouse=True)
def temp_dir(settings, tmp_path):
    settings.UPLOAD_TEMP_DIR = str(tmp_path / "upload-tmp")
    return tmp_path


@pytest.fixture
def storage():
    fake = FakeStorage()
    with (
        patch("mysite.backups.media_io.get_storage_backend", return_value=fake),
        patch("mysite.backups.importer.get_storage_backend", return_value=fake),
        patch("mysite.keeps.tasks.get_storage_backend", return_value=fake),
        patch("mysite.keeps.storage.get_storage_backend", return_value=fake),
    ):
        yield fake


@pytest.fixture
def fake_drive():
    fake = FakeDrive()
    with (
        patch("mysite.backups.sync.DriveClient", return_value=fake),
        patch("mysite.backups.services.DriveClient", return_value=fake),
    ):
        yield fake


@pytest.fixture
def api_client():
    return APIClient()


@pytest.fixture
def admin(db):
    """Creates the circle, so the signal makes them its admin."""
    return User.objects.create_user(
        email="backup-admin@example.com", password="Passw0rd!", first_name="Ada", last_name="Admin"
    )


@pytest.fixture
def circle(admin):
    return Circle.objects.create(name="Backup Family", created_by=admin)


@pytest.fixture
def member(circle):
    user = User.objects.create_user(
        email="backup-member@example.com", password="Passw0rd!", first_name="Max", last_name="Member"
    )
    CircleMembership.objects.create(user=user, circle=circle)
    return user


@pytest.fixture
def outsider(db):
    return User.objects.create_user(email="backup-outsider@example.com", password="Passw0rd!")


def at(year, month, day, hour=12):
    return datetime(year, month, day, hour, tzinfo=dt_timezone.utc)


@pytest.fixture
def make_post(circle, admin, storage):
    """A post with photos stored in the fake storage, a comment thread, a reaction and a person tag."""

    def make(title="First steps", when=None, photos=("IMG_1.jpg",), author=None, comments=(), reactions=()):
        when = when or at(2026, 3, 14)
        keep = Keep.objects.create(
            circle=circle,
            created_by=author or admin,
            keep_type="media" if photos else "note",
            title=title,
            description=f"About {title}",
            date_of_memory=when,
            created_at=when,
            tags="park,spring",
        )
        for order, name in enumerate(photos):
            key = f"keeps/originals/{keep.id}-{order}.jpg"
            storage.objects[key] = f"bytes of {name}".encode()
            KeepMedia.objects.create(
                keep=keep,
                media_type="photo",
                caption=f"caption {order}",
                upload_order=order,
                storage_key_original=key,
                original_filename=name,
                content_type="image/jpeg",
                file_size=len(storage.objects[key]),
            )
        parent = None
        for user, text in comments:
            comment = KeepComment.objects.create(keep=keep, user=user, comment=text, parent=parent, created_at=when)
            parent = parent or comment
        for user, kind in reactions:
            KeepReaction.objects.create(keep=keep, user=user, reaction_type=kind)
        person, _ = Person.objects.get_or_create(circle=circle, name="Baby June")
        KeepPerson.objects.create(keep=keep, person=person)
        return keep

    return make


@pytest.fixture
def connection(circle, admin, fake_drive):
    """An active connection with a chosen folder in the fake Drive."""
    folder_id = fake_drive.create_folder("Circles Backup")
    fake_drive.calls.clear()
    conn = CircleDriveConnection(
        circle=circle,
        connected_by=admin,
        google_email="ada@gmail.com",
        folder_id=folder_id,
        folder_name="Circles Backup",
        status=DriveConnectionStatus.ACTIVE,
    )
    conn.refresh_token = "refresh-token"
    conn.save()
    return conn
