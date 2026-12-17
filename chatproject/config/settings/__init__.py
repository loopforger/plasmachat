"""Environment-driven settings selector.

Selects production settings when DJANGO_ENV=production or when running on Render
(RENDER=true) with DEBUG not explicitly forced to True; otherwise loads local settings.
"""
import os

_env = os.environ.get("DJANGO_ENV", "").strip().lower()
if not _env:
    _is_render = os.environ.get("RENDER", "").strip().lower() == "true"
    _env = "production" if _is_render else "local"

if _env == "production":
    from .production import *  # noqa: F401, F403
else:
    from .local import *  # noqa: F401, F403
