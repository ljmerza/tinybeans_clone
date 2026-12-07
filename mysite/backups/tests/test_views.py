"""The circle backups API: who can use it, connecting, choosing a folder, pausing, disconnecting."""

from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import pytest

from mysite.backups import google_oauth
from mysite.backups.models import CircleDriveConnection, DriveBackupItem, DriveConnectionStatus, DriveItemKind
from mysite.circles.models import Circle

pytestmark = pytest.mark.django_db

REDIRECT = "http://localhost:3000/drive/callback"
BASE = "/api/users/circles/{}/backups/drive/"


def connect_result(email="ada@gmail.com", token="new-refresh"):
    return google_oauth.ConnectResult(
        refresh_token=token, access_token="at", email=email, granted_scopes=frozenset({"drive.file"})
    )


def start_and_callback(api_client, circle, user, result):
    api_client.force_authenticate(user)
    url = api_client.post(BASE.format(circle.id) + "connect/", {"redirect_uri": REDIRECT}, format="json").data[
        "auth_url"
    ]
    state = parse_qs(urlparse(url).query)["state"][0]
    with patch("mysite.backups.services.google_oauth.exchange_code", return_value=result):
        return api_client.post("/api/users/backups/drive/callback/", {"code": "c", "state": state}, format="json")


def test_members_get_403_and_outsiders_404(api_client, circle, member, outsider):
    api_client.force_authenticate(member)
    assert api_client.get(BASE.format(circle.id)).status_code == 403
    api_client.force_authenticate(outsider)
    assert api_client.get(BASE.format(circle.id)).status_code == 404


def test_status_before_connecting(api_client, circle, admin):
    api_client.force_authenticate(admin)
    data = api_client.get(BASE.format(circle.id)).data
    assert data == {"available": True, "connected": False, "picker": None}


def test_connecting_backs_up_into_a_default_folder_right_away(api_client, circle, admin, fake_drive, make_post):
    make_post()
    response = start_and_callback(api_client, circle, admin, connect_result())

    assert response.status_code == 200
    assert response.data == {"circle_id": circle.id, "status": DriveConnectionStatus.ACTIVE}
    connection = CircleDriveConnection.objects.get(circle=circle)
    assert connection.folder_name == "Circles backup"
    assert fake_drive.files[connection.folder_id]["parents"] == ["root"]
    # Celery runs eagerly in tests, so the first backup has already finished.
    assert connection.backed_up_posts == 1 and connection.root_folder_id
    assert connection.refresh_token == "new-refresh" and "new-refresh" not in connection._refresh_token_encrypted
    assert connection.connected_by == admin and connection.google_email == "ada@gmail.com"


def test_callback_refuses_a_state_from_another_admin(api_client, circle, admin, member):
    api_client.force_authenticate(admin)
    url = api_client.post(BASE.format(circle.id) + "connect/", {"redirect_uri": REDIRECT}, format="json").data[
        "auth_url"
    ]
    state = parse_qs(urlparse(url).query)["state"][0]
    api_client.force_authenticate(member)

    response = api_client.post("/api/users/backups/drive/callback/", {"code": "c", "state": state}, format="json")

    assert response.status_code == 400 and response.data["error"] == "backups.invalid_state"


def test_connect_refuses_an_unknown_redirect_uri(api_client, circle, admin):
    api_client.force_authenticate(admin)
    response = api_client.post(
        BASE.format(circle.id) + "connect/", {"redirect_uri": "https://evil.example/cb"}, format="json"
    )
    assert response.status_code == 400 and response.data["error"] == "backups.invalid_redirect_uri"


def test_reconnecting_the_same_account_keeps_the_folder_and_backs_up(api_client, circle, admin, connection):
    DriveBackupItem.objects.create(
        circle=circle, kind=DriveItemKind.FOLDER, key="year:2026", drive_file_id="x", name="2026", parent_id="r"
    )
    CircleDriveConnection.objects.filter(pk=connection.pk).update(status=DriveConnectionStatus.REAUTH_REQUIRED)
    with (
        patch("mysite.backups.services.tasks.start_backup") as start,
        patch("mysite.backups.services.google_oauth.revoke") as revoke,
    ):
        response = start_and_callback(api_client, circle, admin, connect_result(email="ADA@gmail.com"))

    assert response.data["status"] == DriveConnectionStatus.ACTIVE
    start.assert_called_once_with(circle.id, full=False)
    revoke.assert_not_called()
    assert DriveBackupItem.objects.filter(circle=circle).count() == 1


def test_connecting_another_account_starts_over_and_revokes_the_old_token(api_client, circle, admin, connection):
    DriveBackupItem.objects.create(
        circle=circle, kind=DriveItemKind.FOLDER, key="year:2026", drive_file_id="x", name="2026", parent_id="r"
    )
    old_folder = connection.folder_id
    with patch("mysite.backups.services.google_oauth.revoke") as revoke:
        response = start_and_callback(api_client, circle, admin, connect_result(email="other@gmail.com"))

    assert response.data["status"] == DriveConnectionStatus.ACTIVE
    revoke.assert_called_once_with("refresh-token")
    connection.refresh_from_db()
    assert connection.folder_id not in ("", old_folder) and connection.folder_name == "Circles backup"
    assert not DriveBackupItem.objects.filter(circle=circle, drive_file_id="x").exists()


def test_creating_a_folder_starts_the_first_full_backup(api_client, circle, admin, fake_drive, make_post):
    start_and_callback(api_client, circle, admin, connect_result())
    make_post()

    response = api_client.put(BASE.format(circle.id) + "folder/", {"create_name": "Family/Backups"}, format="json")

    assert response.status_code == 200
    assert response.data["folder"]["name"] == "Family Backups"
    assert response.data["status"] == DriveConnectionStatus.ACTIVE
    # Celery runs eagerly in tests, so the first backup has already finished.
    assert response.data["running"] is None and response.data["backed_up_posts"] == 1
    assert CircleDriveConnection.objects.get(circle=circle).root_folder_id


def test_picking_a_folder_that_is_not_a_folder_is_refused(api_client, circle, admin, fake_drive):
    start_and_callback(api_client, circle, admin, connect_result())
    file_id = fake_drive.upload_bytes("notes.txt", fake_drive.create_folder("x"), b"hi", "text/plain")

    response = api_client.put(BASE.format(circle.id) + "folder/", {"folder_id": file_id}, format="json")

    assert response.status_code == 400 and response.data["error"] == "backups.folder_not_usable"


def test_folder_needs_exactly_one_of_id_or_name(api_client, circle, admin, connection):
    api_client.force_authenticate(admin)
    url = BASE.format(circle.id) + "folder/"
    assert api_client.put(url, {}, format="json").status_code == 400
    assert api_client.put(url, {"folder_id": "a", "create_name": "b"}, format="json").status_code == 400


def test_picker_token_only_for_the_admin_who_connected(api_client, circle, admin, member, connection, fake_drive):
    api_client.force_authenticate(admin)
    assert api_client.post(BASE.format(circle.id) + "picker-token/").data == {"access_token": "fake-access-token"}

    from mysite.circles.models import CircleMembership

    CircleMembership.objects.filter(circle=circle, user=member).update(role="admin")
    api_client.force_authenticate(member)
    assert api_client.post(BASE.format(circle.id) + "picker-token/").status_code == 403


def test_sync_now_queues_a_run_and_refuses_a_second(api_client, circle, admin, connection):
    api_client.force_authenticate(admin)
    with patch("mysite.backups.services.tasks.start_backup", side_effect=[True, False]):
        assert api_client.post(BASE.format(circle.id) + "sync/").status_code == 202
        response = api_client.post(BASE.format(circle.id) + "sync/")
    assert response.status_code == 409 and response.data["error"] == "backups.run_in_progress"


def test_pause_and_resume(api_client, circle, admin, connection):
    api_client.force_authenticate(admin)
    assert api_client.put(BASE.format(circle.id), {"paused": True}, format="json").data["status"] == "paused"
    with patch("mysite.backups.services.tasks.start_backup") as start:
        assert api_client.put(BASE.format(circle.id), {"paused": False}, format="json").data["status"] == "active"
    start.assert_called_once_with(circle.id)


def test_resume_after_revoked_access_needs_a_reconnect(api_client, circle, admin, connection):
    CircleDriveConnection.objects.filter(pk=connection.pk).update(status=DriveConnectionStatus.REAUTH_REQUIRED)
    api_client.force_authenticate(admin)
    response = api_client.put(BASE.format(circle.id), {"paused": False}, format="json")
    assert response.status_code == 400 and response.data["error"] == "backups.reconnect_required"


def test_disconnect_revokes_and_forgets_but_leaves_drive_alone(api_client, circle, admin, connection):
    api_client.force_authenticate(admin)
    with patch("mysite.backups.services.google_oauth.revoke") as revoke:
        assert api_client.delete(BASE.format(circle.id)).status_code == 204
    revoke.assert_called_once_with("refresh-token")
    assert not CircleDriveConnection.objects.filter(circle=circle).exists()


def test_disconnect_skips_revoking_when_another_circle_uses_the_account(api_client, circle, admin, connection):
    other = Circle.objects.create(name="Second", created_by=admin)
    CircleDriveConnection.objects.create(circle=other, connected_by=admin, google_email="ada@gmail.com")
    api_client.force_authenticate(admin)
    with patch("mysite.backups.services.google_oauth.revoke") as revoke:
        assert api_client.delete(BASE.format(circle.id)).status_code == 204
    revoke.assert_not_called()


def test_status_says_who_connected_and_offers_the_picker_when_configured(
    api_client, circle, admin, member, connection, settings
):
    settings.GOOGLE_PICKER_API_KEY = "browser-key"
    settings.GOOGLE_CLOUD_PROJECT_NUMBER = "1234"
    api_client.force_authenticate(admin)
    data = api_client.get(BASE.format(circle.id)).data
    assert data["connected_by"] == {"id": admin.id, "name": "Ada Admin"} and data["is_connector"]
    assert data["picker"]["app_id"] == "1234"
    assert "refresh" not in str(data)


def test_choosing_a_folder_replaces_a_running_backup_with_a_full_one(api_client, circle, admin, connection, fake_drive):
    from mysite.backups import sync
    from mysite.backups.models import DriveBackupRun, RunStatus

    old = sync.start_run(circle.id)
    api_client.force_authenticate(admin)
    with patch("mysite.backups.services.tasks.backup_circle.delay") as queued:
        response = api_client.put(BASE.format(circle.id) + "folder/", {"create_name": "Elsewhere"}, format="json")

    assert response.status_code == 200
    old.refresh_from_db()
    assert old.status == RunStatus.FAILED and old.error == "superseded"
    new = DriveBackupRun.objects.get(circle=circle, status=RunStatus.RUNNING)
    assert new.full
    queued.assert_called_once_with(new.pk)


def test_status_says_what_the_admin_has_to_do(api_client, circle, admin, connection):
    api_client.force_authenticate(admin)
    CircleDriveConnection.objects.filter(pk=connection.pk).update(status=DriveConnectionStatus.FOLDER_MISSING)
    data = api_client.get(BASE.format(circle.id)).data
    assert (data["needs_folder"], data["needs_reconnect"]) == (True, False)
    CircleDriveConnection.objects.filter(pk=connection.pk).update(status=DriveConnectionStatus.REAUTH_REQUIRED)
    data = api_client.get(BASE.format(circle.id)).data
    assert (data["needs_folder"], data["needs_reconnect"]) == (False, True)


def test_connecting_again_reuses_the_default_folder_made_before(api_client, circle, admin, fake_drive):
    earlier = fake_drive.create_folder("Circles backup")

    start_and_callback(api_client, circle, admin, connect_result())

    assert CircleDriveConnection.objects.get(circle=circle).folder_id == earlier


def test_a_second_circle_shares_the_accounts_folder_even_after_a_rename(
    api_client, circle, admin, connection, fake_drive
):
    fake_drive.update_metadata(connection.folder_id, name="Our family")
    other = Circle.objects.create(name="Cousins", created_by=admin)

    start_and_callback(api_client, other, admin, connect_result(email="ada@gmail.com"))

    second = CircleDriveConnection.objects.get(circle=other)
    assert (second.folder_id, second.folder_name) == (connection.folder_id, "Our family")


def test_when_drive_refuses_the_default_folder_the_admin_chooses_one(api_client, circle, admin, fake_drive):
    from mysite.backups.drive import DriveError

    fake_drive.fail_with = DriveError("nope", 500)

    response = start_and_callback(api_client, circle, admin, connect_result())

    assert response.data["status"] == DriveConnectionStatus.NEEDS_FOLDER


def test_renaming_the_folder_keeps_the_backup_where_it_is(api_client, circle, admin, connection, fake_drive):
    api_client.force_authenticate(admin)

    response = api_client.patch(BASE.format(circle.id) + "folder/", {"name": "  Family/2026  "}, format="json")

    assert response.status_code == 200
    assert response.data["folder"] == {"id": connection.folder_id, "name": "Family 2026"}
    assert fake_drive.files[connection.folder_id]["name"] == "Family 2026"
    assert response.data["running"] is None and "create_folder" not in fake_drive.calls


def test_renaming_a_folder_gone_from_drive_is_refused(api_client, circle, admin, connection, fake_drive):
    fake_drive.files[connection.folder_id]["trashed"] = True
    api_client.force_authenticate(admin)

    response = api_client.patch(BASE.format(circle.id) + "folder/", {"name": "New"}, format="json")

    assert response.status_code == 400 and response.data["error"] == "backups.folder_not_usable"


def test_renaming_needs_a_name_and_an_admin(api_client, circle, admin, member, connection):
    api_client.force_authenticate(admin)
    assert api_client.patch(BASE.format(circle.id) + "folder/", {"name": " "}, format="json").status_code == 400
    api_client.force_authenticate(member)
    assert api_client.patch(BASE.format(circle.id) + "folder/", {"name": "x"}, format="json").status_code == 403
