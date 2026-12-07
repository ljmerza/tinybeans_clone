"""Export zips, importing them back, the format helpers and the scheduled tasks."""

import json
import zipfile
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from mysite.backups import archive, export, importer, sync, tasks
from mysite.backups.models import (
    CircleDriveConnection,
    CircleExport,
    CircleImport,
    DriveBackupRun,
    DriveConnectionStatus,
    JobStatus,
    RunStatus,
)
from mysite.circles.models import Circle, CircleMembership
from mysite.keeps.models import Keep, KeepComment, KeepMedia, KeepPerson, KeepReaction, Milestone, Person
from mysite.users.models import ChildProfile

from .conftest import at

pytestmark = pytest.mark.django_db
User = get_user_model()


@pytest.fixture
def import_on(settings):
    settings.CIRCLE_IMPORT_ENABLED = True


@pytest.fixture(autouse=True)
def no_image_sizes():
    with patch("mysite.keeps.tasks.generate_image_sizes.delay") as delay:
        yield delay


# -- format helpers ---------------------------------------------------------


def test_safe_name_strips_what_drive_zips_and_windows_dislike():
    assert archive.safe_name('a/b\\c:d*e?"f<g>h|i') == "a b c d e f g h i"
    assert archive.safe_name("  ...  ") == "Untitled"
    assert len(archive.safe_name("x" * 300, 80)) == 80


def test_media_names_are_numbered_and_unique(make_post):
    keep = make_post(photos=("same.jpg", "same.jpg", "other.png"))
    media = list(keep.media_files.order_by("upload_order"))
    names = archive.media_file_names(media)
    assert [names[m.id] for m in media] == ["01 same.jpg", "02 same.jpg", "03 other.png"]


def test_post_folder_uses_title_or_first_line_of_text(make_post):
    keep = make_post(title="", when=at(2026, 5, 1))
    Keep.objects.filter(pk=keep.pk).update(description="Line one\nLine two")
    keep.refresh_from_db()
    assert archive.post_year_and_folder(keep) == ("2026", f"2026-05-01 Line one ({str(keep.id)[:8]})")


# -- export -----------------------------------------------------------------


def test_export_zip_holds_circle_file_posts_and_originals(circle, make_post, member, storage, tmp_path):
    keep = make_post(comments=[(member, "Hi")])
    path = tmp_path / "out.zip"

    posts, missing = export.write_zip(circle, str(path))

    assert (posts, missing) == (1, 0)
    folder = f"Backup Family/2026/2026-03-14 First steps ({str(keep.id)[:8]})"
    with zipfile.ZipFile(path) as bundle:
        names = set(bundle.namelist())
        assert {"Backup Family/circle.json", f"{folder}/post.json", f"{folder}/01 IMG_1.jpg"} == names
        assert bundle.read(f"{folder}/01 IMG_1.jpg") == b"bytes of IMG_1.jpg"
        assert bundle.getinfo(f"{folder}/01 IMG_1.jpg").compress_type == zipfile.ZIP_STORED
        assert json.loads(bundle.read(f"{folder}/post.json"))["comments"][0]["text"] == "Hi"


def test_export_api_builds_a_downloadable_zip(api_client, circle, admin, make_post, storage):
    make_post()
    api_client.force_authenticate(admin)

    response = api_client.post(f"/api/users/circles/{circle.id}/backups/exports/")

    assert response.status_code == 202
    item = CircleExport.objects.get(pk=response.data["id"])
    assert item.status == JobStatus.READY and item.post_count == 1 and item.storage_key in storage.objects
    download = api_client.get(f"/api/users/circles/{circle.id}/backups/exports/{item.id}/download/")
    assert download.data["url"].startswith("https://minio.test/backups/exports/")
    listed = api_client.get(f"/api/users/circles/{circle.id}/backups/exports/").data["results"]
    assert listed[0]["id"] == str(item.id)


def test_export_download_is_admin_only_and_needs_a_ready_export(api_client, circle, admin, member):
    item = CircleExport.objects.create(circle=circle, requested_by=admin)
    api_client.force_authenticate(admin)
    assert api_client.get(f"/api/users/circles/{circle.id}/backups/exports/{item.id}/download/").status_code == 404
    api_client.force_authenticate(member)
    assert api_client.post(f"/api/users/circles/{circle.id}/backups/exports/").status_code == 403


def test_expired_exports_are_deleted_from_storage(circle, storage):
    storage.objects["backups/exports/x.zip"] = b"zip"
    item = CircleExport.objects.create(
        circle=circle,
        status=JobStatus.READY,
        storage_key="backups/exports/x.zip",
        expires_at=timezone.now() - timedelta(minutes=1),
    )
    assert tasks.cleanup_expired_exports() == 1
    item.refresh_from_db()
    assert item.status == JobStatus.EXPIRED and "backups/exports/x.zip" not in storage.objects


# -- import -----------------------------------------------------------------


@pytest.fixture
def exported_zip(circle, make_post, member, storage, tmp_path):
    """A zip of the source circle: two posts, one by a member who exists in the target too."""
    stranger = User.objects.create_user(email="grandpa@example.com", password="x", first_name="Grand", last_name="Pa")
    CircleMembership.objects.create(user=stranger, circle=circle)
    make_post(
        comments=[(member, "Love it"), (stranger, "Wonderful")],
        reactions=[(member, "love"), (stranger, "wow")],
    )
    make_post(title="By grandpa", when=at(2026, 6, 1), photos=(), author=stranger)
    path = tmp_path / "export.zip"
    export.write_zip(circle, str(path))
    return path


@pytest.fixture
def target(member):
    owner = User.objects.create_user(email="new-admin@example.com", password="x", first_name="New", last_name="Admin")
    target = Circle.objects.create(name="Restored", created_by=owner)
    CircleMembership.objects.create(user=member, circle=target)
    return target


def run_import(target, path):
    job = CircleImport.objects.create(
        circle=target, requested_by=target.created_by, original_filename="export.zip", temp_path=str(path)
    )
    importer.run(job.pk)
    job.refresh_from_db()
    return job


def test_import_restores_posts_media_comments_and_reactions(exported_zip, target, member, storage, no_image_sizes):
    copy = exported_zip.parent / "copy.zip"
    copy.write_bytes(exported_zip.read_bytes())

    job = run_import(target, copy)

    assert job.status == JobStatus.READY, job.error
    assert job.counts["posts"] == 2 and job.counts["media"] == 1 and job.counts["comments"] == 2
    assert not copy.exists()
    first = Keep.objects.get(circle=target, title="First steps")
    assert first.created_by == target.created_by  # Ada isn't in the target circle
    assert first.description.endswith("(Originally posted by Ada Admin)")
    assert first.date_of_memory == at(2026, 3, 14) and first.tag_list == ["park", "spring"]
    media = KeepMedia.objects.get(keep=first)
    assert storage.objects[media.storage_key_original] == b"bytes of IMG_1.jpg"
    no_image_sizes.assert_called_once_with(media.id)
    comments = list(KeepComment.objects.filter(keep=first).order_by("created_at", "id"))
    assert comments[0].user == member and comments[0].comment == "Love it"
    assert comments[1].comment == "Wonderful\n\n(Originally posted by Grand Pa)" and comments[1].parent == comments[0]
    assert list(KeepReaction.objects.filter(keep=first).values_list("user", "reaction_type")) == [(member.id, "love")]
    assert Person.objects.filter(circle=target, name="Baby June").exists()
    assert first.person_tags.get().person.name == "Baby June"


def test_importing_the_same_zip_again_adds_nothing(exported_zip, target, storage):
    first = exported_zip.parent / "a.zip"
    first.write_bytes(exported_zip.read_bytes())
    run_import(target, first)
    second = exported_zip.parent / "b.zip"
    second.write_bytes(exported_zip.read_bytes())

    job = run_import(target, second)

    assert job.counts["posts"] == 0 and job.counts["skipped"] == 2
    assert Keep.objects.filter(circle=target).count() == 2


def test_import_refuses_other_zips_and_newer_versions(target, tmp_path, storage):
    plain = tmp_path / "plain.zip"
    with zipfile.ZipFile(plain, "w") as bundle:
        bundle.writestr("notes.txt", "hi")
    assert run_import(target, plain).error == "not_a_backup"

    newer = tmp_path / "newer.zip"
    with zipfile.ZipFile(newer, "w") as bundle:
        bundle.writestr("X/circle.json", json.dumps({"format": archive.FORMAT_NAME, "version": 99}))
    assert run_import(target, newer).error == "newer_version"

    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"not a zip")
    assert run_import(target, broken).error == "bad_zip"


def test_import_api_parks_the_upload_and_runs(api_client, exported_zip, target, storage, import_on):
    from django.core.files.uploadedfile import SimpleUploadedFile

    api_client.force_authenticate(target.created_by)
    upload = SimpleUploadedFile("family.zip", exported_zip.read_bytes(), content_type="application/zip")

    response = api_client.post(f"/api/users/circles/{target.id}/backups/imports/", {"file": upload}, format="multipart")

    assert response.status_code == 202
    job = CircleImport.objects.get(pk=response.data["id"])
    assert job.status == JobStatus.READY and job.counts["posts"] == 2


def test_import_api_refuses_non_zip_and_too_large(api_client, target, settings, import_on):
    from django.core.files.uploadedfile import SimpleUploadedFile

    api_client.force_authenticate(target.created_by)
    url = f"/api/users/circles/{target.id}/backups/imports/"
    response = api_client.post(url, {"file": SimpleUploadedFile("a.txt", b"x")}, format="multipart")
    assert response.data["error"] == "backups.not_a_zip"
    settings.CIRCLE_IMPORT_MAX_BYTES = 1
    response = api_client.post(url, {"file": SimpleUploadedFile("a.zip", b"xx")}, format="multipart")
    assert response.status_code == 413


# -- scheduling -------------------------------------------------------------


def test_beat_backs_up_only_active_circles(circle, admin, connection, make_post, fake_drive):
    paused = Circle.objects.create(name="Paused", created_by=admin)
    CircleDriveConnection.objects.create(circle=paused, connected_by=admin, status=DriveConnectionStatus.PAUSED)
    make_post()

    assert tasks.schedule_drive_backups() == 1

    assert DriveBackupRun.objects.get(circle=circle).status == RunStatus.SUCCESS
    assert not DriveBackupRun.objects.filter(circle=paused).exists()


def test_a_run_that_keeps_failing_gives_up_and_says_so(circle, connection):
    run = sync.start_run(circle.id)
    # The last allowed retry, as a worker would see it after the backoffs.
    with patch("mysite.backups.tasks.sync.continue_run", side_effect=sync.RetryLater()):
        assert tasks.backup_circle.apply(args=(run.pk,), retries=len(tasks.RETRY_DELAYS)).get() is False
    run.refresh_from_db()
    connection.refresh_from_db()
    assert run.status == RunStatus.FAILED and connection.last_error == "retries_exhausted"


# -- import: restoring, milestones, people, missing media --------------------


def test_restoring_a_circles_own_export_brings_back_only_deleted_posts(circle, make_post, storage, tmp_path):
    kept = make_post(title="Kept")
    deleted = make_post(title="Deleted", when=at(2026, 4, 1))
    path = tmp_path / "own.zip"
    export.write_zip(circle, str(path))
    deleted.delete()

    job = run_import(circle, path)

    assert job.counts["posts"] == 1 and job.counts["skipped"] == 1
    assert sorted(Keep.objects.filter(circle=circle).values_list("title", flat=True)) == ["Deleted", "Kept"]
    assert Keep.objects.filter(pk=kept.pk).exists()


def test_import_brings_back_milestones_visibility_people_and_child_links(circle, admin, make_post, storage, tmp_path):
    june = ChildProfile.objects.create(circle=circle, display_name="June")
    keep = make_post(title="Walking")
    Keep.objects.filter(pk=keep.pk).update(keep_type="milestone", is_public=False)
    Milestone.objects.create(keep=keep, milestone_type="first_steps", child_profile=june, age_at_milestone="11 months")
    KeepPerson.objects.filter(keep=keep).delete()
    keep.children.set([june.id])  # tags June's person through the mirror
    Person.objects.create(circle=circle, name="Grandma Jo")  # in the circle, never tagged
    path = tmp_path / "export.zip"
    export.write_zip(circle, str(path))

    target = Circle.objects.create(name="Restored", created_by=admin)
    target_june = ChildProfile.objects.create(circle=target, display_name="June")
    job = run_import(target, path)

    assert job.status == JobStatus.READY, job.error
    restored = Keep.objects.get(circle=target, title="Walking")
    assert restored.is_public is False and restored.keep_type == "milestone"
    assert (restored.milestone.milestone_type, restored.milestone.child_profile) == ("first_steps", target_june)
    assert restored.milestone.age_at_milestone == "11 months"
    assert list(restored.children.all()) == [target_june]
    assert restored.person_tags.get().person.child == target_june
    assert Person.objects.filter(circle=target, name="Grandma Jo", child=None, user=None, pet=None).exists()


def test_photos_the_zip_lists_but_lacks_are_counted_as_missing(circle, target, make_post, storage, tmp_path):
    make_post(photos=("a.jpg", "b.jpg"))
    full = tmp_path / "full.zip"
    export.write_zip(circle, str(full))
    trimmed = tmp_path / "trimmed.zip"
    with zipfile.ZipFile(full) as source, zipfile.ZipFile(trimmed, "w") as bundle:
        for name in source.namelist():
            if not name.endswith("02 b.jpg"):
                bundle.writestr(name, source.read(name))

    job = run_import(target, trimmed)

    assert job.counts["media"] == 1 and job.counts["missing_media"] == 1


def test_a_second_export_at_the_same_time_is_refused(api_client, circle, admin):
    CircleExport.objects.create(circle=circle, requested_by=admin)
    api_client.force_authenticate(admin)

    response = api_client.post(f"/api/users/circles/{circle.id}/backups/exports/")

    assert response.status_code == 409 and response.data["error"] == "backups.export_in_progress"


def test_a_racing_second_import_is_refused_and_its_upload_removed(api_client, target, temp_dir, import_on):
    from django.core.files.uploadedfile import SimpleUploadedFile

    CircleImport.objects.create(circle=target, requested_by=target.created_by, original_filename="first.zip")
    api_client.force_authenticate(target.created_by)
    # The second request passed the early check before the first import row existed.
    with patch("mysite.backups.services.ACTIVE_JOB_STATUSES", ()):
        response = api_client.post(
            f"/api/users/circles/{target.id}/backups/imports/",
            {"file": SimpleUploadedFile("b.zip", b"zip")},
            format="multipart",
        )

    assert response.status_code == 409 and response.data["error"] == "backups.import_in_progress"
    parked = temp_dir / "upload-tmp"
    assert not parked.exists() or not any(parked.glob("import-*.zip"))


def test_import_is_switched_off_by_default(api_client, target):
    from django.core.files.uploadedfile import SimpleUploadedFile

    api_client.force_authenticate(target.created_by)
    url = f"/api/users/circles/{target.id}/backups/imports/"

    assert api_client.get(url).data == {"enabled": False, "results": []}
    assert api_client.post(url, {"file": SimpleUploadedFile("a.zip", b"zip")}, format="multipart").status_code == 404


def test_a_stuck_export_no_longer_blocks_a_new_one(api_client, circle, admin, storage):
    stuck = CircleExport.objects.create(circle=circle, requested_by=admin, status=JobStatus.RUNNING)
    CircleExport.objects.filter(pk=stuck.pk).update(updated_at=timezone.now() - timedelta(hours=5))
    api_client.force_authenticate(admin)

    response = api_client.post(f"/api/users/circles/{circle.id}/backups/exports/")

    assert response.status_code == 202
    stuck.refresh_from_db()
    assert stuck.status == JobStatus.FAILED and stuck.error == "stale"


def test_an_export_that_cant_be_queued_fails_instead_of_blocking(api_client, circle, admin):
    api_client.force_authenticate(admin)
    with patch("mysite.backups.services.tasks.build_export.delay", side_effect=ConnectionError("broker down")):
        response = api_client.post(f"/api/users/circles/{circle.id}/backups/exports/")

    assert response.status_code == 202 and response.data["status"] == "failed"
    assert response.data["error"] == "queue_unavailable"
    assert not CircleExport.objects.filter(circle=circle, status__in=["pending", "running"]).exists()


def test_nightly_cleanup_fails_stuck_exports_and_imports(circle, admin):
    export_job = CircleExport.objects.create(circle=circle, requested_by=admin, status=JobStatus.RUNNING)
    import_job = CircleImport.objects.create(circle=circle, requested_by=admin, original_filename="x.zip")
    CircleExport.objects.update(updated_at=timezone.now() - timedelta(hours=5))
    CircleImport.objects.update(updated_at=timezone.now() - timedelta(hours=5))

    tasks.cleanup_expired_exports()

    export_job.refresh_from_db()
    import_job.refresh_from_db()
    assert export_job.status == import_job.status == JobStatus.FAILED
