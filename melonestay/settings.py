import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

def _env_bool(name, default=False):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_list(name, default=None):
    value = os.getenv(name)
    if not value:
        return list(default or [])
    return [item.strip() for item in value.split(",") if item.strip()]


SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "django-insecure-melonestay-dev-key-change-in-production")

DEBUG = _env_bool("DEBUG", True)

ALLOWED_HOSTS = os.getenv(
    "ALLOWED_HOSTS",
    "demomelonestay.melone.in,127.0.0.1,localhost"
).split(",")

# Melone Stay stores its data in the shared main `melone` database, but every
# model pins an uppercase `MELONESTAY_*` table via Meta.db_table (see each app's
# models.py) so Melone tables are never created, altered, or read from here.
# django.contrib.contenttypes is intentionally not installed because Melone Stay
# has no generic relations/permissions; omitting it keeps the migration limited
# to the Melone Stay tables.
INSTALLED_APPS = [
    "melonestay.apps.MeloneStayConfig",
    "django.contrib.staticfiles",
    "corsheaders",
    "accounts",
    "staffs",
    "room_categories",
    "room_masters",
    "ota",
    "tax_master",
    "currency_master",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
]

CORS_ALLOWED_ORIGINS = _env_list(
    "CORS_ALLOWED_ORIGINS",
    ["http://localhost:5173", "http://127.0.0.1:5173"],
)

CORS_ALLOW_METHODS = [
    "DELETE",
    "GET",
    "PATCH",
    "POST",
    "PUT",
    "OPTIONS",
]

CORS_ALLOW_HEADERS = [
    "content-type",
    "authorization",
]

STATIC_URL = "/static/"

ROOT_URLCONF = "melonestay.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
            ],
        },
    },
]

WSGI_APPLICATION = "melonestay.wsgi.application"

# The default connection points at the existing main Melone server database.
# Melone Stay shares that database but keeps its objects under the uppercase
# `MELONESTAY_*` table prefix, so no Melone table is touched.
DATABASE_ENGINE = os.getenv("DB_ENGINE") or "django.db.backends.postgresql"
DATABASE_NAME = os.getenv("DB_NAME") or "melone"

DATABASES = {
    "default": {
        "ENGINE": DATABASE_ENGINE,
        "NAME": DATABASE_NAME,
        "USER": os.getenv("DB_USER") or "postgres",
        "PASSWORD": os.getenv("DB_PASSWORD", ""),
        "HOST": os.getenv("DB_HOST") or "localhost",
        "PORT": os.getenv("DB_PORT") or "5432",
    }
}
DATABASES["live_menu"] = {
    **DATABASES["default"],
    "ENGINE": os.getenv("LIVE_MENU_DB_ENGINE") or DATABASES["default"]["ENGINE"],
    "NAME": os.getenv("LIVE_MENU_DB_NAME") or DATABASES["default"]["NAME"],
    "USER": os.getenv("LIVE_MENU_DB_USER") or DATABASES["default"]["USER"],
    "PASSWORD": os.getenv(
        "LIVE_MENU_DB_PASSWORD",
        DATABASES["default"]["PASSWORD"],
    ),
    "HOST": os.getenv("LIVE_MENU_DB_HOST") or DATABASES["default"]["HOST"],
    "PORT": os.getenv("LIVE_MENU_DB_PORT") or DATABASES["default"]["PORT"],
}

DATABASE_ROUTERS = ["accounts.db_routers.MeloneStayUserRouter"]

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

JWT_SECRET_KEY = os.environ.get("JWT_SECRET_KEY", SECRET_KEY)
JWT_ACCESS_TOKEN_LIFETIME = 60 * 60 * 8

SUPERUSER_API_URL = "https://su.myimc.in/api/superusers/endpoint/MELONESTAY/CYKOWV0Z/"
SUPERUSER_API_TIMEOUT = 5

PROJECT_API_URL = "https://activate.imcbs.com/mobileapp/api/project/melonestay/"
PROJECT_API_TIMEOUT = 2

USER_MASTER_API_URL = "https://centralmastermanagement.imcbs.com/api/user-master/"
USER_MASTER_API_TIMEOUT = 10
USER_LOGIN_API_URL = "https://centralmastermanagement.imcbs.com/api/user-login/"
USER_LOGIN_API_TIMEOUT = 10

# Logging Configuration
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
        'file': {
            'class': 'logging.FileHandler',
            'filename': BASE_DIR / 'signup.log',
            'formatter': 'verbose',
        },
    },
    'loggers': {
        'accounts': {
            'handlers': ['console', 'file'],
            'level': 'INFO',
            'propagate': False,
        },
    },
}