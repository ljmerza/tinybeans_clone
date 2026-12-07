"""The Drive backup run against an in-memory Drive."""

import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.utils import timezone

from mysite.backups import sync
from mysite.backups.drive import DriveFull, DriveRateLimited
from mysite.backups.google_oauth import TokenRevoked
from mysite.backups.models import (
    CircleDriveConnection,
    DriveBackupItem,
    DriveBackupRun,
    DriveConnectionStatus,
    DriveItemKind,
    RunStatus,
)
from mysite.circles.models import CircleMembership
from mysite.keeps.models import Keep, KeepComment, KeepMedia, KeepPerson, KeepReaction, Person

from .conftest import at

pytestmark = pytest.mark.django_db


def run_backup(circle, full=False) -> DriveBackupRun:
    run = sync.start_run(circle.id, full=full)
    assert run is not None
    while sync.continue_run(run.pk):
        pass
    run.refresh_from_db()
    return run


def root_of(connection):
    connection.refresh_from_db()
    return connection.root_folder_id


def post_json(fake_drive, connection, year, folder):
    return json.loads(fake_drive.path(year, folder, "post.json", root=root_of(connection))["content"])


def test_first_run_copies_every_post_with_media_comments_and_circle_file(
    fake_drive, connection, make_post, member, circle
):
    keep = make_post(comments=[(member, "So cute!"), (connection.connected_by, "Thanks")], reactions=[(member, "love")])
    make_post(title="Beach day", when=at(2025, 8, 2), photos=("a.jpg", "b.jpg"))

    run = run_backup(circle)

    assert run.status == RunStatus.SUCCESS and run.full
    assert run.counts["posts"] == 2 and run.counts["uploaded"] == 2
    root = root_of(connection)
    assert fake_drive.files[root]["name"] == "Backup Family"
    assert fake_drive.files[root]["parents"] == [connection.folder_id]
    assert set(fake_drive.children(root)) == {"circle.json", "2026", "2025"}

    folder = f"2026-03-14 First steps ({str(keep.id)[:8]})"
    files = fake_drive.children(fake_drive.path("2026", folder, root=root)["id"])
    assert set(files) == {"post.json", "01 IMG_1.jpg"}
    assert files["01 IMG_1.jpg"]["content"] == b"bytes of IMG_1.jpg"

    document = post_json(fake_drive, connection, "2026", folder)
    assert document["title"] == "First steps"
    assert document["author"] == {"name": "Ada Admin", "email": "backup-admin@example.com"}
    assert [c["text"] for c in document["comments"]] == ["So cute!", "Thanks"]
    assert document["comments"][1]["parent_id"] == document["comments"][0]["id"]
    assert document["reactions"] == [
        {"author": {"name": "Max Member", "email": "backup-member@example.com"}, "type": "love"}
    ]
    assert document["people"] == [{"name": "Baby June", "media_file": None}]
    assert document["media"][0]["file"] == "01 IMG_1.jpg"

    circle_file = json.loads(fake_drive.children(root)["circle.json"]["content"])
    assert circle_file["format"] == "circles-backup" and circle_file["circle"]["name"] == "Backup Family"
    assert {m["email"] for m in circle_file["members"]} == {"backup-admin@example.com", "backup-member@example.com"}

    connection.refresh_from_db()
    assert connection.backed_up_posts == 2 and connection.last_success_at and connection.last_error == ""


def test_second_run_sends_nothing_when_nothing_changed(fake_drive, connection, make_post, circle):
    make_post()
    run_backup(circle)
    fake_drive.calls.clear()

    run = run_backup(circle, full=True)

    assert run.counts["skipped"] == 1
    assert not {"upload_file", "upload_bytes", "replace_bytes", "create_folder"} & set(fake_drive.calls)


def test_incremental_run_picks_up_a_new_comment_and_only_rewrites_post_json(
    fake_drive, connection, make_post, member, circle
):
    keep = make_post()
    other = make_post(title="Untouched", when=at(2026, 1, 1))
    first = run_backup(circle)
    DriveBackupRun.objects.filter(pk=first.pk).update(started_at=timezone.now() - timedelta(hours=1))
    KeepComment.objects.filter(keep=other).update(updated_at=timezone.now() - timedelta(hours=2))
    Keep.objects.filter(pk=other.pk).update(updated_at=timezone.now() - timedelta(hours=2))
    KeepMedia.objects.filter(keep=other).update(created_at=timezone.now() - timedelta(hours=2))
    KeepPerson.objects.filter(keep=other).update(added_at=timezone.now() - timedelta(hours=2))
    KeepComment.objects.create(keep=keep, user=member, comment="New one")
    fake_drive.calls.clear()

    run = run_backup(circle)

    assert not run.full
    assert run.counts == {"posts": 1, "uploaded": 0, "updated": 1, "skipped": 0, "failed": 0}
    assert fake_drive.calls.count("replace_bytes") == 1 and "upload_file" not in fake_drive.calls
    folder = f"2026-03-14 First steps ({str(keep.id)[:8]})"
    assert post_json(fake_drive, connection, "2026", folder)["comments"][-1]["text"] == "New one"


def test_renamed_and_redated_post_moves_its_folder(fake_drive, connection, make_post, circle):
    keep = make_post()
    run_backup(circle)
    post_folder_id = DriveBackupItem.objects.get(kind=DriveItemKind.POST_FOLDER, key=str(keep.id)).drive_file_id

    Keep.objects.filter(pk=keep.pk).update(title="Walking!", date_of_memory=at(2025, 12, 30))
    run_backup(circle, full=True)

    root = root_of(connection)
    moved = fake_drive.path("2025", f"2025-12-30 Walking! ({str(keep.id)[:8]})", root=root)
    assert moved["id"] == post_folder_id
    assert fake_drive.children(fake_drive.path("2026", root=root)["id"]) == {}


def test_deleting_a_post_or_photo_in_circles_keeps_the_backup(fake_drive, connection, make_post, circle):
    keep = make_post(photos=("one.jpg", "two.jpg", "three.jpg"))
    gone = make_post(title="Gone", when=at(2026, 2, 2))
    run_backup(circle)
    gone_folder = f"2026-02-02 Gone ({str(gone.id)[:8]})"

    KeepMedia.objects.filter(keep=keep, original_filename="one.jpg").delete()
    gone.delete()
    run_backup(circle, full=True)

    root = root_of(connection)
    assert gone_folder in fake_drive.children(fake_drive.path("2026", root=root)["id"])
    folder = f"2026-03-14 First steps ({str(keep.id)[:8]})"
    assert set(fake_drive.children(fake_drive.path("2026", folder, root=root)["id"])) == {
        "post.json",
        "01 one.jpg",
        "02 two.jpg",
        "03 three.jpg",
    }
    # post.json names the files as they are in Drive, not renumbered.
    assert [m["file"] for m in post_json(fake_drive, connection, "2026", folder)["media"]] == [
        "02 two.jpg",
        "03 three.jpg",
    ]


def test_post_folder_deleted_in_drive_is_made_again(fake_drive, connection, make_post, circle):
    keep = make_post()
    run_backup(circle)
    post_folder_id = DriveBackupItem.objects.get(kind=DriveItemKind.POST_FOLDER, key=str(keep.id)).drive_file_id
    fake_drive.files[post_folder_id]["trashed"] = True
    Keep.objects.filter(pk=keep.pk).update(title="Renamed")

    run = run_backup(circle, full=True)

    assert run.status == RunStatus.SUCCESS
    folder = fake_drive.path("2026", f"2026-03-14 Renamed ({str(keep.id)[:8]})", root=root_of(connection))
    assert folder["id"] != post_folder_id
    assert set(fake_drive.children(folder["id"])) == {"post.json", "01 IMG_1.jpg"}


def test_circle_folder_deleted_in_drive_starts_over_with_a_full_copy(fake_drive, connection, make_post, circle):
    make_post()
    run_backup(circle)
    old_root = root_of(connection)
    fake_drive.files[old_root]["trashed"] = True

    run = run_backup(circle)

    new_root = root_of(connection)
    assert new_root != old_root and run.full
    assert {"circle.json", "2026"} <= set(fake_drive.children(new_root))


def test_chosen_folder_gone_stops_the_backup(fake_drive, connection, make_post, circle):
    make_post()
    fake_drive.files[connection.folder_id]["trashed"] = True

    run = run_backup(circle)

    assert run.status == RunStatus.FAILED and run.error == "folder_missing"
    connection.refresh_from_db()
    assert connection.status == DriveConnectionStatus.FOLDER_MISSING


@pytest.mark.parametrize(
    ("error", "status"),
    [(TokenRevoked(), DriveConnectionStatus.REAUTH_REQUIRED), (DriveFull(), DriveConnectionStatus.DRIVE_FULL)],
)
def test_revoked_access_or_full_drive_pauses_the_backup(fake_drive, connection, make_post, circle, error, status):
    make_post()
    fake_drive.fail_with = error

    run = run_backup(circle)

    assert run.status == RunStatus.FAILED
    connection.refresh_from_db()
    assert connection.status == status


def test_rate_limit_keeps_the_run_open_for_a_retry(fake_drive, connection, make_post, circle):
    make_post()
    run = sync.start_run(circle.id)
    fake_drive.fail_with = DriveRateLimited()

    with pytest.raises(sync.RetryLater):
        sync.continue_run(run.pk)

    run.refresh_from_db()
    assert run.status == RunStatus.RUNNING
    fake_drive.fail_with = None
    assert sync.continue_run(run.pk) is False
    run.refresh_from_db()
    assert run.status == RunStatus.SUCCESS


def test_connector_no_longer_admin_stops_the_backup(fake_drive, connection, make_post, circle, member):
    CircleMembership.objects.filter(circle=circle, user=member).update(role="admin")
    CircleMembership.objects.filter(circle=circle, user=connection.connected_by).update(role="member")
    make_post()

    run = run_backup(circle)

    assert run.error == DriveConnectionStatus.CONNECTOR_NOT_ADMIN
    connection.refresh_from_db()
    assert connection.status == DriveConnectionStatus.CONNECTOR_NOT_ADMIN
    assert fake_drive.calls == []


def test_a_run_past_its_budget_continues_where_it_stopped(fake_drive, connection, make_post, circle, settings):
    for day in range(1, 5):
        make_post(title=f"Day {day}", when=at(2026, 4, day))
    run = sync.start_run(circle.id)
    with patch("mysite.backups.sync.time.monotonic", side_effect=[0.0] + [10**9] * 100):
        assert sync.continue_run(run.pk) is True
    run.refresh_from_db()
    assert run.counts["posts"] == 1 and run.status == RunStatus.RUNNING

    while sync.continue_run(run.pk):
        pass

    run.refresh_from_db()
    assert run.counts["posts"] == 4 and run.status == RunStatus.SUCCESS
    assert DriveBackupItem.objects.filter(kind=DriveItemKind.POST_JSON).count() == 4


def test_only_one_run_at_a_time_and_stale_runs_are_closed(connection, circle):
    first = sync.start_run(circle.id)
    assert sync.start_run(circle.id) is None
    DriveBackupRun.objects.filter(pk=first.pk).update(updated_at=timezone.now() - timedelta(hours=7))

    assert sync.start_run(circle.id) is not None
    first.refresh_from_db()
    assert first.error == "stale"


def test_a_long_run_still_making_progress_is_not_stale(connection, circle):
    run = sync.start_run(circle.id)
    DriveBackupRun.objects.filter(pk=run.pk).update(started_at=timezone.now() - timedelta(hours=30))

    assert sync.running_run(circle.id).pk == run.pk


def test_two_callers_racing_get_one_run(connection, circle):
    first = sync.start_run(circle.id)
    # The second caller checked before the first run existed.
    with patch("mysite.backups.sync.running_run", return_value=None):
        assert sync.start_run(circle.id) is None
    assert list(DriveBackupRun.objects.filter(circle=circle).values_list("pk", flat=True)) == [first.pk]


def test_media_missing_from_storage_is_counted_and_the_post_still_backed_up(
    fake_drive, connection, make_post, circle, storage
):
    keep = make_post()
    storage.objects.clear()

    run = run_backup(circle)

    assert run.counts["failed"] == 1
    connection.refresh_from_db()
    assert connection.last_error == "partial"
    assert DriveBackupItem.objects.filter(kind=DriveItemKind.POST_JSON, key=str(keep.id)).exists()


def test_paused_connection_runs_nothing(fake_drive, connection, make_post, circle):
    make_post()
    CircleDriveConnection.objects.filter(pk=connection.pk).update(status=DriveConnectionStatus.PAUSED)

    run = run_backup(circle)

    assert run.error == "not_active" and fake_drive.calls == []


def test_reactions_added_later_are_picked_up_incrementally(fake_drive, connection, make_post, member, circle):
    keep = make_post()
    first = run_backup(circle)
    DriveBackupRun.objects.filter(pk=first.pk).update(started_at=timezone.now() - timedelta(hours=1))
    Keep.objects.filter(pk=keep.pk).update(updated_at=timezone.now() - timedelta(hours=2))
    KeepReaction.objects.create(keep=keep, user=member, reaction_type="wow")

    run = run_backup(circle)

    assert run.counts["updated"] == 1


# -- review fixes: schedule, tags, restarts, disconnects, counts ---------------


def test_a_skipped_nightly_full_run_is_made_up_by_the_next_scheduled_run(fake_drive, connection, make_post, circle):
    make_post()
    first = run_backup(circle)
    assert first.full
    DriveBackupRun.objects.filter(pk=first.pk).update(finished_at=timezone.now() - timedelta(hours=25))

    assert run_backup(circle).full


def test_a_new_people_tag_is_picked_up_incrementally(fake_drive, connection, make_post, circle):
    keep = make_post()
    first = run_backup(circle)
    DriveBackupRun.objects.filter(pk=first.pk).update(started_at=timezone.now() - timedelta(hours=1))
    for model, field in ((Keep, "updated_at"), (KeepComment, "updated_at"), (KeepMedia, "created_at")):
        model.objects.filter(**({"pk": keep.pk} if model is Keep else {"keep": keep})).update(
            **{field: timezone.now() - timedelta(hours=2)}
        )
    KeepPerson.objects.filter(keep=keep).update(added_at=timezone.now() - timedelta(hours=2))
    KeepPerson.objects.create(keep=keep, person=Person.objects.create(circle=circle, name="Grandma Jo"))

    run = run_backup(circle)

    assert not run.full and run.counts["posts"] == 1 and run.counts["updated"] == 1


def test_circle_folder_deleted_during_a_full_run_gets_every_post(fake_drive, connection, make_post, circle, settings):
    make_post(title="First", when=at(2026, 1, 1))
    make_post(title="Second", when=at(2026, 2, 1))
    settings.DRIVE_BACKUP_RUN_BUDGET_SECONDS = 0  # one post per pass
    run = sync.start_run(circle.id, full=True)
    assert sync.continue_run(run.pk) is True  # the first post is in Drive
    fake_drive.files[root_of(connection)]["trashed"] = True
    while sync.continue_run(run.pk):
        pass

    year = fake_drive.children(root_of(connection))["2026"]["id"]
    assert len(fake_drive.children(year)) == 2


def test_disconnecting_during_a_run_stops_it_cleanly(fake_drive, connection, make_post, circle, monkeypatch):
    from mysite.backups import services

    make_post(title="First", when=at(2026, 1, 1))
    make_post(title="Second", when=at(2026, 2, 1))
    monkeypatch.setattr(sync, "BATCH_SIZE", 1)
    run = sync.start_run(circle.id, full=True)
    real = sync.CircleBackup.backup_keep_with_repair

    def back_up_then_disconnect(self, keep, root_id):
        outcome = real(self, keep, root_id)
        with patch("mysite.backups.services.google_oauth.revoke"):
            services.disconnect(CircleDriveConnection.objects.get(circle=circle))
        return outcome

    monkeypatch.setattr(sync.CircleBackup, "backup_keep_with_repair", back_up_then_disconnect)

    assert sync.continue_run(run.pk) is False

    run.refresh_from_db()
    assert run.status == RunStatus.FAILED and run.error == "disconnected"
    assert not DriveBackupItem.objects.filter(circle=circle).exists()


def test_pausing_during_a_run_stops_it_before_the_next_batch(fake_drive, connection, make_post, circle, monkeypatch):
    make_post(title="First", when=at(2026, 1, 1))
    make_post(title="Second", when=at(2026, 2, 1))
    monkeypatch.setattr(sync, "BATCH_SIZE", 1)
    run = sync.start_run(circle.id, full=True)
    real = sync.CircleBackup.backup_keep_with_repair

    def back_up_then_pause(self, keep, root_id):
        CircleDriveConnection.objects.filter(circle=circle).update(status=DriveConnectionStatus.PAUSED)
        return real(self, keep, root_id)

    monkeypatch.setattr(sync.CircleBackup, "backup_keep_with_repair", back_up_then_pause)

    assert sync.continue_run(run.pk) is False
    run.refresh_from_db()
    assert run.status == RunStatus.FAILED and run.counts["posts"] == 1


def test_posts_deleted_in_circles_dont_count_as_backed_up(fake_drive, connection, make_post, circle):
    make_post(title="Kept")
    gone = make_post(title="Gone", when=at(2026, 4, 1))
    run_backup(circle)
    gone.delete()
    Keep.objects.filter(circle=circle).update(updated_at=timezone.now())

    run_backup(circle)

    connection.refresh_from_db()
    assert connection.backed_up_posts == 1
