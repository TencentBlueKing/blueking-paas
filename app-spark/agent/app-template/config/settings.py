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
    "config.ProjectConfig",
]

AUTHENTICATION_BACKENDS = [
    "config.auth.SparkBkAuthBackend",
]

# 使用签名 Cookie 存会话，避免多线程 worker 额外争抢 SQLite 写锁。
SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
SESSION_COOKIE_HTTPONLY = True

# 蓝鲸统一登录配置：直接复用开发者中心注入的环境变量，无需单独配置。
# bkpaas_auth 验票时固定读取 BKAUTH_TOKEN_APP_CODE / BKAUTH_TOKEN_SECRET_KEY，直接绑定平台注入的应用凭据。
BK_LOGIN_URL = os.environ.get("BKPAAS_LOGIN_URL") or os.environ.get("BK_LOGIN_URL", "")
LOGIN_URL = BK_LOGIN_URL
BKAUTH_TOKEN_APP_CODE = os.environ.get("BKPAAS_APP_ID", "")
BKAUTH_TOKEN_SECRET_KEY = os.environ.get("BKPAAS_APP_SECRET", "")

# 内部版（ieod）使用 bk_ticket，社区/企业版使用 bk_token。
BKAUTH_BACKEND_TYPE = "bk_ticket" if BKPAAS_ENGINE_REGION == "ieod" else "bk_token"

# 仅在 PaaS 运行时开启多租户校验，避免沙箱预览和构建期 collectstatic 因缺少网关环境变量触发启动检查失败。
BKAUTH_ENABLE_MULTI_TENANT_MODE = (
    bool(BKPAAS_ENVIRONMENT)
    and BKAUTH_BACKEND_TYPE == "bk_token"
    and os.environ.get("BKPAAS_MULTI_TENANT_MODE", "").lower() == "true"
)

# 按登录体系推导验票接口：
# - bk_ticket（ieod）不走网关，直接请求登录服务的 /user/get_info/；
# - bk_token 优先由 BK_API_URL_TMPL 拼出 bk-login 网关地址（多租户模式必需），无模板时回退 /api/v3/is_login/。
if BKAUTH_BACKEND_TYPE == "bk_ticket":
    BKAUTH_USER_INFO_APIGW_URL = ""
    BKAUTH_USER_COOKIE_VERIFY_URL = f"{BK_LOGIN_URL.rstrip('/')}/user/get_info/" if BK_LOGIN_URL else ""
else:
    _api_url_tmpl = os.environ.get("BK_API_URL_TMPL", "")
    BKAUTH_USER_INFO_APIGW_URL = (
        f"{_api_url_tmpl.format(api_name='bk-login').rstrip('/')}/prod/login/api/v3/open/bk-tokens/userinfo/"
        if "{api_name}" in _api_url_tmpl
        else ""
    )
    BKAUTH_USER_COOKIE_VERIFY_URL = f"{BK_LOGIN_URL.rstrip('/')}/api/v3/is_login/" if BK_LOGIN_URL else ""

# PaaS 部署环境（设置了 BKPAAS_ENVIRONMENT）强制蓝鲸登录校验并开启点击劫持防护；
# 沙箱预览环境注入本地预览用户，且省略 XFrameOptionsMiddleware 以便平台 UI 通过跨源 iframe 嵌入预览。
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
    # BkLoginRequiredMiddleware 仅在 process_view 拦截，插在 CsrfViewMiddleware 之前可让匿名写请求
    # 先返回 401/302 而非 CSRF 403；同时保持 CsrfViewMiddleware.process_request 先于 CookieLoginMiddleware，
    # 避免覆盖登录时轮换的新 CSRF token。
    MIDDLEWARE.insert(
        MIDDLEWARE.index("django.middleware.csrf.CsrfViewMiddleware"),
        "config.auth.BkLoginRequiredMiddleware",
    )
    MIDDLEWARE.extend(
        [
            "bkpaas_auth.middlewares.CookieLoginMiddleware",
            "django.middleware.clickjacking.XFrameOptionsMiddleware",
        ]
    )
    X_FRAME_OPTIONS = "SAMEORIGIN"
else:
    MIDDLEWARE.append("config.auth.PreviewUserMiddleware")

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
