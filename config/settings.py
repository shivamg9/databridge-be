"""Django settings for databridge-be.

Infrastructure settings come from the environment (see `.env.example` for every name and default).
Business settings (hold threshold, chunk size, retention...) live in `control.app_setting`; see apps/settings.
"""

from datetime import timedelta
from pathlib import Path

from .env import env_bool, env_int, env_list, env_str

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = env_str("DJANGO_SECRET_KEY")
DEBUG = env_bool("DJANGO_DEBUG", False)
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", ["localhost", "127.0.0.1", "backend"])
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS", [])

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "rest_framework",
    "drf_spectacular",
    "apps.common",
    "apps.accounts",
    "apps.audit",
    "apps.sources",
    "apps.batches",
    "apps.records",
    "apps.settings",
    "apps.orchestration",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {"context_processors": []},
    }
]

# PostgreSQL. Unqualified tables (Django's own and the control models) go to the `control` schema;
# the landing, staging, rejects and loaded models name their schema in db_table.
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "HOST": env_str("POSTGRES_HOST", "localhost"),
        "PORT": env_int("POSTGRES_PORT", 5432),
        "NAME": env_str("POSTGRES_DB", "databridge"),
        "USER": env_str("POSTGRES_USER", "databridge"),
        "PASSWORD": env_str("POSTGRES_PASSWORD"),
        "CONN_MAX_AGE": env_int("DB_CONN_MAX_AGE", 60),
        "OPTIONS": {
            "options": "-c search_path=control,public",
            "connect_timeout": env_int("DB_CONNECT_TIMEOUT", 10),
        },
        "TEST": {"NAME": env_str("POSTGRES_TEST_DB", "test_databridge")},
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_USER_MODEL = "accounts.User"
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.ScryptPasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
     "OPTIONS": {"min_length": env_int("PASSWORD_MIN_LENGTH", 12)}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

LANGUAGE_CODE = "en"
TIME_ZONE = env_str("TIME_ZONE", "Africa/Lagos")
USE_I18N = False
USE_TZ = True
STATIC_URL = "static/"

# --- REST framework: deny by default; every view declares the permission it needs ---------------
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework_simplejwt.authentication.JWTAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["apps.accounts.permissions.RolePermission"],
    "DEFAULT_PAGINATION_CLASS": "apps.common.pagination.PageNumberPagination",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "EXCEPTION_HANDLER": "apps.common.exceptions.exception_handler",
    "DEFAULT_THROTTLE_RATES": {"login": env_str("LOGIN_THROTTLE_RATE", "10/min")},
    "UNAUTHENTICATED_USER": None,
}
API_PAGE_SIZE = env_int("API_PAGE_SIZE", 8)
API_MAX_PAGE_SIZE = env_int("API_MAX_PAGE_SIZE", 100)

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=env_int("JWT_ACCESS_MINUTES", 30)),
    "REFRESH_TOKEN_LIFETIME": timedelta(hours=env_int("JWT_REFRESH_HOURS", 12)),
    "SIGNING_KEY": env_str("JWT_SIGNING_KEY", SECRET_KEY),
    "ALGORITHM": "HS256",
    "AUTH_HEADER_TYPES": ("Bearer",),
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "user_id",
    "UPDATE_LAST_LOGIN": True,
}

# --- Internal API used only by databridge-jobs -----------------------------------------------------
INTERNAL_SERVICE_TOKEN = env_str("INTERNAL_SERVICE_TOKEN")
INTERNAL_SERVICE_NAME = env_str("INTERNAL_SERVICE_NAME", "databridge-jobs")

# File store (S3 API; MinIO locally). The backend writes uploads; databridge-jobs only reads them.
FILE_STORE = {
    "endpoint": env_str("FILE_STORE_ENDPOINT", "http://localhost:9000"),
    "bucket": env_str("FILE_STORE_BUCKET", "databridge-uploads"),
    "access_key": env_str("FILE_STORE_ACCESS_KEY", ""),
    "secret_key": env_str("FILE_STORE_SECRET_KEY", ""),
    "region": env_str("FILE_STORE_REGION", "us-east-1"),
    "prefix": env_str("FILE_STORE_PREFIX", "uploads"),
    "part_size_mb": env_int("FILE_STORE_PART_SIZE_MB", 8),
    "connect_timeout": env_int("FILE_STORE_CONNECT_TIMEOUT_SECONDS", 5),
    "read_timeout": env_int("FILE_STORE_READ_TIMEOUT_SECONDS", 60),
    "retries": env_int("FILE_STORE_RETRIES", 3),
}
REJECTS_EXPORT_CHUNK_ROWS = env_int("REJECTS_EXPORT_CHUNK_ROWS", 2000)
REJECTS_EXPORT_SPOOL_BYTES = env_int("REJECTS_EXPORT_SPOOL_BYTES", 16 * 1024 * 1024)
FILE_UPLOAD_MAX_MEMORY_SIZE = env_int("FILE_UPLOAD_MAX_MEMORY_SIZE", 2621440)  # larger uploads go to a temp file
DATA_UPLOAD_MAX_MEMORY_SIZE = env_int("DATA_UPLOAD_MAX_MEMORY_SIZE", 2621440)

# Airflow REST API (Airflow 3: a JWT from POST /auth/token, then /api/v2).
# Rows read per database round trip when the batch hash is computed.
BATCH_HASH_CHUNK_ROWS = env_int("BATCH_HASH_CHUNK_ROWS", 2000)
# Longest destination answer excerpt stored with a send attempt (the jobs engine redacts and sizes it first).
RESPONSE_EXCERPT_MAX_CHARS = env_int("RESPONSE_EXCERPT_MAX_CHARS", 4096)

# Most corrections listed for one batch chain on the batch page.
CORRECTIONS_MAX_BATCHES = env_int("CORRECTIONS_MAX_BATCHES", 100)

AIRFLOW = {
    "base_url": env_str("AIRFLOW_API_URL", "http://localhost:8080"),
    "username": env_str("AIRFLOW_USERNAME", ""),
    "password": env_str("AIRFLOW_PASSWORD", ""),
    "ingest_dag_id": env_str("AIRFLOW_INGEST_DAG_ID", "cct_ingest"),
    "load_dag_id": env_str("AIRFLOW_LOAD_DAG_ID", "cct_load"),
    "retry_dag_id": env_str("AIRFLOW_RETRY_DAG_ID", "cct_retry"),
    # A load trigger still REQUESTED after this long is treated as lost (backend stopped mid-way) and retried.
    "load_trigger_grace_seconds": env_int("AIRFLOW_LOAD_TRIGGER_GRACE_SECONDS", 60),
    # Test only, keep 0: seconds between committing an approval and asking Airflow for cct_load. The chaos test
    # "backend killed between approval and trigger" sets it to stop the backend in that gap.
    "trigger_delay_seconds": env_int("AIRFLOW_TRIGGER_DELAY_SECONDS", 0),
    # Approved batches the reconciler looks at per call.
    "reconcile_batch_limit": env_int("AIRFLOW_RECONCILE_BATCH_LIMIT", 50),
    "connect_timeout": env_int("AIRFLOW_CONNECT_TIMEOUT_SECONDS", 5),
    "read_timeout": env_int("AIRFLOW_READ_TIMEOUT_SECONDS", 30),
    "retries": env_int("AIRFLOW_RETRIES", 3),
    "backoff_seconds": env_int("AIRFLOW_BACKOFF_SECONDS", 1),
    "max_backoff_seconds": env_int("AIRFLOW_MAX_BACKOFF_SECONDS", 30),
}

SPECTACULAR_SETTINGS = {
    "TITLE": "CCT DataBridge API",
    "DESCRIPTION": "Public API (/api/v1, JWT) for the console and internal API (/internal/v1, service token) for databridge-jobs.",
    "VERSION": "0.1.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
    "SCHEMA_PATH_PREFIX": r"/(api|internal)/v1",
    "ENUM_NAME_OVERRIDES": {
        "BatchStatusEnum": "apps.batches.status.Status",
        "MappingStatusEnum": "apps.sources.models.Mapping.Status",
        "JobRunStateEnum": "apps.orchestration.models.JobRun.State",
        "DeliveryStatusEnum": "apps.batches.models.NsrDelivery.Status",
        "DeliveryHouseholdStatusEnum": "apps.batches.models.NsrDeliveryHousehold.Status",
    },
    "APPEND_COMPONENTS": {
        "securitySchemes": {"serviceToken": {"type": "http", "scheme": "bearer", "description": "INTERNAL_SERVICE_TOKEN"}}
    },
}

# --- Logging: plain text to stdout. Never log secrets, tokens or record values. ---------------------
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": env_str("LOG_LEVEL", "INFO")},
}

if not DEBUG:
    SECURE_CONTENT_TYPE_NOSNIFF = True
    X_FRAME_OPTIONS = "DENY"
