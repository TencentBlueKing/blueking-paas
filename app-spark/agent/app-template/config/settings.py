"""Django settings for the workspace application."""

import tomllib
from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent

# Process environment only. Developer Center and the sandbox inject variables directly;
# there is no .env file to commit.
env = environ.Env()

# Developer Center injects BKPAAS_ENVIRONMENT ("stag" / "prod") and BKPAAS_APP_SECRET at runtime.
# Build-time collectstatic and sandbox preview leave BKPAAS_ENVIRONMENT unset.
BKPAAS_ENVIRONMENT = env.str("BKPAAS_ENVIRONMENT", default="")
BKPAAS_ENGINE_REGION = env.str("BKPAAS_ENGINE_REGION", default="default")

# In Developer Center deployments DEBUG must always stay False; sandbox/local defaults to True.
if BKPAAS_ENVIRONMENT:
    DEBUG = False
else:
    DEBUG = env.bool("DJANGO_DEBUG", default=True)

# Follow blueapps convention: prefer explicit override, then per-app BKPAAS_APP_SECRET.
# Only fall back to a dev placeholder when BKPAAS_ENVIRONMENT is unset (sandbox preview & build collectstatic).
SECRET_KEY = env.str("DJANGO_SECRET_KEY", default="") or env.str("BKPAAS_APP_SECRET", default="")
if not SECRET_KEY:
    if BKPAAS_ENVIRONMENT:
        raise RuntimeError("BKPAAS_APP_SECRET or DJANGO_SECRET_KEY must be set when BKPAAS_ENVIRONMENT is set.")

    SECRET_KEY = "dev-insecure-change-me"

# Dynamic sandbox preview hosts and PaaS domains are not known ahead of time.
# env.list does not strip each piece, so "a, b" would keep the leading space.
ALLOWED_HOSTS = [host for host in env.list("DJANGO_ALLOWED_HOSTS", cast=str.strip, default=["*"]) if host]

# E2B preview proxy and PaaS Ingress terminate TLS before forwarding HTTP to the container.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True

CSRF_TRUSTED_ORIGINS = [
    origin for origin in env.list("DJANGO_CSRF_TRUSTED_ORIGINS", cast=str.strip, default=[]) if origin
]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "bkpaas_auth",
    "config.ProjectConfig",
]

# 蓝鲸统一登录配置：直接复用开发者中心注入的环境变量，无需单独配置。
# bkpaas_auth 验票时固定读取 BKAUTH_TOKEN_APP_CODE / BKAUTH_TOKEN_SECRET_KEY，直接绑定平台注入的应用凭据。
LOGIN_URL = env.str("BKPAAS_LOGIN_URL", default="") or env.str("BK_LOGIN_URL", default="")
BKAUTH_TOKEN_APP_CODE = env.str("BKPAAS_APP_ID", default="")
BKAUTH_TOKEN_SECRET_KEY = env.str("BKPAAS_APP_SECRET", default="")

# 内部版（ieod）使用 bk_ticket，社区/企业版使用 bk_token。
BKAUTH_BACKEND_TYPE = "bk_ticket" if BKPAAS_ENGINE_REGION == "ieod" else "bk_token"

# 仅在 PaaS 运行时开启多租户校验，避免沙箱预览和构建期 collectstatic 因缺少网关环境变量触发启动检查失败。
BKAUTH_ENABLE_MULTI_TENANT_MODE = (
    bool(BKPAAS_ENVIRONMENT)
    and BKAUTH_BACKEND_TYPE == "bk_token"
    and env.bool("BKPAAS_MULTI_TENANT_MODE", default=False)
)

# 按登录体系推导验票接口：
# - bk_ticket（ieod）不走网关，直接请求登录服务的 /user/get_info/；
# - bk_token 优先由 BK_API_URL_TMPL 拼出 bk-login 网关地址（多租户模式必需），无模板时回退 /api/v3/is_login/。
if BKAUTH_BACKEND_TYPE == "bk_ticket":
    BKAUTH_USER_INFO_APIGW_URL = ""
    BKAUTH_USER_COOKIE_VERIFY_URL = f"{LOGIN_URL.rstrip('/')}/user/get_info/" if LOGIN_URL else ""
else:
    _api_url_tmpl = env.str("BK_API_URL_TMPL", default="")
    BKAUTH_USER_INFO_APIGW_URL = (
        f"{_api_url_tmpl.format(api_name='bk-login').rstrip('/')}/prod/login/api/v3/open/bk-tokens/userinfo/"
        if "{api_name}" in _api_url_tmpl
        else ""
    )
    BKAUTH_USER_COOKIE_VERIFY_URL = f"{LOGIN_URL.rstrip('/')}/api/v3/is_login/" if LOGIN_URL else ""

# PaaS 部署环境（设置了 BKPAAS_ENVIRONMENT）强制蓝鲸登录校验并开启点击劫持防护；
# 沙箱预览环境通过 ImpersonateStaticUserMiddleware 注入静态预览用户，且省略 XFrameOptionsMiddleware 以便跨源 iframe 嵌入。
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
            "config.auth.BkLoginRequiredMiddleware",
            "django.middleware.clickjacking.XFrameOptionsMiddleware",
        ]
    )
    X_FRAME_OPTIONS = "SAMEORIGIN"
else:
    MIDDLEWARE.append("config.auth.ImpersonateStaticUserMiddleware")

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
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# Sessions stay usable without a database (preview default and apps that never enable MySQL).
SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"


def _uses_addon(kind: str) -> bool:
    with (BASE_DIR / "pyproject.toml").open("rb") as file:
        project = tomllib.load(file)
    try:
        addons = project["tool"]["app-spark"]["addons"]
    except KeyError, TypeError:
        return False
    return isinstance(addons, list) and any(isinstance(item, str) and item.strip().lower() == kind for item in addons)


# 预览和正式环境可能使用不同的变量前缀。
_MYSQL_ENV_PREFIXES = ("MYSQL", "GCS_MYSQL")
_MYSQL_FIELD_SUFFIXES = ("HOST", "PORT", "NAME", "USER", "PASSWORD")


def _mysql_databases_from_env() -> dict:
    for prefix in _MYSQL_ENV_PREFIXES:
        values = {suffix: env.str(f"{prefix}_{suffix}", default="") for suffix in _MYSQL_FIELD_SUFFIXES}
        present = [suffix for suffix, value in values.items() if value]
        if not present:
            continue
        missing = [f"{prefix}_{suffix}" for suffix in _MYSQL_FIELD_SUFFIXES if not values[suffix]]
        if missing:
            raise RuntimeError(
                "Incomplete MySQL environment variables: "
                + ", ".join(missing)
                + f". Provide the full {prefix}_* set or remove the partial ones."
            )
        import pymysql

        pymysql.install_as_MySQLdb()
        return {
            "default": {
                "ENGINE": "django.db.backends.mysql",
                "HOST": values["HOST"],
                "PORT": values["PORT"],
                "NAME": values["NAME"],
                "USER": values["USER"],
                "PASSWORD": values["PASSWORD"],
                "OPTIONS": {
                    "charset": "utf8mb4",
                    "init_command": "SET sql_mode='STRICT_TRANS_TABLES'",
                },
                "CONN_MAX_AGE": 60,
                "CONN_HEALTH_CHECKS": True,
            }
        }
    return {}


MYSQL_DECLARED = _uses_addon("mysql")
DATABASES = _mysql_databases_from_env() if MYSQL_DECLARED else {}
# Django 初始化连接时会给空 DATABASES 补上 dummy 后端，必须在此之前记录是否配置了 MySQL。
MYSQL_ENABLED = bool(DATABASES)
# Runtime 重建后凭据可能尚未恢复，当前版本的 MySQL 声明仍然有效。
MYSQL_IN_USE = MYSQL_DECLARED or any(env.str(f"{prefix}_HOST", default="") for prefix in _MYSQL_ENV_PREFIXES)

if MYSQL_ENABLED:
    AUTHENTICATION_BACKENDS = ["bkpaas_auth.backends.DjangoAuthUserCompatibleBackend"]
else:
    # 重新登录时 Django 按用户模型的主键类型解析会话里的用户 ID。蓝鲸 ID 是字符串，不是 auth.User 的整数。
    AUTH_USER_MODEL = "bkpaas_auth.User"
    AUTHENTICATION_BACKENDS = ["bkpaas_auth.backends.UniversalAuthBackend"]
    # 应用接入 MySQL 后不能用旧会话恢复出非 ORM 用户。
    SESSION_COOKIE_NAME = "sessionid_nodb"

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
