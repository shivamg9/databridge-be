"""Settings for pytest. Database settings come from .env (if present) or the environment; secrets used
only by the tests are fixed here so the tests never need real ones."""

import os
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
if ENV_FILE.exists():
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            if value:
                os.environ.setdefault(key.strip(), value.strip())

os.environ["DJANGO_SECRET_KEY"] = "test-only-secret-key-" + "x" * 40
os.environ["INTERNAL_SERVICE_TOKEN"] = "test-service-token-" + "y" * 30
os.environ["JWT_SIGNING_KEY"] = ""
os.environ.setdefault("POSTGRES_PASSWORD", "databridge")
os.environ.setdefault("POSTGRES_HOST", "localhost")
if os.environ["POSTGRES_HOST"] == "localhost":
    os.environ["POSTGRES_PORT"] = os.environ.get("POSTGRES_HOST_PORT", "5433")

from .settings import *  # noqa: E402,F403

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # fast hashing, tests only
