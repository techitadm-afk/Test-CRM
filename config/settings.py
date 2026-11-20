from datetime import timedelta
import os
import sys
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

import unfold
from celery.schedules import crontab


BASE_DIR = Path(__file__).resolve().parent.parent

def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


# Production is the default: DEBUG must be switched on explicitly (the dev compose file does this).
DEBUG = os.getenv("DJANGO_DEBUG", "0") in {"1", "true", "True"}
_RUNNING_TESTS = "pytest" in sys.modules or sys.argv[1:2] == ["test"]

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if DEBUG or _RUNNING_TESTS:
        SECRET_KEY = "django-insecure-local-development-only"
    else:
        raise ImproperlyConfigured(
            "DJANGO_SECRET_KEY is not set. Set it in the server .env file, "
            "or set DJANGO_DEBUG=1 for local development."
        )

ALLOWED_HOSTS = env_list(
    "DJANGO_ALLOWED_HOSTS",
    "localhost,127.0.0.1,kt-crm.apptutor.in,crm.kwik.trade,crm.zerodalali.life",
)
CSRF_TRUSTED_ORIGINS = env_list(
    "DJANGO_CSRF_TRUSTED_ORIGINS",
    "https://kt-crm.apptutor.in,http://localhost,http://127.0.0.1,https://crm.kwik.trade,https://crm.zerodalali.life",
)

# Behind Cloudflare -> nginx -> Traefik. Traefik passes X-Forwarded-Proto through
# only from trusted proxies (see forwardedHeaders.trustedIPs in the infra compose file).
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# DJANGO_HTTPS=0 only for a temporary setup reached by plain http://<ip> (no domain/certificate yet):
# browsers drop "secure" cookies over plain HTTP, so logins would silently fail.
SITE_USES_HTTPS = os.getenv("DJANGO_HTTPS", "1").strip().lower() not in ("0", "false", "no")
if not DEBUG and SITE_USES_HTTPS:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

INSTALLED_APPS = [
    "daphne",
    "channels",
    "unfold",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "auditlog",
    "django_celery_beat",
    "apps.main.apps.MainConfig",
    "apps.leads.apps.LeadsConfig",
    "apps.integrations.apps.IntegrationsConfig",
    "apps.notifications.apps.NotificationsConfig",
    "apps.reports.apps.ReportsConfig",
    "apps.dashboard.apps.DashboardConfig",
    "apps.ftd_bonus.apps.FtdBonusConfig",
    "apps.utils.apps.UtilsConfig",
]


MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "auditlog.middleware.AuditlogMiddleware",
    "apps.main.middleware.BlockAgentPasswordChangeMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [
            BASE_DIR / "templates",
            Path(unfold.__file__).parent / "contrib" / "filters" / "templates",
        ],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.main.context_processors.admin_ui_flags",
            ],
        },
    },
]

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}


WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.getenv("POSTGRES_DB", "ktcrm"),
        "USER": os.getenv("POSTGRES_USER", "ktcrm"),
        "PASSWORD": os.getenv("POSTGRES_PASSWORD", "ktcrm"),
        "HOST": os.getenv("POSTGRES_HOST", "127.0.0.1"),
        "PORT": os.getenv("POSTGRES_PORT", "5432"),
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [
    BASE_DIR / "storage",
    BASE_DIR / "apps" / "shared" / "static",
    Path(unfold.__file__).parent / "contrib" / "filters" / "static",
]
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "main.User"

UNFOLD = {
    "SITE_TITLE": "CRM Admin",
    "SITE_HEADER": "CRM",
    "SITE_SYMBOL": "shield",
    "COLORS": {},
}

# Inbound webhook tokens. Empty = every webhook is rejected (fail closed).
# WEBHOOK_TOKEN is the shared default; WEBHOOK_TOKEN_<SOURCE> overrides it for one source
# (WEB, FTD, FAILED_FTD, CUSTOMER_LOGIN, SMARTFLO).
WEBHOOK_TOKEN = os.getenv("WEBHOOK_TOKEN", "")
WEBHOOK_TOKENS = {
    source: os.getenv(f"WEBHOOK_TOKEN_{source}")
    for source in ("WEB", "FTD", "FAILED_FTD", "CUSTOMER_LOGIN", "SMARTFLO")
    if os.getenv(f"WEBHOOK_TOKEN_{source}")
}
INTEGRATIONS_USE_CELERY = os.getenv("INTEGRATIONS_USE_CELERY", "1") in {"1", "true", "True"}
LEADS_USE_CELERY = os.getenv("LEADS_USE_CELERY", "1") in {"1", "true", "True"}
# Exact host names the call-recording proxy may fetch from.
AUDIO_PROXY_WHITELIST = ['cloudphone.tatateleservices.com']
AUDIO_PROXY_HOST = os.getenv('AUDIO_PROXY_HOST', '')
AUDIO_PROXY_PORT = os.getenv('AUDIO_PROXY_PORT', '')
AUDIO_PROXY_USERNAME = os.getenv('AUDIO_PROXY_USERNAME', '')
AUDIO_PROXY_PASSWORD = os.getenv('AUDIO_PROXY_PASSWORD', '')
LEADS_TEAM_SOURCE_MAPPINGS = {}
LEADS_ROLLOVER_BATCH_SIZE = 10000

# Maximum days ahead a reminder can be set for a lead.
# Agents: capped by min(AssignmentRule.rollover_after_days, MAX_REMINDER_DAYS) - elapsed_days.
# Managers/TLs/Superadmins: always this value minus elapsed_days.
# Env-override: set env var MAX_REMINDER_DAYS override at runtime.
MAX_REMINDER_DAYS = int(os.getenv("MAX_REMINDER_DAYS", "15") or 15)

CALLING_PROVIDER = "SMARTFLO"
SMARTFLO_BASE_URL = "https://api-smartflo.tatateleservices.com"
SMARTFLO_TOKEN = os.getenv("SMARTFLO_TOKEN", "")
SMARTFLO_FALLBACK_THREADS = int(os.getenv("SMARTFLO_FALLBACK_THREADS", "5") or 5)
SMARTFLO_FALLBACK_MAX_RETRIES = int(os.getenv("SMARTFLO_FALLBACK_MAX_RETRIES", "10") or 10)
SMARTFLO_FALLBACK_RECORD_AGE_MINUTES = int(os.getenv("SMARTFLO_FALLBACK_RECORD_AGE_MINUTES", "15") or 15)

REDIS_URL = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
PRESENCE_LAST_SEEN_TTL_SECONDS = int(os.getenv("PRESENCE_LAST_SEEN_TTL_SECONDS", "90") or 90)
PRESENCE_HEARTBEAT_SECONDS = int(os.getenv("PRESENCE_HEARTBEAT_SECONDS", "15") or 15)
PRESENCE_SYNC_INTERVAL_SECONDS = int(os.getenv("PRESENCE_SYNC_INTERVAL_SECONDS", "15") or 15)

CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 30 * 60
CELERY_BEAT_SCHEDULE = {
    "sync-agent-presence": {
        "task": "apps.main.tasks.sync_agent_presence_task",
        "schedule": timedelta(seconds=max(PRESENCE_SYNC_INTERVAL_SECONDS, 5)),
    },
    "process-rollover-leads-every-5m": {
        "task": "apps.leads.tasks.process_rollover_leads_task",
        "schedule": timedelta(minutes=5),
        "kwargs": {"batch_size": LEADS_ROLLOVER_BATCH_SIZE},
    },
    "process-online-agents-backlog-every-10s": {
        "task": "apps.leads.tasks.process_online_agents_backlog_task",
        "schedule": timedelta(seconds=10),
        "kwargs": {"batch_size": 500},
    },
    "cleanup-assignment-notification-consistency-every-5m": {
        "task": "apps.leads.tasks.cleanup_assignment_notification_consistency_task",
        "schedule": timedelta(minutes=5),
        "kwargs": {"batch_size": 1000},
    },
    # "reset-daily-lead-acceptance-at-0005": {
    #     "task": "apps.main.tasks.reset_daily_lead_acceptance_task",
    #     "schedule": crontab(hour=0, minute=5),
    # },
    # "reset-daily-lead-acceptance-at-0035": {
    #     "task": "apps.main.tasks.reset_daily_lead_acceptance_task",
    #     "schedule": crontab(hour=0, minute=35),
    # },
    # "reset-daily-lead-acceptance-at-0100": {
    #     "task": "apps.main.tasks.reset_daily_lead_acceptance_task",
    #     "schedule": crontab(hour=1, minute=0),
    # },
    "fetch-missing-call-records-every-15m": {
        "task": "apps.leads.tasks.fetch_missing_call_records_task",
        "schedule": timedelta(minutes=15),
    },
    "retry-failed-lead-agent-webhooks-every-15m": {
        "task": "apps.leads.tasks.retry_failed_lead_agent_webhooks_task",
        "schedule": timedelta(minutes=15),
    },
    "cleanup-agent-remarks-at-1215": {
        "task": "apps.main.tasks.cleanup_agent_remarks_task",
        "schedule": crontab(hour=12, minute=15),
    },
    "cleanup-agent-remarks-at-1235": {
        "task": "apps.main.tasks.cleanup_agent_remarks_task",
        "schedule": crontab(hour=12, minute=35),
    },
    "cleanup-agent-remarks-at-1310": {
        "task": "apps.main.tasks.cleanup_agent_remarks_task",
        "schedule": crontab(hour=13, minute=10),
    },
    "cleanup-agent-remarks-at-1340": {
        "task": "apps.main.tasks.cleanup_agent_remarks_task",
        "schedule": crontab(hour=13, minute=40),
    },
    "reconcile-stale-ftd-incentives-every-15m": {
        "task": "apps.ftd_bonus.tasks.reconcile_stale_ftd_incentives_task",
        "schedule": timedelta(minutes=15),
    },
    "broadcast-ftd-leaderboard-every-5m": {
        "task": "apps.ftd_bonus.tasks.broadcast_ftd_leaderboard_task",
        "schedule": timedelta(minutes=5),
    },
}

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            "hosts": [REDIS_URL],
        },
    }
}

# Shared admin toast defaults (Bootstrap-style toast behavior, Unfold-friendly styling).
ADMIN_TOAST = {
    "position": "bottom-right",
    "delay_ms": 5000,
    "max_stack": 5,
}

DATA_UPLOAD_MAX_NUMBER_FIELDS = 100000

# FTD Bonus Leaderboard limits
FTD_LEADERBOARD_DAILY_LIMIT = 10
FTD_LEADERBOARD_WEEKLY_LIMIT = 3
FTD_LEADERBOARD_MONTHLY_LIMIT = 3

# Lead Agent Webhook Configuration (brand settings files supply the URL default)
LEAD_AGENT_WEBHOOK_URL = os.getenv("LEAD_AGENT_WEBHOOK_URL", "")
LEAD_AGENT_WEBHOOK_TOKEN = os.getenv("LEAD_AGENT_WEBHOOK_TOKEN", "")

# Send SMS Webhook Configuration
SEND_SMS_WEBHOOK_URL = os.getenv("SEND_SMS_WEBHOOK_URL", "")
SEND_SMS_WEBHOOK_TOKEN = os.getenv("SEND_SMS_WEBHOOK_TOKEN", "")

