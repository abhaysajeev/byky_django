"""Settings for the BYKY rebuild.

One settings module, driven by environment variables. `.env` is read for local
development; in Docker the variables come from the compose file.
"""

import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(name, default=False):
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def env_list(name, default=""):
    return [v.strip() for v in os.environ.get(name, default).split(",") if v.strip()]


# --- Core -------------------------------------------------------------------

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-only-insecure-key")
DEBUG = env_bool("DJANGO_DEBUG", True)
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,drone-scarcity-nectar.ngrok-free.dev")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --- Applications -----------------------------------------------------------

DJANGO_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.humanize",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Registers the index-expression wrappers (OpClass) that the fare app's
    # exclusion constraints render; ArrayField alone never needed it.
    "django.contrib.postgres",
]

THIRD_PARTY_APPS = [
    "channels",
    "rest_framework",
    "drf_spectacular",
    "drf_spectacular_sidecar",
]

# Project apps. One per module, added as each module is built
# (portal -> company -> crew -> fleet -> rental -> devices -> ...).
LOCAL_APPS = [
    "core",
    "theme",
    "apps.company",
    "apps.portal",
    "apps.devices",
    "apps.crew",
    "apps.fleet",
    "apps.fare",
    "apps.rental",
    "apps.discount",
    "apps.reports",
    "apps.monitoring",
    "apps.sync",
    "apps.photos",
    "apps.notifications",
    "apps.tracking",
    "apps.targets",
    "apps.incentives",
    "apps.integrations",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

# django.contrib.auth is deliberately absent: this project has its own
# permission model (see design/rbac.md). The custom user extends
# AbstractBaseUser only, which needs no auth app installed.

MIDDLEWARE = [
    "django.middleware.gzip.GZipMiddleware",
    # Right after GZip, so it sees each reply uncompressed; logs /api/v1/ calls.
    "apps.monitoring.middleware.RequestLogMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "core.middleware.CurrentUserMiddleware",
    "core.middleware.CompanyTimezoneMiddleware",
    "core.middleware.MoneyMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.messages.context_processors.messages",
                "theme.context_processors.sidebar_menu",
                "theme.context_processors.alert_feed",
                "theme.context_processors.cookie_names",
            ],
            "libraries": {"theme": "theme.templatetags.theme"},
            # The ported sidebar templates use these filters with no {% load %},
            # exactly as in the wireframe. Without this every page fails to render.
            "builtins": [
                "django.templatetags.static",
                "theme.templatetags.theme",
            ],
        },
    },
]

# Exposed as settings.TEMPLATE_CONFIG / settings.THEME_VARIABLES for the theme helpers.
from theme.template_config import TEMPLATE_CONFIG, THEME_VARIABLES  # noqa: E402,F401

# --- Database ---------------------------------------------------------------

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("POSTGRES_DB", "byky"),
        "USER": os.environ.get("POSTGRES_USER", "byky"),
        "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "byky"),
        "HOST": os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        "PORT": os.environ.get("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": 60,
    }
}

AUTH_USER_MODEL = "core.User"

# --- Sessions ---------------------------------------------------------------
# Web sign-in is a Django session; there is no idle timeout (design/03-login.md
# decision 3) and no "remember me" (decision 7), so the cookie dies with the
# browser.

SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"

# dev, qa and live share one IP (ports 8008 / 8007 / 8009), and a browser sends
# a cookie to every port of a host. Under one name, signing in to one copy
# overwrote the other's session -- going back to qa after live logged you out.
# So each copy names its own cookies; docker-compose.qa.yml passes the copy's
# COMPOSE_PROJECT (byky_f_qa_sessionid, ...). Unset (local, tests): Django's.
COOKIE_PREFIX = os.environ.get("DJANGO_COOKIE_PREFIX", "").strip()
SESSION_COOKIE_NAME = f"{COOKIE_PREFIX}_sessionid" if COOKIE_PREFIX else "sessionid"
CSRF_COOKIE_NAME = f"{COOKIE_PREFIX}_csrftoken" if COOKIE_PREFIX else "csrftoken"

# Not simply `not DEBUG`: a deployment can have DEBUG=False before it has TLS
# in front of it (this project's first QA pass -- IP:port, no domain/cert
# yet). A Secure cookie over plain HTTP is silently dropped by the browser,
# not degraded -- that would look like login working, then every session
# instantly vanishing. Explicit env var, defaulting to the old `not DEBUG`
# behaviour so nothing changes for an already-TLS'd deployment that doesn't
# set it.
FORCE_HTTPS = env_bool("DJANGO_FORCE_HTTPS", not DEBUG)
SESSION_COOKIE_SECURE = FORCE_HTTPS
CSRF_COOKIE_SECURE = FORCE_HTTPS
SECURE_SSL_REDIRECT = FORCE_HTTPS
if FORCE_HTTPS:
    # This project sits behind a reverse proxy (whatever terminates TLS --
    # host nginx, Caddy, etc.) that forwards plain HTTP internally; without
    # this, Django can't tell the original request was HTTPS and the redirect
    # above loops forever.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    # Off by default even under TLS: HSTS is heavily cached by browsers and a
    # mistake here is hard to undo for real visitors. Turn on deliberately
    # once TLS is confirmed stable, not as part of this switch.
    SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_HSTS_SECONDS", "0"))

# --- API --------------------------------------------------------------------

REST_FRAMEWORK = {
    # SimpleJWT's JWTAuthentication is not listed: its module imports
    # django.contrib.auth.models, which cannot load without that app installed
    # (see INSTALLED_APPS). How the apps' bearer tokens are checked is decided
    # with the login API (design/03-login.md section 6.2). Until then no API
    # takes a token, and the default stays IsAuthenticated -- closed, not open.
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    # Every API reply, errors included, in the {code, message, data} envelope.
    "EXCEPTION_HANDLER": "core.api.exception_handler",
    # drf-spectacular's introspecting AutoSchema, not DRF's own (which only
    # produces the old CoreAPI schema format). Every /api/v1/ view still
    # needs its own @extend_schema (core/schema.py) -- these views answer
    # with plain dicts, not serializers, so there is nothing to auto-detect
    # a response shape from without it.
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    # DRF's default is django.contrib.auth's AnonymousUser, and that app is not
    # installed -- importing it would fail on every call without a token.
    "UNAUTHENTICATED_USER": None,
    "DEFAULT_THROTTLE_RATES": {
        "update_check": "60/minute",
        # A waiting tablet polls once a minute; these leave room for retries.
        "registration_ip": "30/minute",
        "registration_installation": "12/minute",
        # Below the 15-attempt/5-minute account lockout (apps/portal/auth.py),
        # so a real person mistyping a password is never the one who hits
        # this first -- it only blunts brute force spread across usernames.
        "app_login": "10/minute",
        # Refresh is meant to be called often and automatically; this only
        # stops a runaway or broken client, not real traffic.
        "app_refresh": "30/minute",
        # Called before login as often as after, so it needs its own room --
        # not shared with app_login/app_refresh, which imply a session exists.
        "server_time_ip": "60/minute",
        "server_time_installation": "30/minute",
    },
    # Proxies in front of Django. 0 = trust only the connection's own address,
    # so a client cannot pick its throttle bucket with X-Forwarded-For. Set it
    # to the number of proxies in production, or every tablet shares one bucket.
    # docker-compose.qa.yml sets 1 (nginx). The request log and the session
    # audit read the same setting (core/network.py).
    "NUM_PROXIES": int(os.environ.get("DJANGO_NUM_PROXIES", "0")),
}

# --- API documentation (drf-spectacular) -------------------------------------
#
# Serves the OpenAPI schema and a Swagger UI page for every /api/v1/ endpoint,
# generated from the @extend_schema decorators on the views themselves
# (core/schema.py has the shared building blocks) -- so this project's own
# design/*.md handouts and the live Swagger page are built from the same
# examples, rather than the handout being retyped by hand each time the app
# team needs it.
SPECTACULAR_SETTINGS = {
    "TITLE": "BYKY App API",
    "DESCRIPTION": (
        "The contract for the operator, manager and employee apps. Every reply "
        "is {code, message, data} (see the 200/4xx examples per endpoint) -- "
        "the app switches on `code`, never on `message`. Design reasoning and "
        "the source proc each rule replaces live in design/ alongside the code, "
        "not here; this page is the request/response contract only."
    ),
    "VERSION": "1.0.0",
    # This project has no "list installed apps" schema use case (no
    # ModelViewSets, no browsable API forms) -- only the hand-annotated
    # /api/v1/ views matter, so nothing outside them is worth generating.
    "SCHEMA_PATH_PREFIX": r"/api/v1",
    # Every {app} URL is one Django view serving 2-3 channels with different
    # response shapes (operator vs employee login, for one) -- component
    # names would otherwise collide across them.
    "COMPONENT_SPLIT_REQUEST": True,
    # Assets served locally via drf-spectacular-sidecar + WhiteNoise, not a
    # jsdelivr/unpkg CDN call every time someone opens the docs page.
    "SWAGGER_UI_DIST": "SIDECAR",
    "SWAGGER_UI_FAVICON_HREF": "SIDECAR",
    "REDOC_DIST": "SIDECAR",
    # The raw schema at /api/schema/ is for tooling (codegen, Postman import),
    # not a page anyone opens by hand -- keep it out of its own UI listing.
    "SERVE_INCLUDE_SCHEMA": False,
    "SORT_OPERATIONS": False,
    # Two different choice sets are both called `kind`: a payment's and a request's.
    "ENUM_NAME_OVERRIDES": {
        "PaymentKindEnum": "apps.rental.models.PaymentKind",
        "OrderRequestKindEnum": "apps.rental.models.OrderRequestKind",
        # The request lists' kinds: the order-request kinds + credit_note, card_discount.
        "RequestListKindEnum": "apps.rental.requests.LIST_KINDS",
        # The two "status" filters: Team Attendance tabs, and leave tabs (all + LeaveStatus).
        "TeamAttendanceStatusEnum": "apps.crew.services.TeamStatus.CHOICES",
        "LeaveStatusFilterEnum": "apps.crew.serializers.LEAVE_STATUS_FILTER",
        # Asset-check "status" (apps/fleet): the serializers offer bare values.
        "AssetCheckStatusEnum": "apps.fleet.models.AssetCheckStatus.values",
        # The manager targets calls' "kind": sales | customers (apps/targets/api.py).
        "TargetKindEnum": "apps.targets.models.TargetKind.values",
    },
}

# Lifetimes from design/03-login.md section 6.2.
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(days=5),        # unused copy; apps/portal/jwt.py decides
    "REFRESH_TOKEN_LIFETIME": timedelta(days=30),
    "ROTATE_REFRESH_TOKENS": True,
    "UPDATE_LAST_LOGIN": False,
    "SIGNING_KEY": SECRET_KEY,
}

# --- Internationalisation ---------------------------------------------------

LANGUAGE_CODE = "en-us"
TIME_ZONE = os.environ.get("DJANGO_TIME_ZONE", "Asia/Dubai")
USE_I18N = True
USE_TZ = True

# --- Static and media -------------------------------------------------------

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
WHITENOISE_MAX_AGE = 31536000
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
    # Photos from the apps (apps/photos). Private: never under MEDIA_URL; read
    # only through apps/photos/views.py after a permission check. Local disk
    # now (the FTP folder on the VPS, docs/deployments.md); object storage
    # later is this entry's BACKEND and OPTIONS only.
    "photos": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
        "OPTIONS": {"location": MEDIA_ROOT / "photos", "base_url": None},
    },
}

# Map tiles need a referer; Django's default strips it (see CLAUDE.md, Maps).
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {"class": "logging.StreamHandler"},
        # ERROR and above also land in the Error Logs screen, with the request,
        # user and device they happened under (apps/monitoring/handlers.py).
        "database": {"class": "apps.monitoring.handlers.DatabaseErrorHandler", "level": "ERROR"},
    },
    "root": {"handlers": ["console", "database"], "level": "INFO"},
}

# -- Request and error logs (apps/monitoring) ------------------------------------
# Written by a background thread in batches, so a device call never waits on
# its own log row (apps/monitoring/writer.py). Tests write inline instead.
MONITORING_SYNC = False
MONITORING_QUEUE_SIZE = 10_000          # records held before new ones are dropped
MONITORING_BATCH_SIZE = 200             # records per bulk insert
MONITORING_FLUSH_SECONDS = 1.0          # longest a record waits in the queue
MONITORING_BODY_LIMIT = 64 * 1024       # bytes kept of each request/response body
MONITORING_REQUEST_DAYS = int(os.environ.get("MONITORING_REQUEST_DAYS", 30))
MONITORING_ERROR_DAYS = int(os.environ.get("MONITORING_ERROR_DAYS", 90))
MONITORING_PURGE_HOURS = 6              # how often the writer clears expired rows

# -- ERPNext integration (apps/integrations, design/10-erpnext-integration.md) ------
# ERPNext posts to /api/v1/integrations/erpnext/<slug> with a bearer token
# (`manage.py erpnext_token create <label>`). Optional: an IP allow-list
# (addresses or CIDR networks, comma separated; empty = any) and a signing
# secret shared with byky_app's RMS Settings (empty = signatures not checked).
ERPNEXT_ALLOWED_IPS = env_list("ERPNEXT_ALLOWED_IPS")
ERPNEXT_SIGNING_SECRET = os.environ.get("ERPNEXT_SIGNING_SECRET", "")
ERPNEXT_MAX_BODY = 256 * 1024           # bytes; larger bodies are answered 413
# RMS -> ERPNext (byky_app.rms_inbound): base URL of the ERPNext site and the
# integration user's API key / secret. Empty base URL = sending is off.
ERPNEXT_BASE_URL = os.environ.get("ERPNEXT_BASE_URL", "").rstrip("/")
ERPNEXT_API_KEY = os.environ.get("ERPNEXT_API_KEY", "")
ERPNEXT_API_SECRET = os.environ.get("ERPNEXT_API_SECRET", "")
# Frappe keeps `modified` as the ERPNext server's local time, with no zone in
# it; this is that zone (to confirm with the ERPNext developer). Used to order
# messages for one record (design §20).
ERPNEXT_TIMEZONE = os.environ.get("ERPNEXT_TIMEZONE", "Asia/Dubai")

# -- Parked sync calls (apps/sync) --------------------------------------------------
# Resolved and dismissed issues are deleted this long after they were finished,
# by the same 6-hourly purge; open ones are never deleted.
SYNC_ISSUE_DAYS = int(os.environ.get("SYNC_ISSUE_DAYS", 45))

# -- A copy of every device request for the central log server ---------------------
# (the log-ingestion project: its own dashboards, its own retention). Sent from
# its own thread after the row is saved here (apps/monitoring/shipper.py); off
# unless both are set. The key is the project's ingest key on that server.
LOG_INGEST_URL = os.environ.get("LOG_INGEST_URL", "")          # e.g. https://logs.example.net/ingest/batch
LOG_INGEST_KEY = os.environ.get("LOG_INGEST_KEY", "")
LOG_INGEST_QUEUE_SIZE = 5_000           # rows waiting to be sent before new ones are dropped
LOG_INGEST_BATCH_BYTES = 4 * 1024 * 1024  # under the log server's 8 MB body limit
LOG_INGEST_TIMEOUT = 5                  # seconds per POST
# Which copy sends the logs (qa / dev, docs/deployments.md): carried in every
# log as log.environment, for the log viewer's qa | dev switch. Empty = not sent.
LOG_ENVIRONMENT = os.environ.get("LOG_ENVIRONMENT", "")


# -- Photos (apps/photos) -------------------------------------------------------------
# The device compresses (JPEG, long side 1280-1600 px, EXIF removed); the
# server only checks. Nothing is re-encoded except the two previews.
PHOTO_MAX_BYTES = 1024 * 1024               # 1 MB
PHOTO_MIN_LONG_SIDE = 1000                  # px: below this a card is not readable
PHOTO_MAX_PIXELS = 24_000_000               # refuse oversized ("decompression bomb") images
PHOTO_UNATTACHED_HOURS = 48                 # an upload no request took is deleted after this
# How a checked photo is sent: "nginx" (X-Accel-Redirect from an internal
# location, deploy/nginx/qa.conf) on the deployments, "django" (the app sends
# the file itself) locally and in tests.
PHOTO_SERVE = os.environ.get("PHOTO_SERVE", "django")

# -- Celery (config/celery.py) ----------------------------------------------------------
from celery.schedules import crontab  # noqa: E402  (beside the settings it is used by)

# -- Live updates (core/realtime.py) -----------------------------------------------------
# Pages that update themselves (Rental -> Live Monitoring) listen on a websocket
# served by the `realtime` container; the app publishes through Redis (database
# 1, beside Celery's 0). In-memory -- one process only -- when DEBUG, so tests
# and CI need no Redis; local compose sets REALTIME_LAYER=redis.
REALTIME_LAYER = os.environ.get("REALTIME_LAYER", "memory" if DEBUG else "redis")
CHANNEL_LAYERS = {
    "default": {"BACKEND": "channels.layers.InMemoryChannelLayer"} if REALTIME_LAYER == "memory" else {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {"hosts": [os.environ.get("REALTIME_REDIS_URL", "redis://redis:6379/1")], "expiry": 30},
    },
}
# Where the browser connects. Empty: this site's own /ws/ (nginx sends it to
# `realtime`). Local compose points it at the realtime container's own port.
REALTIME_WS_URL = os.environ.get("REALTIME_WS_URL", "")

CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", "redis://redis:6379/0")
CELERY_TASK_IGNORE_RESULT = True            # no result backend: nothing waits on a task's return
CELERY_TASK_ALWAYS_EAGER = os.environ.get("CELERY_TASK_ALWAYS_EAGER", "0") == "1"
CELERY_TIMEZONE = TIME_ZONE
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_ACKS_LATE = True                # a task cut off by a restart runs again
CELERY_BROKER_CONNECTION_RETRY_ON_STARTUP = True
CELERY_BEAT_SCHEDULE = {
    "photos-purge-unattached": {"task": "apps.photos.tasks.purge_unattached", "schedule": crontab(hour=3, minute=15)},
    # A preview the upload could not queue (Redis down) is made here instead.
    "photos-missing-previews": {"task": "apps.photos.tasks.make_missing_previews", "schedule": crontab(minute=40)},
    # Cart holds that expired or whose tablet signed out (apps/rental/holds.py).
    # Reads already ignore them; this keeps the one-open-hold index tidy.
    "rental-release-stale-holds": {"task": "apps.rental.tasks.release_stale_holds",
                                   "schedule": crontab(minute="*/5")},
    # Notifications the change could not queue (Redis down), and retries due.
    "notifications-send-due": {"task": "apps.notifications.tasks.send_due", "schedule": crontab()},
    "notifications-purge": {"task": "apps.notifications.tasks.purge", "schedule": crontab(hour=3, minute=45)},
    # Each target's required amount for the day, frozen soon after the business day starts.
    "targets-freeze-due": {"task": "apps.targets.tasks.freeze_due", "schedule": crontab(minute="*/15")},
    # Punch-ins nobody closed, closed soon after each company's business day starts.
    # A punch-in also closes them itself, so a missed run never blocks anyone.
    "crew-auto-close": {"task": "apps.crew.tasks.auto_close_due", "schedule": crontab(minute="*/15")},
    # Duty ended, still punched in: one push, 15 minutes after the rostered shift end.
    "crew-punch-out-reminders": {"task": "apps.crew.tasks.punch_out_reminders_due",
                                 "schedule": crontab(minute="*/5")},
    # ERPNext messages not yet prepared (broker down), and waiting / problem ones
    # whose parents may have arrived since (design §20).
    "fleet-transfer-release-sweep": {"task": "apps.fleet.tasks.transfer_sweep", "schedule": crontab(minute="*/5")},
    "integrations-prepare-sweep": {"task": "apps.integrations.tasks.prepare_sweep",
                                   "schedule": crontab(minute="*/5")},
}

# -- Push notifications (apps/notifications) ---------------------------------------------
# The Firebase service-account key file for this deployment (one Firebase
# project per environment). Kept on the server, never in the repository;
# unset = nothing is sent and rows end "skipped" (Firebase not set up yet).
FCM_CREDENTIALS_FILE = os.environ.get("FCM_CREDENTIALS_FILE", "")
PUSH_TTL_SECONDS = 12 * 3600       # Google drops an alert the phone has not received by then
PUSH_MAX_ATTEMPTS = 5              # on Firebase being busy or down
PUSH_KEEP_DAYS = 90

# -- Antenna Tracking (apps/tracking, design/07-tracking.md) -----------------------------
# Off unless the environment turns it on: the gateway then refuses readers and
# the engine idles, so a deploy with these unset changes nothing.
TRACKING_ENABLED = env_bool("TRACKING_ENABLED", False)
# capture = store every frame as received and ACK (P0); write = store the reads.
TRACKING_MODE = os.environ.get("TRACKING_MODE", "capture")
TRACKING_PORT = int(os.environ.get("TRACKING_PORT", 5100))          # inside the container
TRACKING_HEALTH_PORT = int(os.environ.get("TRACKING_HEALTH_PORT", 8100))
# The gateway's own role (deploy/tracking-role.sql); unset = the app's database user.
TRACKING_DB_URL = os.environ.get("TRACKING_DB_URL", "")
# What a register reply tells the reader to connect to (legacy SocketIPAddress/Port).
TRACKING_SERVER_IP = os.environ.get("TRACKING_SERVER_IP", "")
TRACKING_SERVER_PORT = int(os.environ.get("TRACKING_SERVER_PORT", 0) or 0)
# The clock sent to readers: the stations' local time (the legacy shifted by -90 min).
TRACKING_READER_TZ = os.environ.get("TRACKING_READER_TZ", "Asia/Dubai")
TRACKING_IDLE_SECONDS = int(os.environ.get("TRACKING_IDLE_SECONDS", 600))  # no frame for this long: close
TRACKING_MAX_PER_IP = int(os.environ.get("TRACKING_MAX_PER_IP", 5))
TRACKING_MAX_CONNECTIONS = int(os.environ.get("TRACKING_MAX_CONNECTIONS", 200))
TRACKING_MAX_PENDING = 50          # unknown readers kept as pending; beyond this, not stored
TRACKING_DB_POOL = 3
# Where the web asks the gateway whether it is running (Readers -> Test connection).
TRACKING_GATEWAY_HEALTH_URL = os.environ.get("TRACKING_GATEWAY_HEALTH_URL", "http://rfid-gateway:8100/")
