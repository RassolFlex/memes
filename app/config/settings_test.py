"""Настройки для запуска автотестов без подключения к рабочей БД."""
import os

os.environ.setdefault("DEBUG", "True")
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("DB_ENGINE", "sqlite")

from .settings import *  # noqa: E402, F401, F403

DEBUG = True
SECRET_KEY = "test-secret-key"
ALLOWED_HOSTS = ["*"]
LOCAL_MODE = False
AUTO_START_WORKER = False
ENABLE_WHISPER_ON_UPLOAD = False
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
TRUST_PROXY_HEADERS = False
ENABLE_RATE_LIMIT = False

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.MD5PasswordHasher",
]

MIDDLEWARE = [m for m in MIDDLEWARE if "whitenoise" not in m.lower()]

LOGGING["loggers"] = {
    "django.request": {"handlers": ["console"], "level": "ERROR", "propagate": False},
}
