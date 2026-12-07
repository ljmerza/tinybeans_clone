"""In-memory stand-ins for Google Drive and MinIO used by the backups tests."""

from __future__ import annotations

import itertools
import os

from mysite.backups import drive as drive_module


class FakeDrive:
    """Just enough of ``DriveClient``: files with names, parents, contents and a trash flag."""

    def __init__(self):
        self.files: dict[str, dict] = {}
        self._ids = itertools.count(1)
        self.calls: list[str] = []
        self.fail_with: Exception | None = None

    def _check(self, call: str):
        self.calls.append(call)
        if self.fail_with is not None:
            raise self.fail_with

    def _new(self, name, parent, mime, content=None, app_properties=None) -> str:
        file_id = f"f{next(self._ids)}"
        self.files[file_id] = {
            "id": file_id,
            "name": name,
            "parents": [parent] if parent else [],
            "mimeType": mime,
            "content": content,
            "trashed": False,
            "appProperties": app_properties or {},
        }
        return file_id

    def _live(self, file_id) -> dict:
        meta = self.files.get(file_id)
        if meta is None or meta["trashed"]:
            raise drive_module.DriveNotFound(file_id, 404)
        return meta

    # -- the DriveClient interface ------------------------------------------

    def access_token(self) -> str:
        self._check("access_token")
        return "fake-access-token"

    def get(self, file_id, fields=""):
        self._check("get")
        meta = self.files.get(file_id)
        if meta is None:
            raise drive_module.DriveNotFound(file_id, 404)
        return dict(meta)

    def folder_usable(self, folder_id):
        self._check("folder_usable")
        meta = self._live(folder_id)
        if meta["mimeType"] != drive_module.FOLDER_MIME:
            raise drive_module.DriveNotFound(folder_id, 404)
        return dict(meta)

    def create_folder(self, name, parent_id=None, app_properties=None):
        self._check("create_folder")
        if parent_id:
            self._live(parent_id)
        # No parent: the top of My Drive, which Drive queries call "root".
        return self._new(name, parent_id or "root", drive_module.FOLDER_MIME, app_properties=app_properties)

    def find_child(self, parent_id, name, folder=None):
        self._check("find_child")
        for meta in self.files.values():
            if meta["trashed"] or parent_id not in meta["parents"] or meta["name"] != name:
                continue
            is_folder = meta["mimeType"] == drive_module.FOLDER_MIME
            if folder is None or folder == is_folder:
                return meta["id"]
        return None

    def update_metadata(self, file_id, *, name=None, add_parent=None, remove_parent=None):
        self._check("update_metadata")
        meta = self._live(file_id)
        if name:
            meta["name"] = name
        if remove_parent and remove_parent in meta["parents"]:
            meta["parents"].remove(remove_parent)
        if add_parent:
            self._live(add_parent)
            meta["parents"].append(add_parent)

    def upload_bytes(self, name, parent_id, data, mime_type, app_properties=None):
        self._check("upload_bytes")
        self._live(parent_id)
        return self._new(name, parent_id, mime_type, bytes(data), app_properties)

    def replace_bytes(self, file_id, data, mime_type):
        self._check("replace_bytes")
        self._live(file_id)["content"] = bytes(data)

    def upload_file(self, name, parent_id, path, mime_type, app_properties=None):
        self._check("upload_file")
        self._live(parent_id)
        with open(path, "rb") as handle:
            return self._new(name, parent_id, mime_type, handle.read(), app_properties)

    # -- helpers for assertions ---------------------------------------------

    def children(self, parent_id) -> dict[str, dict]:
        return {m["name"]: m for m in self.files.values() if parent_id in m["parents"] and not m["trashed"]}

    def path(self, *names, root) -> dict:
        """The file at ``root/names[0]/names[1]/...``."""
        current = {"id": root}
        for name in names:
            current = self.children(current["id"])[name]
        return current


class FakeStorage:
    """MinIO's surface that the backups and the keeps tasks touch, kept in a dict."""

    bucket_name = "test-bucket"

    class S3Error(Exception):
        pass

    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self._ids = itertools.count(1)

    def generate_storage_key(self, filename, content_hash=None):
        return f"keeps/test/{next(self._ids)}{os.path.splitext(filename)[1].lower()}"

    def get_file_content(self, key):
        if key not in self.objects:
            raise FileNotFoundError(key)
        return self.objects[key]

    def save(self, file_content, filename, content_type=None):
        key = self.generate_storage_key(filename)
        self.objects[key] = file_content
        return key

    def delete(self, key):
        self.objects.pop(key, None)
        return True

    def get_url(self, key, expires_in=3600):
        return f"https://cdn.test/{key}"

    # media_io calls these through the backend's MinIO client.
    @property
    def client(self):
        return self

    @property
    def url_client(self):
        return self

    def fget_object(self, bucket, key, path):
        if key not in self.objects:
            raise self.S3Error(key)
        with open(path, "wb") as handle:
            handle.write(self.objects[key])

    def fput_object(self, bucket_name, object_name, file_path, content_type=None):
        with open(file_path, "rb") as handle:
            self.objects[object_name] = handle.read()

    def presigned_get_object(self, bucket_name, object_name, expires=None, response_headers=None):
        return f"https://minio.test/{object_name}?signed"
