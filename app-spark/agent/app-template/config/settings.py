"""Django settings for the workspace application."""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Developer Center injects BKPAAS_ENVIRONMENT ("stag" / "prod") and BKPAAS_APP_SECRET at runtime.
# Build-time collectstatic and sandbox preview leave BKPAAS_ENVIRONMENT unset.
BKPAAS_ENVIRONMENT = os.environ.get("BKPAAS_ENVIRONMENT", "")
BKPAAS_ENGINE_REGION = os.environ.get("BKPAAS_ENGINE_REGION", "default")

# In Developer Center deployments DEBUG must always stay False; sandbox/local defaults to True.
if BKPAAS_ENVIRONMENT:
    DEBUG = False
else:
    DEBUG = os.environ.get("DJANGO_DEBUG", "true").lower() in ("1", "true", "yes")

# Follow blueapps convention: prefer explicit override, then per-app BKPAAS_APP_SECRET.
# Only fall back to a dev placeholder when BKPAAS_ENVIRONMENT is unset (sandbox preview & build collectstatic).
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or os.environ.get("BKPAAS_APP_SECRET") or ""
if not SECRET_KEY:
    if BKPAAS_ENVIRONMENT:
        raise RuntimeError("BKPAAS_APP_SECRET or DJANGO_SECRET_KEY must be set when BKPAAS_ENVIRONMENT is set.")

    SECRET_KEY = "dev-insecure-change-me"

# Dynamic sandbox preview hosts and PaaS domains are not known ahead of time.
_raw_hosts = os.environ.get("DJANGO_ALLOWED_HOSTS", "*")
ALLOWED_HOSTS = [host.strip() for host in _raw_hosts.split(",") if host.strip()]

# E2B preview proxy and PaaS Ingress terminate TLS before forwarding HTTP to the container.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True

_raw_csrf_origins = os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "")
CSRF_TRUSTED_ORIGINS = [origin.strip() for origin in _raw_csrf_origins.split(",") if origin.strip()]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "bkpaas_auth",
    "config.auth.apps.AuthConfig",
]

AUTHENTICATION_BACKENDS = [
    "config.auth.backends.SparkBkAuthBackend",
]

# Signed-cookie sessions keep auth working without extra SQLite write contention across worker threads.
SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
SESSION_COOKIE_HTTPONLY = True

# BlueKing authentication settings, supporting bk_token (default / community / enterprise) and
# bk_ticket (Tencent internal ieod). Explicit env vars always take precedence.
BK_LOGIN_URL = os.environ.get("BKPAAS_LOGIN_URL") or os.environ.get("BK_LOGIN_URL", "")
BKAUTH_TOKEN_APP_CODE = os.environ.get("BKAUTH_TOKEN_APP_CODE") or os.environ.get("BKPAAS_APP_ID", "")
BKAUTH_TOKEN_SECRET_KEY = os.environ.get("BKAUTH_TOKEN_SECRET_KEY") or os.environ.get("BKPAAS_APP_SECRET", "")

_default_backend_type = "bk_ticket" if BKPAAS_ENGINE_REGION == "ieod" else "bk_token"
BKAUTH_BACKEND_TYPE = os.environ.get("BKAUTH_BACKEND_TYPE") or _default_backend_type

# Only enable multi-tenant validation on PaaS runtimes so sandbox preview and build-time
# collectstatic do not fail bkpaas_auth's startup check when gateway env vars are absent.
BKAUTH_ENABLE_MULTI_TENANT_MODE = (
    bool(BKPAAS_ENVIRONMENT)
    and BKAUTH_BACKEND_TYPE == "bk_token"
    and os.environ.get("BKPAAS_MULTI_TENANT_MODE", "").lower() == "true"
)

if BKAUTH_BACKEND_TYPE == "bk_ticket":
    BKAUTH_USER_INFO_APIGW_URL = ""
    _default_verify_url = f"{BK_LOGIN_URL.rstrip('/')}/user/get_info/" if BK_LOGIN_URL else ""
    BKAUTH_USER_COOKIE_VERIFY_URL = os.environ.get("BKAUTH_USER_COOKIE_VERIFY_URL") or _default_verify_url
else:
    _api_url_tmpl = os.environ.get("BK_API_URL_TMPL", "")
    _apigw_stage = os.environ.get("BKAUTH_BK_LOGIN_APIGW_STAGE", "prod")
    if "{api_name}" in _api_url_tmpl:
        _default_apigw_url = (
            f"{_api_url_tmpl.format(api_name='bk-login').rstrip('/')}"
            f"/{_apigw_stage}/login/api/v3/open/bk-tokens/userinfo/"
        )
    else:
        _default_apigw_url = ""
    BKAUTH_USER_INFO_APIGW_URL = os.environ.get("BKAUTH_USER_INFO_APIGW_URL", _default_apigw_url)
    _default_verify_url = f"{BK_LOGIN_URL.rstrip('/')}/api/v3/is_login/" if BK_LOGIN_URL else ""
    BKAUTH_USER_COOKIE_VERIFY_URL = os.environ.get("BKAUTH_USER_COOKIE_VERIFY_URL") or _default_verify_url

AUTH_EXEMPT_PATH_PREFIXES = ("/healthz",)

# XFrameOptionsMiddleware and real BlueKing cookie auth are enforced on Developer Center
# deployments (BKPAAS_ENVIRONMENT set); sandbox preview injects a local preview user and omits
# XFrameOptionsMiddleware so the platform UI can embed the app inside a cross-origin iframe.
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
]
if BKPAAS_ENVIRONMENT:
    MIDDLEWARE.extend(
        [
            "bkpaas_auth.middlewares.CookieLoginMiddleware",
            "config.auth.middleware.BkLoginRequiredMiddleware",
            "django.contrib.messages.middleware.MessageMiddleware",
            "django.middleware.clickjacking.XFrameOptionsMiddleware",
        ]
    )
    X_FRAME_OPTIONS = "SAMEORIGIN"
else:
    MIDDLEWARE.extend(
        [
            "config.auth.middleware.PreviewUserMiddleware",
            "django.contrib.messages.middleware.MessageMiddleware",
        ]
    )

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
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# FIXME(mysql): 过渡期默认使用 SQLite 支撑沙箱预览与最小运行，后续接入开发者中心 MySQL 增强服务后
# 改为优先从平台注入的 MySQL 环境变量构造 DATABASES，并移除 SQLite 的 WAL 与超时配置。
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
        "OPTIONS": {
            "timeout": 20,
            "init_command": "PRAGMA journal_mode=WAL;",
        },
    }
}

LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
USE_TZ = True

# WhiteNoise serves static/ directly via Django finders during preview (DEBUG=True), while
# buildpack collectstatic populates STATIC_ROOT for production deployments (DEBUG=False).
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [directory for directory in (BASE_DIR / "static",) if directory.is_dir()]
WHITENOISE_USE_FINDERS = DEBUG
WHITENOISE_AUTOREFRESH = DEBUG

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
