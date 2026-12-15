"""Django settings for the Society Cricket Auction system.

SQLite + in-memory Channels are the zero-config development defaults. Production
must use PostgreSQL, Redis, HTTPS, a strong SECRET_KEY, and OTP_MODE=brevo.
"""
from pathlib import Path
import os
import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent

# Tiny dependency-free .env loader for local setup. Existing environment values win.
def _load_env_file(path):
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)

_load_env_file(BASE_DIR / ".env")

def env_bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, "1" if default else "0").strip().lower() in {"1", "true", "yes", "on"}

SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-insecure-key-change-before-deployment")
DEBUG = env_bool("DEBUG", True)
ALLOWED_HOSTS = [host.strip() for host in os.environ.get("ALLOWED_HOSTS", "127.0.0.1,localhost,0.0.0.0,.e2b.app").split(",") if host.strip()]
CSRF_TRUSTED_ORIGINS = [origin.strip() for origin in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",") if origin.strip()]

INSTALLED_APPS = [
    "daphne",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "channels",
    "auction.apps.AuctionConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "society_auction.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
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
WSGI_APPLICATION = "society_auction.wsgi.application"
ASGI_APPLICATION = "society_auction.asgi.application"

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()

if DATABASE_URL:
    DATABASES = {
        "default": dj_database_url.parse(
            DATABASE_URL,
            conn_max_age=600,
            ssl_require=True,
        )
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / os.environ.get("DB_NAME", "db.sqlite3"),
            "OPTIONS": {"timeout": 20},
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-in"
TIME_ZONE = os.environ.get("TIME_ZONE", "Asia/Kolkata")
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = []
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"


STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_HTTPONLY = False
SESSION_COOKIE_SECURE = env_bool("SESSION_COOKIE_SECURE", not DEBUG)
CSRF_COOKIE_SECURE = env_bool("CSRF_COOKIE_SECURE", not DEBUG)
SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", not DEBUG)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
X_FRAME_OPTIONS = "SAMEORIGIN" if DEBUG else "DENY"

REDIS_URL = os.environ.get("REDIS_URL", "").strip()

from urllib.parse import urlparse

parsed_redis = urlparse(REDIS_URL)

print("========== REDIS DIAGNOSTIC ==========")
print("REDIS configured:", bool(REDIS_URL))
print("REDIS scheme:", repr(parsed_redis.scheme))
print("REDIS hostname present:", bool(parsed_redis.hostname))
print("REDIS port:", parsed_redis.port)
print("======================================")


if REDIS_URL:
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {"hosts": [REDIS_URL]},
        }
    }
else:
    CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}


OTP_MODE = os.environ.get(
    "OTP_MODE", "console" if DEBUG else "brevo"
).strip().lower()

OTP_EXPIRY_SECONDS = int(
    os.environ.get("OTP_EXPIRY_SECONDS", "300")
)

# Brevo email OTP configuration
OTP_BREVO_API_KEY = os.environ.get("OTP_BREVO_API_KEY", "")
OTP_EMAIL_SENDER = os.environ.get("OTP_EMAIL_SENDER", "")
OTP_EMAIL_SENDER_NAME = os.environ.get(
    "OTP_EMAIL_SENDER_NAME", "Society Cricket Auction"
)


if not DEBUG:
    if SECRET_KEY == "dev-only-insecure-key-change-before-deployment" or len(SECRET_KEY) < 50:
        raise RuntimeError("Set a strong SECRET_KEY (at least 50 characters) before production deployment.")
    if not DATABASE_URL:
        raise RuntimeError("Production requires DATABASE_URL. SQLite is for local development only.")
    
    if DATABASES["default"]["ENGINE"] != "django.db.backends.postgresql":
        raise RuntimeError("Production requires PostgreSQL.")
    if not REDIS_URL:
        raise RuntimeError("Production requires REDIS_URL; the in-memory Channels layer is development-only.")
    if OTP_MODE == "console":
        raise RuntimeError("OTP_MODE=console is development-only.")

    if OTP_MODE == "brevo":
        if not (OTP_BREVO_API_KEY and OTP_EMAIL_SENDER):
            raise RuntimeError("Configure Brevo email OTP credentials before production deployment.")
    SECURE_HSTS_SECONDS = 60 * 60 * 24 * 30
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = "same-origin"

# Development OTP is intentionally explicit. It is blocked above in production.
if OTP_MODE not in {"console", "brevo"}:
    raise RuntimeError("OTP_MODE must be 'console' or 'brevo'.")