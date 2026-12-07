"""Test settings for running unit tests."""

import os

os.environ.setdefault("DJANGO_DEBUG", "0")
os.environ.setdefault("DJANGO_ENVIRONMENT", "test")
os.environ.setdefault("DJANGO_SECRET_KEY", "test-secret-key")
os.environ.setdefault("TWOFA_ENCRYPTION_KEY", "5pK6Bm8rEICTnaRJvv0eQilwcmHeuTU1dRYrI-4VvEc=")
os.environ.setdefault("DJANGO_CSRF_TRUSTED_ORIGINS", "http://localhost:3000")
os.environ.setdefault("DJANGO_SECURE_SSL_REDIRECT", "0")

from mysite.project_logging import get_logging_config

from .base import *  # noqa: F401,F403

# Override email backend for tests
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"

# Disable Mailjet by default in tests
MAILJET_ENABLED = False
MAILJET_API_KEY = None
MAILJET_API_SECRET = None

# Use SQLite for tests (no PostgreSQL needed)
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

# Use in-memory cache for tests (instead of Redis)
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "unique-snowflake",
    }
}

# Configure Celery to run tasks synchronously in tests (no Redis needed)
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_BROKER_URL = "memory://"
CELERY_RESULT_BACKEND = "cache+memory://"

# Use faster password hashers for tests
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.MD5PasswordHasher",
]

# Disable logging during tests to reduce noise
LOGGING = get_logging_config(
    environment="test",
    log_level="WARNING",
    enable_console=False,
    enable_audit_console=False,
)

# Disable rate limiting and account lockouts during tests
RATELIMIT_ENABLE = False
TWOFA_RATE_LIMIT_WINDOW = 0
TWOFA_RATE_LIMIT_MAX = 0
# Force frontend base URL in tests to the expected value asserted by tests
ACCOUNT_FRONTEND_BASE_URL = "http://localhost:3000"
EMAIL_VERIFICATION_ENFORCED = False

TWOFA_LOCKOUT_THRESHOLD = 999999

# In-app AI off whatever the shell env says, so no test reaches a real model.
# Tests turn it on with the `settings` fixture and mock every HTTP call.
AI_BASE_URL = ""
AI_API_KEY = ""
AI_MODEL = ""

# Google OAuth test settings
GOOGLE_OAUTH_CLIENT_ID = "test-client-id.apps.googleusercontent.com"
GOOGLE_OAUTH_CLIENT_SECRET = "test-client-secret"
GOOGLE_OAUTH_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
]
OAUTH_ALLOWED_REDIRECT_URIS = [
    "http://localhost:3000/auth/google/callback",
    "http://localhost:3000/settings/account/google/callback",
]
OAUTH_STATE_EXPIRATION = 600  # 10 minutes in seconds
GOOGLE_DRIVE_REDIRECT_URIS = ["http://localhost:3000/drive/callback"]
GOOGLE_PICKER_API_KEY = ""
GOOGLE_CLOUD_PROJECT_NUMBER = ""

# Ensure template metadata is available during tests
from mysite.emails import templates as _emails_templates  # noqa: F401  (exposes EMAIL_TEMPLATE_FILES for loader)
