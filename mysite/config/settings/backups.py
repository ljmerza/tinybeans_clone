"""Circle backups: Google Drive backup, export and import.

Drive backup reuses the Google OAuth client that sign-in uses
(``GOOGLE_OAUTH_CLIENT_ID`` / ``GOOGLE_OAUTH_CLIENT_SECRET``); it asks for its
own, narrower consent (``drive.file``: only files and folders this app creates
or the admin picks). Each redirect URI below must also be an authorized
redirect URI on that Google OAuth client.

Only raw values are read here and nothing raises, like ``ai.py``: the Tinybeans
sync service imports these settings under its own env.
"""

import os


def _backup_positive_int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name) or default)
    except ValueError:
        return default
    return value if value > 0 else default


# Consent asked for when an admin connects Drive. drive.file keeps the app out of
# everything in the admin's Drive it didn't create (or the admin didn't pick).
GOOGLE_DRIVE_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/drive.file",
]

# The SPA route Google sends the admin back to: `<origin>/drive/callback`.
# Comma-separated; when unset, one per origin of OAUTH_ALLOWED_REDIRECT_URIS (see base.py).
GOOGLE_DRIVE_REDIRECT_URIS_RAW = os.environ.get("GOOGLE_DRIVE_REDIRECT_URIS", "")
DRIVE_CALLBACK_PATH = "/drive/callback"


def _get_google_drive_redirect_uris(raw: str, sign_in_redirect_uris: list) -> list:
    """The explicit list, else `<origin>/drive/callback` for each sign-in redirect URI's origin."""
    if raw.strip():
        return [item.strip() for item in raw.split(",") if item.strip()]
    origins = []
    for uri in sign_in_redirect_uris:
        scheme, _, rest = uri.partition("://")
        origin = f"{scheme}://{rest.split('/', 1)[0]}"
        if rest and origin not in origins:
            origins.append(origin)
    return [origin + DRIVE_CALLBACK_PATH for origin in origins]


# This will be set by base.py after OAUTH_ALLOWED_REDIRECT_URIS is available
# GOOGLE_DRIVE_REDIRECT_URIS = _get_google_drive_redirect_uris(GOOGLE_DRIVE_REDIRECT_URIS_RAW, ...)

# The Google Picker lets an admin pick an existing Drive folder. Both are needed
# (a browser API key and the Cloud project number); without them the admin names
# a new folder instead.
GOOGLE_PICKER_API_KEY = os.environ.get("GOOGLE_PICKER_API_KEY", "").strip()
GOOGLE_CLOUD_PROJECT_NUMBER = os.environ.get("GOOGLE_CLOUD_PROJECT_NUMBER", "").strip()

# A backup run works this long, then queues its own continuation.
DRIVE_BACKUP_RUN_BUDGET_SECONDS = _backup_positive_int("DRIVE_BACKUP_RUN_BUDGET_SECONDS", 15 * 60)
# Resumable upload chunk; Google needs a multiple of 256 KiB.
DRIVE_UPLOAD_CHUNK_BYTES = _backup_positive_int("DRIVE_UPLOAD_CHUNK_BYTES", 8 * 1024 * 1024)
DRIVE_REQUEST_TIMEOUT_SECONDS = _backup_positive_int("DRIVE_REQUEST_TIMEOUT_SECONDS", 120)

# Export zips are deleted from storage this many days after they are made.
CIRCLE_EXPORT_TTL_DAYS = _backup_positive_int("CIRCLE_EXPORT_TTL_DAYS", 7)
# Import is switched off until it is ready: it can't create missing child profiles yet, and trusts
# the author emails in the zip. Export always works. See _docs/features/google-drive-backup/.
CIRCLE_IMPORT_ENABLED = os.environ.get("CIRCLE_IMPORT_ENABLED", "").lower() in ("1", "true", "yes")
# Largest import zip accepted. The prod image's nginx caps request bodies on its own (docker/nginx.conf).
CIRCLE_IMPORT_MAX_BYTES = _backup_positive_int("CIRCLE_IMPORT_MAX_BYTES", 5 * 1024 * 1024 * 1024)
