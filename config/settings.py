"""Settings for CRM ویوملک (crm.vumelk.ir).

Every deploy-specific value comes from the environment; see .env.example.
"""
import os
import sys
from pathlib import Path

import dj_database_url

BASE_DIR = Path(__file__).resolve().parent.parent


def env(key, default=None):
    return os.environ.get(key, default)


def env_bool(key, default=False):
    v = os.environ.get(key)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def env_list(key, default=""):
    return [x.strip() for x in os.environ.get(key, default).split(",") if x.strip()]


# Optional local .env file (KEY=VALUE per line) so dev runs need no extra package.
_env_file = BASE_DIR / ".env"
if _env_file.exists():
    for _line in _env_file.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip())

DEBUG = env_bool("DJANGO_DEBUG", True)
SECRET_KEY = env("DJANGO_SECRET_KEY", "dev-insecure-change-me" if DEBUG else None)
if not SECRET_KEY:
    raise RuntimeError("DJANGO_SECRET_KEY is required when DJANGO_DEBUG is off")

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,crm.vumelk.ir")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS", "https://crm.vumelk.ir")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "apps.accounts",
    "apps.crm",
    "apps.integrations",
    "apps.billing",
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
    "apps.accounts.middleware.MembershipMiddleware",
    "apps.billing.middleware.SubscriptionMiddleware",
    "apps.crm.errors.FriendlyErrorsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.crm.context_processors.shell",
                "apps.crm.context_processors.assets",
                "apps.billing.context_processors.billing",
            ],
            "builtins": ["apps.crm.templatetags.fa"],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}", conn_max_age=600
    )
}

AUTH_USER_MODEL = "accounts.User"
LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "crm:home"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "fa"
TIME_ZONE = "Asia/Tehran"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
        if not DEBUG
        else "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
}
MEDIA_URL = "/media/"
MEDIA_ROOT = Path(env("DJANGO_MEDIA_ROOT", BASE_DIR / "media"))
# Property documents (deeds, contracts): never under MEDIA_ROOT, which is public.
PRIVATE_MEDIA_ROOT = Path(env("DJANGO_PRIVATE_ROOT", BASE_DIR / "private"))
# nginx internal location that serves PRIVATE_MEDIA_ROOT after Django has checked access
# (docs/deploy.md); empty = Django sends the file itself.
PRIVATE_MEDIA_INTERNAL_URL = env("DJANGO_PRIVATE_INTERNAL_URL", "")
DATA_UPLOAD_MAX_MEMORY_SIZE = 20 * 1024 * 1024

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# One cache for every gunicorn worker, the queue worker and cron: rate limits,
# OTP attempts and live-update versions must be counted in one place.
REDIS_URL = env("REDIS_URL", "")
if REDIS_URL:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": REDIS_URL,
                          "KEY_PREFIX": env("CRM_CACHE_PREFIX", "crm"), "TIMEOUT": 300}}
elif DEBUG:
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
else:
    raise RuntimeError("REDIS_URL is required when DJANGO_DEBUG is off (a per-process cache breaks rate limits)")

SESSION_COOKIE_AGE = int(env("CRM_SESSION_AGE", 60 * 60 * 24 * 14))
# However active, a CRM session ends this long after sign-in and goes through Vumelk again.
CRM_SESSION_ABSOLUTE = int(env("CRM_SESSION_ABSOLUTE", 60 * 60 * 24 * 30))
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_HTTPONLY = True        # pages send the token from the form field, never from the cookie
SECURE_REFERRER_POLICY = "same-origin"
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_HSTS_SECONDS = 0 if DEBUG else 31536000
SECURE_SSL_REDIRECT = env_bool("DJANGO_SSL_REDIRECT", not DEBUG)
# Covers only *.crm.vumelk.ir, not vumelk.ir or its other subdomains.
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
X_FRAME_OPTIONS = "DENY"
# Address of the Django admin; a less obvious one keeps password guessing bots away.
ADMIN_PATH = env("DJANGO_ADMIN_PATH", "admin/").strip("/") + "/"
# Reverse proxies in front of gunicorn that append to X-Forwarded-For:
# 1 = our nginx only, 2 = an edge server in front of our nginx.
PROXY_HOPS = int(env("PROXY_HOPS", "1"))

# Encrypts third-party credentials stored in the database (apps/integrations/vault.py).
# Comma-separated for rotation: the first key encrypts, all of them decrypt.
SECRETS_KEY = env("CRM_SECRETS_KEY", "")

# ── Vumelk platform (Laravel, vumelk.ir) ──────────────────────────────────
VUMELK = {
    # REST base of the mother platform, e.g. https://vumelk.net/api/api/v1
    "API_BASE": env("VUMELK_API_BASE", "https://vumelk.net/api/api/v1"),
    # Server-to-server token issued by the Laravel side for the CRM.
    "API_TOKEN": env("VUMELK_API_TOKEN", ""),
    "TIMEOUT": float(env("VUMELK_API_TIMEOUT", "10")),
    # Endpoint paths (relative to API_BASE); docs/vumelk-integration.md describes each one.
    "PATHS": {
        "ads_list": env("VUMELK_PATH_ADS_LIST", "/integration/ads"),
        "ad_get": env("VUMELK_PATH_AD_GET", "/integration/ads/{ad_id}"),
        "ad_create": env("VUMELK_PATH_AD_CREATE", "/integration/ads"),
        "ad_update": env("VUMELK_PATH_AD_UPDATE", "/integration/ads/{ad_id}"),
        "ad_submit": env("VUMELK_PATH_AD_SUBMIT", "/integration/ads/{ad_id}/submit"),
        "ad_activate": env("VUMELK_PATH_AD_ACTIVATE", "/integration/ads/{ad_id}/activate"),
        "ad_deactivate": env("VUMELK_PATH_AD_DEACTIVATE", "/integration/ads/{ad_id}/deactivate"),
        "ad_delete": env("VUMELK_PATH_AD_DELETE", "/integration/ads/{ad_id}"),
        "sso_ticket": env("VUMELK_PATH_SSO_TICKET", "/integration/sso/ticket"),
        "sso_exchange": env("VUMELK_PATH_SSO_EXCHANGE", "/integration/sso/exchange"),
        "sso_introspect": env("VUMELK_PATH_SSO_INTROSPECT", "/integration/sso/introspect"),
        "sso_revoke": env("VUMELK_PATH_SSO_REVOKE", "/integration/sso/revoke"),
        "members": env("VUMELK_PATH_MEMBERS", "/integration/agencies/{agency_id}/members"),
        "visits_list": env("VUMELK_PATH_VISITS_LIST", "/integration/visit-requests"),
        "visit_reply": env("VUMELK_PATH_VISIT_REPLY", "/integration/visit-requests/{visit_id}/reply"),
        # Paying for the CRM subscription from the manager's Vumelk wallet (apps/billing/wallet.py).
        "wallet_balance": env("VUMELK_PATH_WALLET_BALANCE", "/integration/wallet/balance"),
        "wallet_debit": env("VUMELK_PATH_WALLET_DEBIT", "/integration/wallet/debits"),
        "wallet_debit_by_key": env("VUMELK_PATH_WALLET_DEBIT_BY_KEY", "/integration/wallet/debits/by-key/{key}"),
        "wallet_refund": env("VUMELK_PATH_WALLET_REFUND", "/integration/wallet/debits/{debit_id}/refund"),
        # Public lookups that already exist on the platform.
        "provinces": "/province/listAll",
        "cities": "/city/list/by/provinceId/{id}",
        "areas": "/area/list/by/cityId/{id}",
        "zones": "/zone/list/by/areaId/{id}",
        "city_zones": "/zone/list/by/cityId/{id}",
    },
    # Public address of this CRM; photo URLs and the return address after paying for an ad are built on it.
    "CRM_BASE_URL": env("CRM_BASE_URL", "https://crm.vumelk.ir"),
    # Public ad link pattern shown in the CRM and in SMS {لینک}.
    "AD_LINK": env("VUMELK_AD_LINK", "https://vumelk.ir/a/{ad_id}"),
    "PANEL_URL": env("VUMELK_PANEL_URL", "https://vumelk.ir/panel"),
    # Team page of the agency dashboard: members are added, re-roled and removed there.
    "PANEL_TEAM_PATH": env("VUMELK_PANEL_TEAM_PATH", "/dashboard/agency/team"),
    "SIGNUP_URL": env("VUMELK_SIGNUP_URL", "https://vumelk.ir/register"),
    # Platform amount = CRM amount (toman) × this; 10 if the platform stores rials.
    "AMOUNT_FACTOR": int(env("VUMELK_AMOUNT_FACTOR", "1")),
    # Shared sign-in (docs/vumelk-sso.md). The page lives on vumelk.ir, where the shared session cookie is;
    # signing out closes the shared session server to server (sso_revoke), not through a browser link.
    "SSO_AUTHORIZE_URL": env("VUMELK_SSO_AUTHORIZE_URL", env("VUMELK_SSO_LOGIN_URL", "https://vumelk.ir/sso/authorize")),
    "SSO_CLIENT_ID": env("VUMELK_SSO_CLIENT_ID", "crm"),
    # Seconds a sign-in started here may take to come back from Vumelk.
    "SSO_FLOW_TTL": int(env("VUMELK_SSO_FLOW_TTL", "600")),
    # How often (seconds) a signed-in CRM session asks Vumelk whether the shared session is still open.
    "SSO_RECHECK": int(env("VUMELK_SSO_RECHECK", "300")),
    # The Vumelk sign-in is already SMS-verified; set 1 to ask for the CRM code as well.
    "SSO_REQUIRE_OTP": env("VUMELK_SSO_REQUIRE_OTP", "0") == "1",
    # Shared secret for webhooks the platform sends to the CRM (HMAC-SHA256). While the key is being
    # changed, give both, new first, comma-separated: either one is accepted.
    "WEBHOOK_SECRET": env("VUMELK_WEBHOOK_SECRET", ""),
    # mock = no network: SSO asks for a mobile number, ads are approved locally.
    "MODE": env("VUMELK_MODE", "mock" if DEBUG else "live"),
}

# How people sign in with VUMELK_MODE=live:
#   sso   - with their Vumelk account (the normal setup);
#   local - mobile and password kept in the CRM, for running the CRM before the
#           shared sign-in exists on vumelk.ir. Nothing is sent to Vumelk in this
#           mode: publishing ads, the panel and wallet show that the link is not
#           active yet, and the sync jobs do nothing. Switching to sso later keeps
#           every user and their data (matched by mobile on first sign-in).
CRM_AUTH_MODE = env("CRM_AUTH_MODE", "sso")
if CRM_AUTH_MODE not in ("sso", "local"):
    raise RuntimeError("CRM_AUTH_MODE must be sso or local")
LOCAL_SIGN_IN = VUMELK["MODE"] != "mock" and CRM_AUTH_MODE == "local"
VUMELK_LINKED = VUMELK["MODE"] == "mock" or CRM_AUTH_MODE == "sso"
# With local sign-in, also ask for a code by SMS after the password (needs SMS_BACKEND set up).
LOCAL_SIGN_IN_OTP = env("CRM_LOCAL_OTP", "0") == "1"
# Failed password attempts before a pause, per mobile and per address, and the pause in seconds.
LOCAL_SIGN_IN_TRIES = int(env("CRM_LOCAL_TRIES", "5"))
LOCAL_SIGN_IN_IP_TRIES = int(env("CRM_LOCAL_IP_TRIES", "30"))
LOCAL_SIGN_IN_LOCK = int(env("CRM_LOCAL_LOCK", "900"))

# ── CRM subscription (apps/billing) ──────────────────────────────────────
# Prices, trial, grace and the rest are edited in the admin (تنظیمات اشتراک / طرح‌ها).
BILLING = {
    # mock = no bank: a local page stands in for the gateway.
    "GATEWAY_MODE": env("BILLING_GATEWAY_MODE", "mock" if DEBUG else "live"),
    # Pardakht Novin (PNA), the gateway Vumelk uses. The CRM needs its own CorporationPin
    # (a terminal whose callback address is crm.vumelk.ir), or the bank must allow this address too.
    "PNA_BASE": env("PNA_BASE", "https://pna.shaparak.ir"),
    "PNA_CORPORATION_PIN": env("PNA_CORPORATION_PIN", ""),
    "PNA_ORIGINATOR": env("PNA_ORIGINATOR", ""),
    "PNA_TIMEOUT": float(env("PNA_TIMEOUT", "20")),
    # Gateway amount = CRM amount (toman) × this; Shaparak gateways take rials.
    "RIAL_FACTOR": int(env("PNA_RIAL_FACTOR", "10")),
    # Off only in the test run of the other apps; apps/billing/tests.py turns it on.
    "ENFORCE": env_bool("BILLING_ENFORCE", sys.argv[1:2] != ["test"]),
}

# ── SMS gateway ───────────────────────────────────────────────────────────
SMS = {
    "BACKEND": env("SMS_BACKEND", "console"),  # console | kavenegar
    "API_KEY": env("SMS_API_KEY", ""),
    "SENDER": env("SMS_SENDER", ""),
    "OTP_TEMPLATE": env("SMS_OTP_TEMPLATE", ""),  # Kavenegar verify/lookup template name
}
OTP_TTL_SECONDS = 120

# ── Voice input (speech to text) ──────────────────────────────────────────
# The stt/ service (Nava, Whisper fine-tuned on Persian) on our own server; empty URL hides «ثبت با ویس».
STT = {
    "URL": env("STT_URL", ""),                       # e.g. http://127.0.0.1:8008
    "TOKEN": env("STT_TOKEN", ""),
    "TIMEOUT": float(env("STT_TIMEOUT", "240")),     # seconds; a 3-minute voice on CPU takes ~2 minutes
    "MAX_MB": int(env("STT_MAX_MB", "15")),
    "MAX_SECONDS": int(env("STT_MAX_SECONDS", "180")),
}
# In mock/dev mode the OTP is fixed and printed on the login page.
# Demo helpers (sample members on the sign-in page, the code shown on screen,
# switching roles) exist only on a developer's machine: mock mode with DEBUG on.
DEMO_TOOLS = VUMELK["MODE"] == "mock" and DEBUG
# Never with the real Vumelk sign-in, whatever the environment says.
DEMO_OTP = "" if VUMELK["MODE"] == "live" else env("CRM_DEMO_OTP", "12345" if DEBUG else "")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {
        "apps": {"handlers": ["console"], "level": env("CRM_LOG_LEVEL", "INFO")},
    },
}
