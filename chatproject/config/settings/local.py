"""Local development settings (no Docker required)."""
from .base import *  # noqa: F401, F403
from .base import _env_bool, _env_list

DEBUG = _env_bool("DEBUG", default=True)
ALLOWED_HOSTS = _env_list("ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]")

# Avoid manifest lookup failures during local dev when static files are uncollected.
STORAGES = {
    **STORAGES,
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

# Local HTTP cookies
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
