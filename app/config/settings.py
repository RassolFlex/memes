"""Настройки Django для проекта Каталог мемов (Этап 2 + Этап 3)."""
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

APP_DIR = Path(__file__).resolve().parent.parent
BASE_DIR = APP_DIR.parent

load_dotenv(BASE_DIR / ".env")
IS_TESTING = "test" in sys.argv


def env_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def env_list(name: str, default: list[str]) -> list[str]:
    val = os.getenv(name)
    if not val:
        return default
    return [x.strip() for x in val.split(",") if x.strip()]


DEBUG = env_bool("DEBUG", False)
LOCAL_MODE = env_bool("LOCAL_MODE", False)
LAUNCHED_VIA_BAT = env_bool("LAUNCHED_VIA_BAT", False)
AUTO_START_WORKER = False if IS_TESTING else env_bool("AUTO_START_WORKER", False)

SECRET_KEY = os.getenv("SECRET_KEY") or (
    "dev-local-insecure-secret-key-change-in-production" if (DEBUG or LOCAL_MODE) else ""
)
if not SECRET_KEY:
    raise RuntimeError("SECRET_KEY должен быть задан в переменных окружения при DEBUG=False")

ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", ["127.0.0.1", "localhost"])
CSRF_TRUSTED_ORIGINS = env_list(
    "CSRF_TRUSTED_ORIGINS",
    ["http://127.0.0.1:8765", "http://localhost:8765", "http://127.0.0.1:8000", "http://localhost:8000"],
)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "accounts",
    "catalog",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "config.middleware.JsonBodyLimitMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [APP_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"


def _build_database_config() -> dict:
    db_url = os.getenv("DATABASE_URL", "").strip()
    if db_url:
        parsed = urlparse(db_url)
        if parsed.scheme in ("postgres", "postgresql"):
            return {
                "ENGINE": "django.db.backends.postgresql",
                "NAME": parsed.path.lstrip("/"),
                "USER": parsed.username or "",
                "PASSWORD": parsed.password or "",
                "HOST": parsed.hostname or "127.0.0.1",
                "PORT": str(parsed.port or 5432),
                "CONN_MAX_AGE": 0 if IS_TESTING else env_int("DB_CONN_MAX_AGE", 60),
                "CONN_HEALTH_CHECKS": True,
            }
        if parsed.scheme == "sqlite":
            return {
                "ENGINE": "django.db.backends.sqlite3",
                "NAME": parsed.path or str(BASE_DIR / "db.sqlite3"),
            }

    engine = os.getenv("DB_ENGINE", "postgresql").strip().lower()
    if engine in ("sqlite", "sqlite3"):
        return {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": os.getenv("DB_NAME") or str(BASE_DIR / "db.sqlite3"),
        }

    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.getenv("DB_NAME", "memes_catalog"),
        "USER": os.getenv("DB_USER", "postgres"),
        "PASSWORD": os.getenv("DB_PASSWORD", "postgres"),
        "HOST": os.getenv("DB_HOST", "127.0.0.1"),
        "PORT": os.getenv("DB_PORT", "5432"),
        "CONN_MAX_AGE": 0 if IS_TESTING else env_int("DB_CONN_MAX_AGE", 60),
        "CONN_HEALTH_CHECKS": True,
    }


DATABASES = {"default": _build_database_config()}

AUTH_USER_MODEL = "accounts.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 6}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "ru-ru"
TIME_ZONE = "Europe/Moscow"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATICFILES_DIRS = [APP_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage" if not DEBUG else "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Сессии и безопасность cookie / заголовков
SESSION_COOKIE_AGE = 60 * 60 * 24 * 30  # 30 дней
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = env_bool("SESSION_COOKIE_SECURE", not DEBUG and not LOCAL_MODE)
CSRF_COOKIE_SECURE = env_bool("CSRF_COOKIE_SECURE", not DEBUG and not LOCAL_MODE)
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

TRUST_PROXY_HEADERS = env_bool("TRUST_PROXY_HEADERS", not DEBUG and not LOCAL_MODE)
if TRUST_PROXY_HEADERS:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    USE_X_FORWARDED_HOST = True

# Кэш (для rate-limit авторизации; на VPS можно заменить на Redis)
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "memes-catalog-cache",
    }
}
ENABLE_RATE_LIMIT = env_bool("ENABLE_RATE_LIMIT", not IS_TESTING)
AUTH_RATE_LIMIT_PER_MIN = env_int("AUTH_RATE_LIMIT_PER_MIN", 20)

# Хранилище медиа (media/YYYY/MM/мем.mp4), превью, загрузок и мягкой корзины
MEMES_MEDIA_ROOT = Path(os.getenv("MEMES_MEDIA_ROOT", str(BASE_DIR / "media"))).resolve()
MEMES_THUMBS_ROOT = Path(os.getenv("MEMES_THUMBS_ROOT", str(BASE_DIR / "_catalog" / "thumbs"))).resolve()
MEMES_UPLOADS_ROOT = Path(os.getenv("MEMES_UPLOADS_ROOT", str(BASE_DIR / "_uploads"))).resolve()
MEMES_TRASH_ROOT = Path(os.getenv("MEMES_TRASH_ROOT", str(BASE_DIR / "_trash"))).resolve()
MEMES_LEGACY_DIR = Path(os.getenv("MEMES_LEGACY_DIR", str(BASE_DIR / "_catalog"))).resolve()

# Лимиты загрузок, JSON API и фоновых задач
MAX_JSON_BODY_BYTES = env_int("MAX_JSON_BODY_BYTES", 256 * 1024)
MAX_UPLOAD_SIZE_MB = env_int("MAX_UPLOAD_SIZE_MB", 50)
MAX_UPLOAD_SIZE_BYTES = MAX_UPLOAD_SIZE_MB * 1024 * 1024
MAX_UPLOAD_DURATION_SEC = env_int("MAX_UPLOAD_DURATION_SEC", 120)
MAX_DOWNLOAD_FILESIZE_MB = env_int("MAX_DOWNLOAD_FILESIZE_MB", 150)

TASK_TIMEOUT_DOWNLOAD_SEC = env_int("TASK_TIMEOUT_DOWNLOAD_SEC", 600)
TASK_TIMEOUT_TRANSCRIBE_SEC = env_int("TASK_TIMEOUT_TRANSCRIBE_SEC", 300)
TASK_TIMEOUT_UPLOAD_SEC = env_int("TASK_TIMEOUT_UPLOAD_SEC", 300)
TASK_TIMEOUT_SCAN_SEC = env_int("TASK_TIMEOUT_SCAN_SEC", 3600)
ENABLE_WHISPER_ON_UPLOAD = env_bool("ENABLE_WHISPER_ON_UPLOAD", True)

DATA_UPLOAD_MAX_MEMORY_SIZE = max(10 * 1024 * 1024, MAX_UPLOAD_SIZE_BYTES + 2 * 1024 * 1024)
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024

# Опциональный Nginx X-Accel-Redirect для продакшена
NGINX_MEDIA_ACCEL_PREFIX = os.getenv("NGINX_MEDIA_ACCEL_PREFIX", "").rstrip("/")
NGINX_THUMBS_ACCEL_PREFIX = os.getenv("NGINX_THUMBS_ACCEL_PREFIX", "").rstrip("/")
NGINX_UPLOADS_ACCEL_PREFIX = os.getenv("NGINX_UPLOADS_ACCEL_PREFIX", "").rstrip("/")

DEFAULT_PAGE_SIZE = env_int("DEFAULT_PAGE_SIZE", 60)
MAX_PAGE_SIZE = env_int("MAX_PAGE_SIZE", 200)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "simple": {
            "format": "[{asctime}] {levelname} {name}: {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "simple",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": os.getenv("LOG_LEVEL", "INFO"),
    },
}
