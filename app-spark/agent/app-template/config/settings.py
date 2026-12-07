"""Django settings for the workspace application."""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Developer Center injects BKPAAS_ENVIRONMENT ("stag" / "prod") and BKPAAS_APP_SECRET at runtime.
# Build-time collectstatic and sandbox preview leave BKPAAS_ENVIRONMENT unset.
BKPAAS_ENVIRONMENT = os.environ.get("BKPAAS_ENVIRONMENT", "")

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
]

# XFrameOptionsMiddleware is enabled on Developer Center deployments for clickjacking protection,
# and omitted in sandbox preview so the platform UI can embed the app inside a cross-origin iframe.
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]
if BKPAAS_ENVIRONMENT:
    MIDDLEWARE.append("django.middleware.clickjacking.XFrameOptionsMiddleware")
    X_FRAME_OPTIONS = "SAMEORIGIN"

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
