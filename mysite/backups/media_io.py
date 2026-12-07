"""Moving originals between MinIO and local temp files without holding a whole video in memory.

The keeps storage backend reads whole files into memory (``get_file_content``),
which is fine for photos but not for 1 GB videos, so these use the MinIO
client's file calls when the backend has them. Temp files go under
``UPLOAD_TEMP_DIR``, which the web and worker containers share.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from typing import Iterator

from django.conf import settings

from mysite.keeps.storage import get_storage_backend


def temp_dir() -> str:
    path = os.path.join(settings.UPLOAD_TEMP_DIR, "backups")
    os.makedirs(path, exist_ok=True)
    return path


@contextlib.contextmanager
def temp_path(suffix: str = "") -> Iterator[str]:
    """A fresh temp file path, removed afterwards."""
    handle, path = tempfile.mkstemp(dir=temp_dir(), suffix=suffix)
    os.close(handle)
    try:
        yield path
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.remove(path)


def download_to_path(storage_key: str, path: str) -> None:
    """Copy a stored file to ``path``. ``FileNotFoundError`` when storage doesn't have it."""
    storage = get_storage_backend()
    client = getattr(storage, "client", None)
    if client is not None and hasattr(client, "fget_object"):
        try:
            client.fget_object(storage.bucket_name, storage_key, path)
            return
        except storage.S3Error as err:
            raise FileNotFoundError(storage_key) from err
    with open(path, "wb") as handle:
        handle.write(storage.get_file_content(storage_key))


def upload_path(path: str, storage_key: str, content_type: str) -> None:
    """Store the file at ``path`` under exactly ``storage_key``."""
    storage = get_storage_backend()
    storage.client.fput_object(
        bucket_name=storage.bucket_name, object_name=storage_key, file_path=path, content_type=content_type
    )


def download_url(storage_key: str, filename: str, expires_in: int = 3600) -> str | None:
    """A presigned link that downloads the file as ``filename``."""
    from datetime import timedelta

    storage = get_storage_backend()
    try:
        return storage.url_client.presigned_get_object(
            bucket_name=storage.bucket_name,
            object_name=storage_key,
            expires=timedelta(seconds=expires_in),
            response_headers={"response-content-disposition": f'attachment; filename="{filename}"'},
        )
    except storage.S3Error:
        return None


def delete(storage_key: str) -> None:
    with contextlib.suppress(Exception):
        get_storage_backend().delete(storage_key)
