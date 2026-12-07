"""Settings for the Smart Patient Health Companion API. All secrets come from env vars."""
from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent
env = environ.Env()
# Reads backend/.env first, then the repository-level .env (see .env.example).
for candidate in (BASE_DIR / ".env", BASE_DIR.parent / ".env"):
    if candidate.exists():
        environ.Env.read_env(candidate)

DEBUG = env.bool("DJANGO_DEBUG", default=True)
SECRET_KEY = env("DJANGO_SECRET_KEY", default="dev-only-insecure-key-change-me")
if not DEBUG and SECRET_KEY.startswith("dev-only"):
    raise RuntimeError("Set DJANGO_SECRET_KEY when DJANGO_DEBUG is false.")
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=["127.0.0.1", "localhost", "testserver"])

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "api",
]
MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = []
WSGI_APPLICATION = "config.wsgi.application"

# PostgreSQL when DATABASE_URL is set, otherwise a local SQLite file.
if env("DATABASE_URL", default=""):
    DATABASES = {"default": env.db("DATABASE_URL")}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / env("SQLITE_NAME", default="db.sqlite3"),
        }
    }
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
TIME_ZONE = env("TIME_ZONE", default="UTC")
USE_TZ = True
STATIC_URL = "static/"
MEDIA_ROOT = BASE_DIR / "media"
MEDIA_URL = "media/"  # files are NOT served from here; see DocumentDownloadView.

# CORS: only the local Flutter web dev origins by default.
CORS_ALLOWED_ORIGIN_REGEXES = env.list(
    "CORS_ALLOWED_ORIGIN_REGEXES",
    default=[r"^http://localhost:\d+$", r"^http://127\.0\.0\.1:\d+$"],
)
CORS_ALLOW_HEADERS = ["authorization", "content-type", "accept"]

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["api.authentication.FirebaseAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["api.permissions.IsVerifiedPatient"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": [
        "rest_framework.parsers.JSONParser",
        "rest_framework.parsers.MultiPartParser",
    ],
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.ScopedRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {"public": "60/min", "symptom": "30/min", "scan": "20/min"},
    "EXCEPTION_HANDLER": "api.errors.exception_handler",
    "UNAUTHENTICATED_USER": None,
}

# Firebase: tokens are verified against Google's public keys; only the project id is needed.
FIREBASE_PROJECT_ID = env("FIREBASE_PROJECT_ID", default="smart-patient-health")
# Test-only shortcut ("test:<uid>:<email>:<verified 0/1>" bearer tokens). Never enable in production.
AUTH_TEST_MODE = env.bool("AUTH_TEST_MODE", default=False)

# Uploads
MAX_UPLOAD_MB = env.int("MAX_UPLOAD_MB", default=10)
ALLOWED_UPLOAD_EXTENSIONS = [".pdf", ".png", ".jpg", ".jpeg", ".txt", ".doc", ".docx"]
DATA_UPLOAD_MAX_MEMORY_SIZE = 12 * 1024 * 1024

# Optional AI provider for the symptom checker. "none" = built-in rules only.
AI_PROVIDER = env("AI_PROVIDER", default="none")  # none | anthropic
ANTHROPIC_API_KEY = env("ANTHROPIC_API_KEY", default="")
AI_MODEL = env("AI_MODEL", default="claude-sonnet-5-5")
AI_TIMEOUT_SECONDS = env.int("AI_TIMEOUT_SECONDS", default=20)

PUBLIC_QR_BASE_URL = env("PUBLIC_QR_BASE_URL", default="http://127.0.0.1:8000/api/public/passport/")
