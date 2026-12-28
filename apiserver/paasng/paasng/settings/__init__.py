# -*- coding: utf-8 -*-
# TencentBlueKing is pleased to support the open source community by making
# 蓝鲸智云 - PaaS 平台 (BlueKing - PaaS System) available.
# Copyright (C) Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except
# in compliance with the License. You may obtain a copy of the License at
#
#     http://opensource.org/licenses/MIT
#
# Unless required by applicable law or agreed to in writing, software distributed under
# the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
# either express or implied. See the License for the specific language governing permissions and
# limitations under the License.
#
# We undertake not to change the open source license (MIT license) applicable
# to the current version of the project delivered to anyone in the future.

# type: ignore
"""PaaS apiserver service settings

默认情况下，本项目会读取根目录（manage.py 所在目录）下的 `settings_files` 子目录内的所有
YAML 文件和 `settings_local.yaml` 的内容，将其作为配置项使用。你也可以用 `PAAS_SETTINGS`
环境变量指定其他配置文件，比如：

    # 多个配置文件使用 ; 分割
    export PAAS_SETTINGS='common.yaml;dev.yaml'

指定其他文件后，`settings_files/*.yaml` 与 `settings_local.yaml` 仍然会生效，最终
配置会是所有内容合并后的结果。

除了 YAML 外，每个配置项也可通过环境变量设置。比如，在 YAML 文件里的配置项 `SECRET_KEY: foo`，
也可使用以下环境变量修改：

    export PAAS_SECRET_KEY="foo"

注意事项：

- 必须添加 `PAAS_` 前缀
- 环境变量比 YAML 配置的优先级更高
- 环境变量可修改字典内的嵌套值，参考文档：https://www.dynaconf.com/envvars/
"""

import base64
import copy
import os
import ssl
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import pymysql
import urllib3
from bkpaas_auth.core.constants import ProviderType
from django.contrib import messages
from django.db.backends.mysql.features import DatabaseFeatures
from django.db.backends.mysql.schema import DatabaseSchemaEditor
from django.utils.encoding import force_bytes, force_str
from django.utils.functional import cached_property
from django.utils.translation import gettext_lazy as _
from dynaconf import LazySettings, Validator

from paasng.utils.moby_distribution.registry.utils import parse_image

from .kms import is_platform_kms_enabled, load_kms_settings
from .utils import (
    IAM_VERSION_V3,
    IAM_VERSION_V4,
    cache_from_redis_sentinel_url,
    cache_from_redis_url,
    extract_host_from_url,
    get_database_conf,
    get_default_keepalive_options,
    get_paas_service_jwt_clients,
    get_service_remote_endpoints,
    is_in_celery_worker,
    is_redis_backend,
    is_redis_sentinel_backend,
    validate_iam_settings,
)

BASE_DIR = Path(__file__).parents[2]

SETTINGS_FILES_GLOB = str(BASE_DIR / "settings_files/*.yaml")
LOCAL_SETTINGS = str(BASE_DIR / "settings_local.yaml")

settings = LazySettings(
    environments=False,
    load_dotenv=True,
    includes=[SETTINGS_FILES_GLOB, LOCAL_SETTINGS],
    # BKKRILL_ENCRYPT_SECRET_KEY 在 KMS 模式下由信封提供，跳过原配置源校验，解密后再检查必填项。
    validators=[] if is_platform_kms_enabled() else [Validator("BKKRILL_ENCRYPT_SECRET_KEY", must_exist=True)],
    # Env var name configs
    ENVVAR_PREFIX_FOR_DYNACONF="PAAS",
    ENVVAR_FOR_DYNACONF="PAAS_SETTINGS",
)
# 平台 KMS 开启时，写入信封中的敏感配置，须在读取任何配置项之前完成
settings = load_kms_settings(settings)

_notset = object()

# Patch the SSL module for compatibility with legacy CA credentials.
# https://stackoverflow.com/questions/72479812/how-to-change-tweak-python-3-10-default-ssl-settings-for-requests-sslv3-alert
urllib3.util.ssl_.DEFAULT_CIPHERS = "ALL:@SECLEVEL=1"


# Django 5.2+ 不再官方支持 MySQL 5.7, 以下 Patch 用于兼容存量 MySQL 5.7 DB:
#   1. 绕过 minimum_database_version 启动检查
#   2. 回退 RENAME COLUMN 为 CHANGE COLUMN（RENAME COLUMN 仅 MySQL 8.0.4+ 支持）
class PatchFeatures:
    """Patched Django Features"""

    @cached_property
    def minimum_database_version(self):
        if self.connection.mysql_is_mariadb:
            return (10, 4)
        else:
            return (5, 7)


DatabaseFeatures.minimum_database_version = PatchFeatures.minimum_database_version

_original_sql_rename_column = DatabaseSchemaEditor.sql_rename_column.fget


def _patched_sql_rename_column(self):
    if not self.connection.mysql_is_mariadb and self.connection.mysql_version < (8, 0, 4):
        return "ALTER TABLE %(table)s CHANGE %(old_column)s %(new_column)s %(type)s"
    return _original_sql_rename_column(self)


DatabaseSchemaEditor.sql_rename_column = property(_patched_sql_rename_column)


pymysql.install_as_MySQLdb()

# 蓝鲸数据库内容加密私钥
# 使用 `from cryptography.fernet import Fernet; Fernet.generate_key()` 生成随机秘钥
# 详情查看：https://cryptography.io/en/latest/fernet/
BKKRILL_ENCRYPT_SECRET_KEY = force_bytes(settings.get("BKKRILL_ENCRYPT_SECRET_KEY", ""))

# Django 项目使用的 SECRET_KEY，如未配置，使用 BKKRILL 的 secret key 替代
SECRET_KEY = settings.get("SECRET_KEY") or force_str(BKKRILL_ENCRYPT_SECRET_KEY)

# 选择加密数据库内容的算法，可选择：'SHANGMI' , 'CLASSIC'
BK_CRYPTO_TYPE = settings.get("BK_CRYPTO_TYPE", "CLASSIC")
ENCRYPT_CIPHER_TYPE = "SM4CTR" if BK_CRYPTO_TYPE == "SHANGMI" else "FernetCipher"

# 新建应用是否默认启用「运行环境敏感变量加密」应用级 feature flag (AppFeatureFlag.ENCRYPTED_SECRET_ENV_INJECTION)，
# 默认关闭。该值仅在创建应用时用于同步 feature flag 默认值，运行时是否启用加密以应用级 feature flag 为准。
ENCRYPTED_SECRET_ENV_INJECTION_DEFAULT = settings.get("ENCRYPTED_SECRET_ENV_INJECTION_DEFAULT", False)

# 运行环境敏感变量加密使用的算法类型（独立于平台全局 ENCRYPT_CIPHER_TYPE），可选 'SHANGMI' , 'CLASSIC'
ENCRYPTED_SECRET_ENV_INJECTION_CRYPTO_TYPE = settings.get("ENCRYPTED_SECRET_ENV_INJECTION_CRYPTO_TYPE", "CLASSIC")
ENCRYPTED_SECRET_ENV_INJECTION_CIPHER_TYPE = (
    "SM4CTR" if ENCRYPTED_SECRET_ENV_INJECTION_CRYPTO_TYPE == "SHANGMI" else "FernetCipher"
)

DEBUG = settings.get("DEBUG", False)

RUNNING_TESTS = "test" in sys.argv or "pytest" in sys.argv[0] or "PYTEST_XDIST_TESTRUNUID" in os.environ

INSTALLED_APPS = [
    # WARNING: never enable django.contrib.admin here
    # Enable auth and contenttypes but don't migrate tables
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_yasg",
    "bootstrap3",
    "corsheaders",
    "webpack_loader",
    "django_prometheus",
    "paasng.misc.plat_config",
    "paasng.infras.accounts",
    "paasng.infras.sysapi_client",
    "paasng.platform.applications",
    "paasng.accessories.log",
    "paasng.platform.modules",
    "paasng.infras.oauth2",
    "paasng.misc.operations",
    "paasng.platform.environments",
    "paasng.accessories.ci",
    "paasng.platform.bkapp_model",
    "paasng.platform.engine",
    "paasng.platform.engine.streaming",
    "paasng.platform.evaluation",
    "paasng.accessories.publish.market",
    "paasng.accessories.publish.sync_market",
    "paasng.platform.sourcectl",
    "paasng.accessories.servicehub",
    "paasng.accessories.services",
    # dev_sandbox
    "paasng.accessories.dev_sandbox",
    # proc_component
    "paasng.accessories.proc_components",
    "paasng.platform.templates",
    "paasng.plat_admin.api_doc",
    "paasng.plat_admin.admin42",
    "paasng.plat_admin.system",
    "paasng.plat_admin.admin_cli",
    "paasng.misc.monitoring.monitor",
    "paasng.misc.monitoring.healthz",
    "paasng.misc.monitoring.metrics",
    "paasng.misc.search",
    "paasng.accessories.smart_advisor",
    "paasng.platform.bk_lesscode",
    "paasng.infras.iam.bkpaas_iam_migration",
    "paasng.infras.iam.members",
    "paasng.infras.bkmonitorv3",
    "paasng.platform.declarative",
    "paasng.platform.smart_app",
    "paasng.platform.agent_sandbox",
    "paasng.bk_plugins.bk_plugins",
    "paasng.bk_plugins.pluginscenter",
    "paasng.bk_plugins.pluginscenter.iam_adaptor",
    "paasng.platform.mgrlegacy",
    "paasng.core.tenant",
    "bkpaas_auth",
    "apigw_manager.apigw",
    "paasng.plat_admin.initialization",
    # Put "scheduler" in the last position so models in other apps can be ready
    "paasng.platform.scheduler",
    "paasng.misc.audit",
    "revproxy",
    # workloads apps
    "paas_wl.bk_app.applications",
    "paas_wl.infras.cluster",
    "paas_wl.workloads.networking.egress",
    "paas_wl.workloads.networking.ingress",
    "paas_wl.workloads.networking.entrance",
    "paas_wl.infras.resource_templates",
    "paas_wl.workloads.release_controller.hooks",
    "paas_wl.bk_app.processes",
    "paas_wl.workloads.images",
    "paas_wl.bk_app.monitoring.app_monitor",
    "paas_wl.bk_app.cnative.specs",
    "paas_wl.bk_app.deploy",
    "paas_wl.infras.resources.generation",
    # 蓝鲸通知中心
    "bk_notice_sdk",
    # s-mart 包构建工具
    "paasng.misc.tools.smart_app",
]

# Allow extending installed apps
EXTRA_INSTALLED_APPS = settings.get("EXTRA_INSTALLED_APPS", [])
INSTALLED_APPS += EXTRA_INSTALLED_APPS

# The "perm_insure" module helps us to make sure that the permission is configured
# correctly, put it at the end of the list to make sure that all URL confs have been
# added to the root url before the perm checking starts.
INSTALLED_APPS.append("paasng.infras.perm_insure")

MIDDLEWARE = [
    "django_prometheus.middleware.PrometheusBeforeMiddleware",
    "paasng.infras.accounts.middlewares.RequestIDProvider",  # 注入 RequestID
    "paasng.utils.api_middleware.ApiLogMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "paasng.utils.middlewares.WhiteNoiseRespectPrefixMiddleware",
    "bkpaas_auth.middlewares.CookieLoginMiddleware",
    "paasng.infras.accounts.middlewares.SiteAccessControlMiddleware",
    "paasng.infras.sysapi_client.middlewares.PrivateTokenAuthenticationMiddleware",
    # API Gateway related
    "apigw_manager.apigw.authentication.ApiGatewayJWTGenericMiddleware",  # JWT 认证
    "apigw_manager.apigw.authentication.ApiGatewayJWTAppMiddleware",  # JWT 透传的应用信息
    # TODO 在 JWT 透传应用信息的基础上, header 带 bk_username. 非推荐做法, 后续考虑移除
    # Must placed below `ApiGatewayJWTAppMiddleware` because it depends on `request.app`
    "paasng.infras.accounts.middlewares.WrapUsernameAsUserMiddleware",
    "apigw_manager.apigw.authentication.ApiGatewayJWTUserMiddleware",  # JWT 透传的用户信息
    # Must placed below `ApiGatewayJWTAppMiddleware` because it depends on `request.app`
    "paasng.infras.sysapi_client.middlewares.AuthenticatedAppAsClientMiddleware",
    # 激活用户时区（需要在所有认证中间件之后）
    "bkpaas_auth.middlewares.UserTimezoneMiddleware",
    # Other utilities middlewares
    "paasng.utils.middlewares.AutoDisableCSRFMiddleware",
    "paasng.utils.middlewares.APILanguageMiddleware",
    "django_prometheus.middleware.PrometheusAfterMiddleware",
]

AUTH_USER_MODEL = "bkpaas_auth.User"

AUTHENTICATION_BACKENDS = ["bkpaas_auth.backends.UniversalAuthBackend", "bkpaas_auth.backends.APIGatewayAuthBackend"]

# FIXME: Enable this will cause 500 Error, will fix later
# STORAGES["staticfiles"]["BACKEND"] = "whitenoise.storage.CompressedManifestStaticFilesStorage"

ROOT_URLCONF = "paasng.urls"

# 从 request.META 读取 request_id 的键
REQUEST_ID_META_KEY = "HTTP_X_REQUEST_ID"
# 发起请求时，将 request_id 设置在 headers 中的键
REQUEST_ID_HEADER_KEY = "X-Request-Id"

WSGI_APPLICATION = "paasng.wsgi.application"

# Password validation
# https://docs.djangoproject.com/en/1.10/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]

# Internationalization
# https://docs.djangoproject.com/en/4.2/topics/i18n/

LANGUAGE_CODE = "zh-cn"
LANGUAGES = (
    ("zh-cn", "简体中文"),
    ("en", "English"),
)
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
USE_TZ = True

# 国际化 cookie 信息必须跟整个蓝鲸体系保存一致
LANGUAGE_COOKIE_NAME = "blueking_language"
LANGUAGE_COOKIE_PATH = "/"
# 国际化 cookie 默认写在整个蓝鲸的根域下
LANGUAGE_COOKIE_DOMAIN = settings.get("BK_COOKIE_DOMAIN")

LOCALE_PATHS = (os.path.join(BASE_DIR, "locale"),)

CHANGELOG_PATH = os.path.join(BASE_DIR, "changelog")

# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/4.2/howto/static-files/
SITE_URL = "/"
STATIC_ROOT = str(BASE_DIR / "public" / "static")

STATIC_URL = settings.get("STATIC_URL", "/static/")

STATICFILES_DIRS = (
    # Staticfile path generated by webpack
    str(BASE_DIR / "public" / "assets"),
)

DEFAULT_AUTO_FIELD = "django.db.models.AutoField"

WEBPACK_LOADER = {
    "DEFAULT": {
        "BUNDLE_DIR_NAME": "bundles/",
        "STATS_FILE": str(BASE_DIR / "public" / "webpack-stats.json"),
    }
}

STATICFILES_FINDERS = (
    "django.contrib.staticfiles.finders.FileSystemFinder",
    "django.contrib.staticfiles.finders.AppDirectoriesFinder",
)

TEMPLATE_CONTEXT_PROCESSORS = (
    # the context to the templates
    "django.contrib.auth.context_processors.auth",
    "django.template.context_processors.request",
    "django.template.context_processors.csrf",
    "django.template.context_processors.i18n",
    "paasng.plat_admin.admin42.context_processors.admin_config",
)

TEMPLATE_DIRS = [str(BASE_DIR / "templates")]

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": list(TEMPLATE_DIRS),
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": list(TEMPLATE_CONTEXT_PROCESSORS),
        },
    },
]

REST_FRAMEWORK = {
    "EXCEPTION_HANDLER": "paasng.utils.views.custom_exception_handler",
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.LimitOffsetPagination",
    "PAGE_SIZE": 100,
    "TEST_REQUEST_DEFAULT_FORMAT": "json",
    "DEFAULT_AUTHENTICATION_CLASSES": ("rest_framework.authentication.SessionAuthentication",),
    # Custom datetime format with timezone offset: "2025-10-28 07:58:00 +0800"
    "DATETIME_FORMAT": "%Y-%m-%d %H:%M:%S %z",
    # TIPS: 覆盖 SearchFilter、OrderingFilter 的过滤参数，与应用列表保持用同样的搜索、排序字段
    "SEARCH_PARAM": "search_term",
    "ORDERING_PARAM": "order_by",
    # 增加为蓝鲸 API 规范设计的 Renderer
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
        # 可将 Response 转换为蓝鲸 API 规范所规定的格式： {"result": true, "message": "error", ...}
        "paasng.utils.views.BkStandardApiJSONRenderer",
    ],
}

# 自定义 drf-yasg 配置
SWAGGER_SETTINGS = {
    "DEFAULT_AUTO_SCHEMA_CLASS": "paasng.plat_admin.api_doc.extended_auto_schema.ExtendedSwaggerAutoSchema",
    "DEFAULT_GENERATOR_CLASS": "paasng.plat_admin.api_doc.generators.OpenAPISchemaGenerator",
}

MESSAGE_TAGS = {messages.ERROR: "danger"}

LOG_LEVEL = settings.get("LOG_LEVEL", default="INFO")

# Get the logging directory config, if configured the logs will be written to local directory
# in the configured format(json/text).
#
# 存放日志文件的目录，默认不打印任何日志文件
LOGGING_DIRECTORY = settings.get("LOGGING_DIRECTORY", default=None)
# 日志文件格式，可选值为：json/text
LOGGING_FILE_FORMAT = settings.get("LOGGING_FILE_FORMAT", default="json")

if LOGGING_DIRECTORY is None:
    logging_to_console = True
    logging_directory = None
else:
    logging_to_console = False
    # The dir allows both absolute and relative path, when it's relative, combine
    # the value with project's base directory
    logging_directory = Path(BASE_DIR) / Path(LOGGING_DIRECTORY)
    logging_directory.mkdir(exist_ok=True)

# 是否总是打印日志到控制台，默认关闭
LOGGING_ALWAYS_CONSOLE = settings.get("LOGGING_ALWAYS_CONSOLE", default=False)
if LOGGING_ALWAYS_CONSOLE:
    logging_to_console = True


def build_logging_config(log_level: str, to_console: bool, file_directory: Optional[Path], file_format: str) -> Dict:
    """Build the global logging config dict.

    :param log_level: The log level.
    :param to_console: If True, output the logs to the console.
    :param file_directory: If the value is not None, output the logs to the given directory.
    :param file_format: The format of the logging file, "json" or "text".
    :return: The logging config dict.
    """

    def _build_file_handler(log_path: Path, filename: str, format: str) -> Dict:
        formatter = "verbose_json" if format == "json" else "verbose"
        return {
            "class": "concurrent_log_handler.ConcurrentRotatingFileHandler",
            "level": log_level,
            "formatter": formatter,
            "filename": str(log_path / filename),
            # Set max file size to 100MB
            "maxBytes": 100 * 1024 * 1024,
            "backupCount": 5,
            "filters": ["request_id"],
        }

    handlers = []
    handlers_config: Dict[str, Any] = {
        "null": {"level": log_level, "class": "logging.NullHandler"},
        "mail_admins": {"level": log_level, "class": "django.utils.log.AdminEmailHandler"},
        "console": {
            "level": log_level,
            "class": "logging.StreamHandler",
            "formatter": "verbose",
            "filters": ["request_id"],
        },
    }
    if to_console:
        handlers.append("console")

    if file_directory:
        if file_format in ("json", "text"):
            base_filename = "main-celery" if is_in_celery_worker() else "main"
            filename = f"{base_filename}-{file_format}.log"
            handlers.append("file")
            handlers_config["file"] = _build_file_handler(file_directory, filename, file_format)
        else:
            raise ValueError(f"Invalid file_format: {file_format}")

    logging_dict = {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "verbose": {
                "format": "%(levelname)s [%(asctime)s] [%(request_id)s] %(name)s(ln:%(lineno)d): %(message)s",
                "datefmt": "%Y-%m-%d %H:%M:%S",
            },
            "verbose_json": {
                "()": "pythonjsonlogger.jsonlogger.JsonFormatter",
                "fmt": (
                    "%(levelname)s %(asctime)s %(pathname)s %(lineno)d %(funcName)s %(process)d %(thread)d %(message)s"
                ),
            },
            "simple": {"format": "%(levelname)s %(message)s"},
        },
        "filters": {
            "request_id": {"()": "paasng.utils.logging.RequestIDFilter"},
        },
        "handlers": handlers_config,
        "root": {"handlers": handlers, "level": log_level, "propagate": False},
        "loggers": {
            "django": {"handlers": ["null"], "level": log_level, "propagate": False},
            "django.request": {"handlers": handlers, "level": "ERROR", "propagate": False},
            "django.security": {"level": "INFO"},
            # 常用模块日志级别
            "paasng": {"level": "NOTSET"},
            "commands": {"handlers": handlers, "level": log_level, "propagate": False},
            # 设置第三方模块日志级别，避免日志过多
            "bkpaas_auth": {"level": "WARNING"},
            "apscheduler": {"level": "WARNING"},
            "requests": {"level": "ERROR"},
            "urllib3.connectionpool": {"level": "ERROR", "handlers": ["console"], "propagate": False},
            "boto3": {"level": "WARNING", "handlers": ["console"], "propagate": False},
            "botocore": {"level": "WARNING", "handlers": ["console"], "propagate": False},
            "console": {"level": "WARNING", "handlers": ["console"], "propagate": False},
            "iam": {
                "level": settings.get("IAM_LOG_LEVEL", "ERROR"),
                "handlers": handlers,
                "propagate": False,
            },
        },
    }
    if settings.get("LOGGING_ENABLE_SQL_QUERIES", False):
        logging_dict["loggers"]["django.db.backends"] = {  # type: ignore
            "handlers": handlers,
            "level": log_level,
            "propagate": True,
        }
    return logging_dict


LOGGING = build_logging_config(LOG_LEVEL, logging_to_console, logging_directory, LOGGING_FILE_FORMAT)

# 发送通知的渠道，如果没有配置，则仅记录日志并不调用发送通知的 API
BK_CMSI_ENABLED_METHODS = settings.get("BK_CMSI_ENABLED_METHODS", ["send_mail", "send_sms", "send_weixin"])

# ------------------------
# Django 基础配置（自定义）
# ------------------------

DATABASES = {}

# When running "collectstatic" command, the database config is not available, so we
# make it optional.
if default_db_conf := get_database_conf(settings):
    DATABASES["default"] = default_db_conf
if wl_db_conf := get_database_conf(settings, encrypted_url_var="WL_DATABASE_URL", env_var_prefix="WL_"):
    DATABASES["workloads"] = wl_db_conf

DATABASE_ROUTERS = ["paasng.core.core.storages.dbrouter.WorkloadsDBRouter"]

# == Redis 相关配置项，该 Redis 服务将被用于：缓存

# Redis 服务地址
REDIS_URL = settings.get("REDIS_URL", "redis://127.0.0.1:6379/0")
# Redis sentinel 模式配置
SENTINEL_MASTER_NAME = settings.get("SENTINEL_MASTER_NAME", "mymaster")
SENTINEL_PASSWORD = settings.get("SENTINEL_PASSWORD", "")

# 修改 Redis 连接时的 keepalive 配置，让连接更健壮
REDIS_CONNECTION_OPTIONS = {
    "socket_timeout": 3,
    "socket_connect_timeout": 3,
    "socket_keepalive": True,
    "socket_keepalive_options": get_default_keepalive_options(),
}

# == 缓存相关配置项
# DEFAULT_CACHE_CONFIG 优先级最高，若无该配置则检查是否配置 Redis，若存在则作为缓存, 否则使用临时文件作为缓存(仅适用于本地开发)
# WARNING: 生产环境请配置远程服务缓存, 如 RedisCache, DatabaseCache 等, 以保证多副本多 worker 时, 缓存数据一致, 否则可能无法正常工作
DEFAULT_CACHE_CONFIG = settings.get("DEFAULT_CACHE_CONFIG")
if DEFAULT_CACHE_CONFIG:
    CACHES = {"default": DEFAULT_CACHE_CONFIG}
elif REDIS_URL:
    CACHES = {
        "default": (
            cache_from_redis_sentinel_url(REDIS_URL, SENTINEL_MASTER_NAME, SENTINEL_PASSWORD)
            if is_redis_sentinel_backend(REDIS_URL)
            else cache_from_redis_url(REDIS_URL)
        )
    }
else:
    CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.filebased.FileBasedCache", "LOCATION": "/tmp/django_cache"}
    }

# 修改默认 Cookie 名称，避免冲突
SESSION_COOKIE_NAME = "bk_paas3_sessionid"
CSRF_COOKIE_NAME = "bk_paas3_csrftoken"

FORCE_SCRIPT_NAME = settings.get("FORCE_SCRIPT_NAME")
CSRF_COOKIE_DOMAIN = settings.get("CSRF_COOKIE_DOMAIN")
SESSION_COOKIE_DOMAIN = settings.get("SESSION_COOKIE_DOMAIN")
# Django 4.0 会参考 Origin Header，如果使用了 CSRF_COOKIE_NAME，就需要在 settings 中额外配置 CSRF_TRUSTED_ORIGINS
# 且必须配置协议和域名
# https://docs.djangoproject.com/en/dev/releases/4.0/#format-change
BK_COOKIE_DOMAIN = settings.get("BK_COOKIE_DOMAIN")
# 正式环境 CSRF_COOKIE_DOMAIN 并未设置，所以默认值直接用通配符
CSRF_TRUSTED_ORIGINS = settings.get(
    "CSRF_TRUSTED_ORIGINS", [f"http://*{BK_COOKIE_DOMAIN}", f"https://*{BK_COOKIE_DOMAIN}"]
)

# 蓝鲸登录票据在 Cookie 中的名称，权限中心 API 未接入 APIGW，访问时需要提供登录态信息
BK_COOKIE_NAME = settings.get("BK_COOKIE_NAME", "bk_token")

# 允许通过什么域名访问服务，详见：https://docs.djangoproject.com/zh-hans/3.2/ref/settings/#allowed-hosts
ALLOWED_HOSTS = settings.get("ALLOWED_HOSTS", ["*"])

# CORS 请求跨域相关配置

# CORS 允许的来源
CORS_ORIGIN_REGEX_WHITELIST = settings.get("CORS_ORIGIN_REGEX_WHITELIST", [])

CORS_ORIGIN_ALLOW_ALL = settings.get("CORS_ORIGIN_ALLOW_ALL", False)

# 默认允许通过通过跨域请求传递 Cookie，默认允许
CORS_ALLOW_CREDENTIALS = True

# 跨域请求弹窗策略
# https://docs.djangoproject.com/en/4.2/topics/security/#cross-origin-opener-policy
SECURE_CROSS_ORIGIN_OPENER_POLICY = "unsafe-none"

# ============================ Celery 相关配置 ============================

CELERY_BROKER_URL = settings.get("CELERY_BROKER_URL", REDIS_URL)
CELERY_RESULT_BACKEND = settings.get("CELERY_RESULT_BACKEND", REDIS_URL)

if settings.get("CELERY_BROKER_HEARTBEAT", _notset) != _notset:
    CELERY_BROKER_HEARTBEAT = settings.get("CELERY_BROKER_HEARTBEAT")

# Celery 格式 / 时区相关配置
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = "Asia/Shanghai"
CELERY_ENABLE_UTC = False

CELERY_BROKER_TRANSPORT_OPTIONS = settings.get("CELERY_BROKER_TRANSPORT_OPTIONS", {})

if not CELERY_BROKER_TRANSPORT_OPTIONS and is_redis_backend(CELERY_BROKER_URL):
    # Set redis connection timeout and keep-alive to lower values
    CELERY_BROKER_TRANSPORT_OPTIONS = copy.deepcopy(REDIS_CONNECTION_OPTIONS)
    if is_redis_sentinel_backend(CELERY_BROKER_URL):
        # 添加 sentinel 配置
        CELERY_BROKER_TRANSPORT_OPTIONS.update(
            {
                "master_name": settings.get("CELERY_BROKER_SENTINEL_MASTER_NAME", SENTINEL_MASTER_NAME),
                "sentinel_kwargs": {"password": settings.get("CELERY_BROKER_SENTINEL_PASSWORD", SENTINEL_PASSWORD)},
            }
        )

if is_redis_sentinel_backend(CELERY_RESULT_BACKEND):
    # 添加 sentinel 配置
    CELERY_RESULT_BACKEND_TRANSPORT_OPTIONS = {
        "master_name": settings.get("CELERY_RESULT_BACKEND_SENTINEL_MASTER_NAME", SENTINEL_MASTER_NAME),
        "sentinel_kwargs": {"password": settings.get("CELERY_RESULT_BACKEND_SENTINEL_PASSWORD", SENTINEL_PASSWORD)},
    }

# Celery TLS 证书配置
CELERY_BROKER_USE_SSL = settings.get("CELERY_BROKER_USE_SSL") or None

if CELERY_BROKER_USE_SSL and isinstance(CELERY_BROKER_USE_SSL, dict):
    for k, v in CELERY_BROKER_USE_SSL.items():
        # 环境变量中只会将其设置为 bool 值，这里需要手动转换成 ssl 的枚举类值
        # 兼容 amqp -> cert_reqs, redis -> ssl_cert_reqs 两种 key
        # ref: https://docs.celeryq.dev/en/stable/userguide/configuration.html#broker-use-ssl
        if k in ["cert_reqs", "ssl_cert_reqs"]:
            # 只有显式指定为 False，才允许跳过证书检查
            CELERY_BROKER_USE_SSL[k] = ssl.CERT_NONE if v is False else ssl.CERT_REQUIRED

# Celery 队列名称
CELERY_TASK_DEFAULT_QUEUE = os.environ.get("CELERY_TASK_DEFAULT_QUEUE", "celery")

# 用于生成唯一且有意义的 ID 的函数导入路径，默认复用增强服务模块下的工具函数，一般情况下无需调整
UNIQUE_ID_GEN_FUNC = "paasng.accessories.services.utils.gen_unique_id"

# --------
# 系统配置
# --------

# 调用蓝鲸 API 的鉴权信息（BK_APP_CODE 用固定值）
BK_APP_CODE = settings.get("BK_APP_CODE", "bk_paas3")
BK_APP_SECRET = settings.get("BK_APP_SECRET", "")

# 是否启用多租户模式，本配置项仅支持在初次部署时配置，部署后不支持动态调整
ENABLE_MULTI_TENANT_MODE = settings.get("ENABLE_MULTI_TENANT_MODE", False)

# 管理者用户：拥有全量应用权限（经权限中心鉴权）
# 多租户模式下使用 bk-admin，非多租户模式下使用 admin（保持向后兼容）
_DEFAULT_ADMIN_USERNAME = "bk-admin" if ENABLE_MULTI_TENANT_MODE else "admin"
ADMIN_USERNAME = settings.get("ADMIN_USERNAME", _DEFAULT_ADMIN_USERNAME)

# PaaS 2.0 在权限中心注册的系统ID （并非是平台的 Code）
IAM_SYSTEM_ID = settings.get("IAM_SYSTEM_ID", default="bk_paas")

# PaaS 3.0 在权限中心注册的系统 ID
IAM_PAAS_V3_SYSTEM_ID = settings.get("IAM_PAAS_V3_SYSTEM_ID", default="bk_paas3")

# 请求权限中心的鉴权信息
IAM_APP_CODE = settings.get("IAM_APP_CODE", default=BK_APP_CODE)
IAM_APP_SECRET = settings.get("IAM_APP_SECRET", default=BK_APP_SECRET)

# 额外指定的用于存储 migration 文件的 APP
# https://github.com/TencentBlueKing/iam-python-sdk/blob/master/docs/usage.md#21-django-migration
BK_IAM_MIGRATION_APP_NAME = "bkpaas_iam_migration"

# 跳过初始化已有应用数据到权限中心（注意：仅跳过初始化数据，所有权限相关的操作还是依赖权限中心）
BK_IAM_SKIP = settings.get("BK_IAM_SKIP", False)

# IAM 权限生效时间（单位：秒）
# 权限中心的用户组授权是异步行为，即创建用户组，添加用户，对组授权后需要等待一段时间（10-20秒左右）才能鉴权
# 因此需要在应用创建后的一定的时间内，对创建者（拥有应用最高权限）的操作进行权限豁免以保证功能可正常使用
# 退出用户组同理，因此在退出的一定时间内，需要先 exclude 掉避免退出后还可以看到应用的问题
IAM_PERM_EFFECTIVE_TIMEDELTA = settings.get("BK_IAM_PERM_EFFECTIVE_TIMEDELTA", 5 * 60)

# 蓝鲸 ESB 是否可用，用于内置环境变量的配置项，同时也决定是否允许申请组件 API 权限
BK_ESB_ENABLED = settings.get("BK_ESB_ENABLED", False)
# 蓝鲸的云 API 地址，用于内置环境变量的配置项
BK_COMPONENT_API_URL = settings.get("BK_COMPONENT_API_URL", "")
# 蓝鲸的组件 API 地址，网关 SDK 依赖该配置项（该项值与 BK_COMPONENT_API_URL 一致）
COMPONENT_SYSTEM_HOST = settings.get("COMPONENT_SYSTEM_HOST", BK_COMPONENT_API_URL)
# 蓝鲸的组件 API 测试环境地址
COMPONENT_SYSTEM_HOST_IN_TEST = settings.get("COMPONENT_SYSTEM_HOST_IN_TEST", "http://localhost:8080")

BK_APIGW_NAME = settings.get("BK_APIGW_NAME")
# 网关运行环境
# TODO BK_LESSCODE_APIGW_STAGE 和 BK_IAM_APIGW_SERVICE_STAGE 考虑复用 APIGW_ENVIRONMENT?
APIGW_ENVIRONMENT = settings.get("APIGW_ENVIRONMENT", "prod")
# 网关 API 访问地址模板
BK_API_URL_TMPL = settings.get("BK_API_URL_TMPL", "http://localhost:8080/api/{api_name}/")
# 网关 API 默认网关环境
BK_API_DEFAULT_STAGE_MAPPINGS = settings.get("BK_API_DEFAULT_STAGE_MAPPINGS", {})
# 上云版预发布环境是与 API 网关的测试环境联调，所以需要单独配置这个配置项。其他环境直接使用 BK_API_URL_TMPL 的值即可，无需单独配置
BK_API_URL_TMPL_FOR_APIGW = settings.get("BK_API_URL_TMPL_FOR_APIGW", BK_API_URL_TMPL)

# 开发者中心 region 与 APIGW user_auth_type 的对应关系
REGION_TO_USER_AUTH_TYPE_MAP = settings.get("REGION_TO_USER_AUTH_TYPE_MAP", {"default": "default"})

# 提供 metrics 接口用的 client token 列表
METRIC_CLIENT_TOKEN_DICT = settings.get("METRIC_CLIENT_TOKEN_DICT", {})

# 是否默认允许创建 Smart 应用
IS_ALLOW_CREATE_SMART_APP_BY_DEFAULT = settings.get("IS_ALLOW_CREATE_SMART_APP_BY_DEFAULT", True)

# 是否允许通过开发者中心直接创建云原生应用, 关闭后仅 ALLOW_CREATE_CLOUD_NATIVE_APP 用户特性放行
# 关闭后平台管理员同样无法直接创建, 需在 平台管理 -> 用户管理 -> 用户特性 中为指定用户(含管理员)添加并开启该特性
IS_ALLOW_CREATE_CLOUD_NATIVE_APP_BY_DEFAULT = settings.get("IS_ALLOW_CREATE_CLOUD_NATIVE_APP_BY_DEFAULT", True)

# 使用“应用迁移”功能，迁移到云原生应用时所使用的目标集群名称
MGRLEGACY_CLOUD_NATIVE_TARGET_CLUSTER = settings.get("MGRLEGACY_CLOUD_NATIVE_TARGET_CLUSTER", "")

# 开发者中心使用的 k8s 集群组件（helm chart 名称）
BKPAAS_K8S_CLUSTER_COMPONENTS = settings.get(
    "BKPAAS_K8S_CLUSTER_COMPONENTS",
    [
        "bk-ingress-nginx",
        "bkapp-log-collection",
        "bkpaas-app-operator",
        "bcs-general-pod-autoscaler",
    ],
)

# 开发者安装的集群组件 Helm 仓库名（默认为 BCS 的公共仓库 -> public-repo）
CLUSTER_COMPONENT_HELM_REPO = settings.get("CLUSTER_COMPONENT_HELM_REPO", "public-repo")

# ---------------
# HealthZ 配置
# ---------------

# healthz: 将使用该 token 校验调用方身份，必须设置为有效字符串后方能生效
HEALTHZ_TOKEN = settings.get("HEALTHZ_TOKEN")

# 已启用探针列表
# 参照 paasng.misc.monitoring.healthz.probes 中包含的探针配置
HEALTHZ_PROBES = settings.get(
    "HEALTHZ_PROBES",
    [
        "paasng.misc.monitoring.healthz.probes.PlatformMysqlProbe",
        "paasng.misc.monitoring.healthz.probes.WorkloadsMysqlProbe",
        "paasng.misc.monitoring.healthz.probes.PlatformRedisProbe",
        "paasng.misc.monitoring.healthz.probes.ServiceHubProbe",
        "paasng.misc.monitoring.healthz.probes.PlatformBlobStoreProbe",
        "paasng.misc.monitoring.healthz.probes.BKIAMProbe",
    ],
)

# 蓝鲸的组件 API 的 Healthz 地址
COMPONENT_SYSTEM_HEALTHZ_URL = settings.get("COMPONENT_SYSTEM_HEALTHZ_URL", "http://localhost:8080")
# API 网关的 Healthz 地址
APIGW_HEALTHZ_URL = settings.get("APIGW_HEALTHZ_URL", "http://localhost:8080")

# ---------------
# 平台基础功能配置
# ---------------

# 是否自动创建用户，默认打开，关闭后新用户将无法访问
AUTO_CREATE_REGULAR_USER = settings.get("AUTO_CREATE_REGULAR_USER", True)

# 每个应用下最多创建的模块数量
MAX_MODULES_COUNT_PER_APPLICATION = settings.get("MAX_MODULES_COUNT_PER_APPLICATION", default=10, cast="@int")
# 应用单个模块允许创建的最大 process 数量
MAX_PROCESSES_PER_MODULE = settings.get("MAX_PROCESSES_PER_MODULE", default=16, cast="@int")
# 自动清理多余镜像功能-单个模块下最多保留的历史镜像数量
MAX_RESERVED_IMAGES_PER_MODULE = settings.get("MAX_RESERVED_IMAGES_PER_MODULE", default=10, cast="@int")

PAAS_LEGACY_DBCONF = get_database_conf(
    settings, encrypted_url_var="PAAS_LEGACY_DATABASE_URL", env_var_prefix="PAAS_LEGACY_", for_tests=RUNNING_TESTS
)

# 旧版本 PaaS 数据库，敏感字段所使用的加密 key
PAAS_LEGACY_DB_ENCRYPT_KEY = settings.get("PAAS_LEGACY_DB_ENCRYPT_KEY")


# RESERVED_APP_CODE_PREFIXES 包含与应用代码相关的敏感前缀，配置后，平台将不允许用户使用这些前缀创建应用
RESERVED_APP_CODE_PREFIXES = settings.get("RESERVED_APP_CODE_PREFIXES", ["bk-"])

# ---------------
# 对象存储配置
# ---------------

BLOBSTORE_TYPE = settings.get("BLOBSTORE_TYPE")

# 应用构件包所使用对象存储配置
BLOBSTORE_S3_ENDPOINT = settings.get("BLOBSTORE_S3_ENDPOINT", default="http://127.0.0.1:9100")
BLOBSTORE_S3_ACCESS_KEY = settings.get("BLOBSTORE_S3_ACCESS_KEY", default="minio")
BLOBSTORE_S3_SECRET_KEY = settings.get("BLOBSTORE_S3_SECRET_KEY", default="")

# 对象存储 SDK 额外配置项，使用 minio 服务必须启用该配置
BLOBSTORE_S3_REGION_NAME = settings.get("BLOBSTORE_S3_REGION_NAME", "us-east-1")
BLOBSTORE_S3_SIG_VERSION = settings.get("BLOBSTORE_S3_SIG_VERSION", "s3v4")

# 用于存储 Logo 图片，默认与 BlobStore 使用相同配置
RGW_ENDPOINT_URL = settings.get("RGW_ENDPOINT_URL", default=BLOBSTORE_S3_ENDPOINT)
RGW_ACCESS_KEY_ID = settings.get("RGW_ACCESS_KEY_ID", default=BLOBSTORE_S3_ACCESS_KEY)
RGW_SECRET_ACCESS_KEY = settings.get("RGW_SECRET_ACCESS_KEY", default=BLOBSTORE_S3_SECRET_KEY)
RGW_STORAGE_BUCKET_NAME = "app-logo"

# 当配置该项时，使用 BK-Repo 而不是 S3 作为 BlobStore 存储
BLOBSTORE_BKREPO_CONFIG = settings.get("BLOBSTORE_BKREPO_CONFIG")
# bkrepo 项目名称，仅在创建项目时使用。bkrepo 的项目 ID 在 BLOBSTORE_BKREPO_CONFIG["PROJECT"] 中定义
# NOTE: 按目前 bkrepo 的规则，启用/关闭多租户模式的情况下:
# 关闭多租户: 项目 ID == 项目名称
# 启用多租户: 项目 ID == f"{租户 ID}_{项目名称}"
BLOBSTORE_BKREPO_PROJECT_NAME = settings.get("BLOBSTORE_BKREPO_PROJECT_NAME", "bkpaas")

# 增强服务 LOGO bucket
SERVICE_LOGO_BUCKET = settings.get("SERVICE_LOGO_BUCKET", "bkpaas3-platform-assets")
# 应用 Logo 存储 bucket 名称
APP_LOGO_BUCKET = settings.get("APP_LOGO_BUCKET", "bkpaas3-apps-logo")
# 应用 Logo 缓存时间设置
APP_LOGO_MAX_AGE = str(30 * 24 * 3600)
# 插件 Logo 存储 bucket 名称
PLUGIN_LOGO_BUCKET = settings.get("PLUGIN_LOGO_BUCKET", "bkpaas3-plugin-logo")
# 插件 Logo 缓存时间设置
PLUGIN_LOGO_MAX_AGE = str(30 * 24 * 3600)

# 蓝鲸PaaS平台访问地址，用于平台访问链接拼接与内置环境变量的配置项
BKPAAS_URL = settings.get("BKPAAS_URL", "")

# 蓝鲸 PaaS2.0 平台访问地址，用于平台访问链接拼接与内置环境变量的配置项
BK_PAAS2_URL = settings.get("BK_PAAS2_URL", "")

# 蓝鲸 PaaS2.0 平台内网访问地址，用于内置环境变量的配置项
BK_PAAS2_INNER_URL = settings.get("BK_PAAS2_INNER_URL", BK_PAAS2_URL)

# 应用默认 Logo 图片地址
APPLICATION_DEFAULT_LOGO = settings.get("APPLICATION_DEFAULT_LOGO", f"{BKPAAS_URL}/static/images/default_logo.png")

# 插件应用默认 Logo 图片地址
PLUGIN_APP_DEFAULT_LOGO = settings.get("PLUGIN_APP_DEFAULT_LOGO", APPLICATION_DEFAULT_LOGO)

# 蓝鲸 SSM 平台访问地址, 用于 access_token 验证
BK_SSM_URL = settings.get("BK_SSM_URL", "")

# deprecated：权限中心内网访问地址，用于对接权限中心.
# bk-iam sdk version >= 2.0.2 时, BK_IAM_V3_INNER_URL 已废弃
BK_IAM_V3_INNER_URL = settings.get("BK_IAM_V3_INNER_URL", "http://localhost:8080")

# 访问的权限中心 APIGW 版本
BK_IAM_APIGW_SERVICE_STAGE = settings.get("BK_IAM_APIGW_SERVICE_STAGE", "stage")

# 本部署环境对接的权限中心版本，取值需与 paasng.infras.iam.base.constants.IAMVersion 一致
# note: V3 与 V4 的授权数据完全隔离，配置粒度是整个部署环境，不支持按功能模块或按应用混用
BK_IAM_VERSION = settings.get("BK_IAM_VERSION", IAM_VERSION_V3)

# 权限中心 V4 的网关环境。V4 的网关名为 bkiam，与 V3 的 bk-iam 是两个独立网关
BK_IAM_V4_APIGW_SERVICE_STAGE = settings.get("BK_IAM_V4_APIGW_SERVICE_STAGE", "prod")

# 权限中心 V4 的访问地址，用于注入应用内置环境变量与生成权限申请链接
BK_IAM_V4_URL = settings.get("BK_IAM_V4_URL", "")

# 权限中心 V3 的访问地址。插件用户组只存在于 V3，切到 V4 后仍需它拼申请链接，故不可缺省
BK_IAM_URL = settings.get("BK_IAM_URL", "")

# 版本开关取值非法、或 V4 环境的必填配置缺失时，启动即失败，不留到运行时才暴露
validate_iam_settings(
    BK_IAM_VERSION,
    {
        "BK_IAM_V4_URL": BK_IAM_V4_URL,
        # 漏配时插件申请链接会拼成没有主机名的相对路径，静默失效
        "BK_IAM_URL": BK_IAM_URL,
    },
)

# 参数说明 https://github.com/TencentBlueKing/iam-python-sdk/blob/master/docs/usage.md#22-config
# bk-iam sdk version >= 2.0.2 时, 只能通过 apigateway 访问 iam
BK_IAM_USE_APIGATEWAY = True

BK_IAM_APIGATEWAY_URL = settings.get(
    "BK_IAM_APIGATEWAY_URL", f"{BK_API_URL_TMPL.format(api_name='bk-iam')}/{BK_IAM_APIGW_SERVICE_STAGE}"
)

# 权限中心回调地址（provider api）
# 会存在开发者中心访问地址是 https 协议，但是 API 只能用 http 协议的情况，所以不能直接用 BKPAAS_URL
# ITSM 回调地址也复用了这个变量，修改变量名会涉及到 helm values 等多个地方同时修改，暂时先保留这个变量名
BK_IAM_RESOURCE_API_HOST = settings.get("BK_IAM_RESOURCE_API_HOST", BKPAAS_URL)

# 权限中心应用ID，用于拼接权限中心的在桌面的访问地址
BK_IAM_V3_APP_CODE = "bk_iam"

# 蓝鲸根域名
BK_DOMAIN = settings.get("BK_DOMAIN", "")
# 蓝鲸 PaaS 平台数据库类型（可通过 helm values 配置相关值）
BKPAAS_DB_TYPE = settings.get("BKPAAS_DB_TYPE", "mysql")
# 蓝鲸平台体系的地址，用于内置环境变量的配置项
BK_CC_URL = settings.get("BK_CC_URL", "")
BK_JOB_URL = settings.get("BK_JOB_URL", "")
BK_USER_URL = settings.get("BK_USER_URL", "")
BK_MONITORV3_URL = settings.get("BK_MONITORV3_URL", "")
BK_LOG_URL = settings.get("BK_LOG_URL", "")
BK_REPO_URL = settings.get("BK_REPO_URL", "")
BK_CI_URL = settings.get("BK_CI_URL", "")
BK_CODECC_URL = settings.get("BK_CODECC_URL", "")
BK_TURBO_URL = settings.get("BK_TURBO_URL", "")
BK_PIPELINE_URL = settings.get("BK_PIPELINE_URL", "")
BK_NODEMAN_URL = settings.get("BK_NODEMAN_URL", "")
# 节点管理 3.0 访问地址，用于内置环境变量 BKPAAS_NODEMGR_URL
BK_NODEMGR_URL = settings.get("BK_NODEMGR_URL", "")
BK_BCS_URL = settings.get("BK_BCS_URL", "")
BK_BSCP_URL = settings.get("BK_BSCP_URL", "")
BK_AUDIT_URL = settings.get("BK_AUDIT_URL", "")
# 蓝鲸产品 title/footer/name/logo 等资源自定义配置的路径
BK_SHARED_RES_URL = settings.get("BK_SHARED_RES_URL", "")

# 兼容 PaaS 2.0 注入的内置环境变量，确保应用迁移到 PaaS 3.0 后内置系统环境变量仍然有效
BK_PAAS2_PLATFORM_ENVS = settings.get(
    "BK_PAAS2_PLATFORM_ENVS",
    {
        "BK_IAM_INNER_HOST": {
            "value": settings.get("BK_IAM_INNER_URL", "http://:"),
            "description": _("蓝鲸权限中心旧版地址，建议切换为 BKPAAS_IAM_URL"),
        },
        "BK_IAM_V3_APP_CODE": {
            "value": settings.get("BK_IAM_V3_APP_CODE", "bk_iam"),
            "description": _("蓝鲸权限中心的应用ID"),
        },
        # note: PaaS 2.0 遗留的兼容变量，语义固定为 V3 地址，不随 BK_IAM_VERSION 变化。
        # 应用应改用随版本生效的 BKPAAS_IAM_URL
        "BK_IAM_V3_INNER_HOST": {
            "value": BK_IAM_V3_INNER_URL,
            "description": _("蓝鲸权限中心内网访问地址，建议切换为 BKPAAS_IAM_URL"),
        },
        "BK_CC_HOST": {"value": BK_CC_URL, "description": _("蓝鲸配置平台访问地址，建议切换为 BKPAAS_CC_URL")},
        "BK_JOB_HOST": {"value": BK_JOB_URL, "description": _("蓝鲸作业平台访问地址，建议切换为 BKPAAS_JOB_URL")},
    },
)

# 当前环境实际生效的权限中心访问地址，随 BK_IAM_VERSION 取对应版本的值。
# 注入应用的内置环境变量 BKPAAS_IAM_URL 与权限申请链接均使用该值
BK_IAM_EFFECTIVE_URL = BK_IAM_V4_URL if BK_IAM_VERSION == IAM_VERSION_V4 else BK_IAM_URL

# 用户组申请页路径按版本硬编码，不做成配置项：现状即硬编码，新增配置只会增加运维维护面。
# 应用侧随 BK_IAM_VERSION 切路径；插件用户组只存在于 V3，必须固定走 V3，见下方 PLUGIN 模板。
BK_IAM_V3_USER_GROUP_APPLY_PATH = "/apply-join-user-group?id={user_group_id}"
# FIXME: V4 加入用户组页路径尚未完全确认，暂按此值落地
# 完整形态示例：{BK_IAM_V4_URL}/permission/apply?tab=group&groupID={user_group_id}
BK_IAM_V4_USER_GROUP_APPLY_PATH = "/permission/apply?tab=group&groupID={user_group_id}"

# 应用侧用户组申请链接。域名与路径必须同属一个版本，不得混搭
BK_IAM_USER_GROUP_APPLY_TMPL = BK_IAM_EFFECTIVE_URL + (
    BK_IAM_V4_USER_GROUP_APPLY_PATH if BK_IAM_VERSION == IAM_VERSION_V4 else BK_IAM_V3_USER_GROUP_APPLY_PATH
)

# 插件用户组由 V3 网关创建，申请链接不得随 BK_IAM_VERSION 切到 V4，否则会指向错误域名上的无效 ID
BK_IAM_PLUGIN_USER_GROUP_APPLY_TMPL = BK_IAM_URL + BK_IAM_V3_USER_GROUP_APPLY_PATH

# 应用移动端访问地址，用于渲染模板与内置环境变量的配置项
BKPAAS_WEIXIN_URL_MAP = settings.get(
    "BKPAAS_WEIXIN_URL_MAP",
    {
        "stag": "http://localhost:8080/",
        "prod": "http://localhost:8080/",
    },
)
# 应用移动端允许的域名后缀，如果为空列表，允许任意域名
MOBILE_DOAMIN_SUFFIXS = settings.get("MOBILE_DOAMIN_SUFFIXS", [".example.com"])

# 统一登录页面地址，用于模板渲染与内置环境变量的配置项
LOGIN_FULL = settings.get("LOGIN_FULL", f"{BK_PAAS2_URL}/login/")
LOGIN_SIMPLE = settings.get("LOGIN_SIMPLE", f"{BK_PAAS2_URL}/login/plain/")

# 蓝鲸统一登录服务地址，用于平台登录
BK_LOGIN_API_URL = settings.get("BK_LOGIN_API_URL", LOGIN_FULL)

# 蓝鲸桌面访问地址，用于内置环境变量
BK_CONSOLE_URL = settings.get("BK_CONSOLE_URL", f"{BK_PAAS2_URL}/console/")

# 用于测试的无意义的应用 template 名称
DUMMY_TEMPLATE_NAME = "dummy_template"

# 默认 Region 名称
DEFAULT_REGION_NAME = settings.get("DEFAULT_REGION_NAME", "default")

DEFAULT_REGION_TEMPLATE = {
    "name": "default",
    "display_name": "默认版",
    "basic_info": {
        "description": "默认版",
        "link_production_app": BK_CONSOLE_URL + "?app={code}",
        "extra_logo_bucket_info": {},
        "legacy_deploy_version": "default",
        "built_in_config_var": {
            "LOGIN_URL": {
                "stag": LOGIN_FULL,
                "prod": LOGIN_FULL,
            },
            "REMOTE_STATIC_URL": {
                "stag": "http://example.com/static_api/",
                "prod": "http://example.com/static_api/",
            },
        },
    },
    "enabled_feature_flags": [],
    # 应用是否需要写入蓝鲸体系其他系统访问地址的环境变量
    "provide_env_vars_platform": True,
}

REGION_CONFIGS = settings.get("REGION_CONFIGS", {"regions": [copy.deepcopy(DEFAULT_REGION_TEMPLATE)]})

# 蓝鲸 OAuth 服务地址（用于纳管蓝鲸应用 bk_app_code/bk_app_secret/）
BK_OAUTH_API_URL = settings.get("BK_OAUTH_API_URL", "http://localhost:8080")

# --------
# 用户鉴权模块 bkpaas_auth SDK 相关配置
# --------

# 解析通过 API Gateway 的请求，该值为空时跳过解析
APIGW_PUBLIC_KEY = settings.get("APIGW_PUBLIC_KEY", "")

# 是否启用多租户模式, 需要和 ENABLE_MULTI_TENANT_MODE 保持一致
BKAUTH_ENABLE_MULTI_TENANT_MODE = ENABLE_MULTI_TENANT_MODE

BKAUTH_DEFAULT_PROVIDER_TYPE = settings.get("BKAUTH_DEFAULT_PROVIDER_TYPE", "BK")
BKAUTH_BACKEND_TYPE = settings.get("BKAUTH_BACKEND_TYPE", "bk_token")
BKAUTH_TOKEN_APP_CODE = settings.get("BKAUTH_TOKEN_APP_CODE", BK_APP_CODE)
BKAUTH_TOKEN_SECRET_KEY = settings.get("BKAUTH_TOKEN_SECRET_KEY", BK_APP_SECRET)

# 如果当前环境没有 bk-login 网关，则设置 BKAUTH_USER_INFO_APIGW_URL 为空字符串, bkpaas_auth 将使用 BKAUTH_USER_COOKIE_VERIFY_URL
# 如果设置了有效的 BKAUTH_USER_INFO_APIGW_URL, BKAUTH_USER_COOKIE_VERIFY_URL 配置将被忽略, 使用网关进行用户身份校验
# 多租户模式下(BKAUTH_ENABLE_MULTI_TENANT_MODE=True)必须设置有效的 BKAUTH_USER_INFO_APIGW_URL, 否则无法使用租户功能
BKAUTH_BK_LOGIN_APIGW_STAGE = settings.get("BKAUTH_BK_LOGIN_APIGW_STAGE", "prod")
BKAUTH_USER_INFO_APIGW_URL = settings.get(
    "BKAUTH_USER_INFO_APIGW_URL",
    f"{BK_API_URL_TMPL.format(api_name='bk-login')}/{BKAUTH_BK_LOGIN_APIGW_STAGE}/login/api/v3/open/bk-tokens/userinfo/",
)
BKAUTH_USER_COOKIE_VERIFY_URL = settings.get("BKAUTH_USER_COOKIE_VERIFY_URL", f"{BK_LOGIN_API_URL}/api/v3/is_login/")

BKAUTH_TOKEN_USER_INFO_ENDPOINT = settings.get(
    "BKAUTH_TOKEN_USER_INFO_ENDPOINT", f"{BK_COMPONENT_API_URL}/api/c/compapi/v2/bk_login/get_user/"
)
BKAUTH_TOKEN_GRANT_ENDPOINT = settings.get("BKAUTH_TOKEN_GRANT_ENDPOINT")
BKAUTH_TOKEN_CHECK_ENDPOINT = settings.get("BKAUTH_TOKEN_CHECK_ENDPOINT")
BKAUTH_BK_LOGIN_DOMAIN = settings.get("BKAUTH_BK_LOGIN_DOMAIN")
BKAUTH_BK_LOGIN_PATH = settings.get("BKAUTH_BK_LOGIN_PATH", "/")

# [admin] 管理后台页面的人员选择器的数据接口地址
USER_SELECTOR_LIST_API = f"{BK_COMPONENT_API_URL}/api/c/compapi/v2/usermanage/fs_list_users/"

# 用户类型，默认为蓝鲸用户
USER_TYPE = settings.get("USER_TYPE", ProviderType.BK.value)
# 转换为枚举类型
USER_TYPE = ProviderType(USER_TYPE)

# ---------------
# 云 API 相关配置
# ---------------

# 获取应用态的 AccessToken 的 API 地址
TOKEN_AUTH_ENDPOINT = settings.get("TOKEN_AUTH_ENDPOINT", f"{BK_SSM_URL}/api/v1/auth/access-tokens")
TOKEN_REFRESH_ENDPOINT = settings.get("TOKEN_REFRESH_ENDPOINT", f"{BK_SSM_URL}/api/v1/auth/access-tokens/refresh")
AUTH_ENV_NAME = settings.get("AUTH_ENV_NAME", "prod")

# 请求 Token 服务所使用的默认 App Code 与 Secret
CLI_AUTH_CODE = settings.get("CLI_AUTH_CODE", "")
CLI_AUTH_SECRET = settings.get("CLI_AUTH_SECRET", "")

# === 插件应用相关
# 是否允许创建蓝鲸插件应用
IS_ALLOW_CREATE_BK_PLUGIN_APP = settings.get("IS_ALLOW_CREATE_BK_PLUGIN_APP", False)

# 是否开启插件开发功能
IS_ALLOW_PLUGIN_CENTER = settings.get("IS_ALLOW_PLUGIN_CENTER", False)

# 管理插件应用的 API 网关时所使用的配置：
BK_PLUGIN_APIGW_SERVICE_STAGE = settings.get("BK_PLUGIN_APIGW_SERVICE_STAGE", "prod")  # 环境（stage）
BK_PLUGIN_APIGW_SERVICE_USER_AUTH_TYPE = settings.get("BK_PLUGIN_APIGW_SERVICE_USER_AUTH_TYPE", "default")  # 用户类型

# 插件仓库的可见范围:私有项目 visibility_level = 0; 公共项目 visibility_level = 10
PLUGIN_VISIBILTY_LEVEL = settings.get("PLUGIN_VISIBILTY_LEVEL", 10)

# -------------
# 引擎相关配置项
# -------------

# === 环境变量相关配置
#
# 系统环境变量使用的前缀
CONFIGVAR_SYSTEM_PREFIX = "BKPAAS_"
# 环境变量保留字段列表
CONFIGVAR_PROTECTED_NAMES = (
    "SLUG_URL",
    "HOME",
    "S3CMD_CONF",
    "HOSTNAME",
)
# 环境变量保留前缀列表
CONFIGVAR_PROTECTED_PREFIXES = settings.get("CONFIGVAR_PROTECTED_PREFIXES", ["BKPAAS_", "KUBERNETES_"])

# 用于校验内部服务间请求的 JWT 配置，携带用以下任何一个 key 签名的 JWT 的请求会被认为有效
PAAS_SERVICE_JWT_CLIENTS = get_paas_service_jwt_clients(settings)

# 应用构件包所使用对象存储配置
# Bucket 名称：保存应用源码包、初始化代码
BLOBSTORE_BUCKET_APP_SOURCE = settings.get("BLOBSTORE_BUCKET_APP_SOURCE", "bkpaas3-slug-packages")
# Bucket 名称：保存应用模板代码
BLOBSTORE_BUCKET_TEMPLATES = settings.get("BLOBSTORE_BUCKET_TEMPLATES", "bkpaas3-apps-tmpls")
# Bucket 名称：存储源码包
BLOBSTORE_BUCKET_AP_PACKAGES = settings.get("BLOBSTORE_BUCKET_AP_PACKAGES", "bkpaas3-source-packages")

# S-Mart 应用默认增强服务配置信息
SMART_APP_DEFAULT_SERVICES_CONFIG = settings.get("SMART_APP_DEFAULT_SERVICES_CONFIG", {"mysql": {}})

# 针对 slug 环境对敏感信息加密密钥
SLUG_ENCRYPT_SECRET_KEY = settings.get("SLUG_ENCRYPT_SECRET_KEY", BKKRILL_ENCRYPT_SECRET_KEY)

# 默认进程规格套餐名称
DEFAULT_PROC_SPEC_PLAN = "Starter"
PREMIUM_PROC_SPEC_PLAN = "4C2G5R"
ULTIMATE_PROC_SPEC_PLAN = "4C4G5R"

# 应用副本数相关配置：

# 按照进程名称与环境，配置默认副本数
ENGINE_PROC_REPLICAS_BY_TYPE = {
    # （进程类型, 环境名称）： 副本数量
    ("web", "stag"): 1,
    ("web", "prod"): 2,
}

# 如果应用源码打包后超过该尺寸，打印警告信息
ENGINE_APP_SOURCE_SIZE_WARNING_THRESHOLD_MB = 300

# 可恢复下架操作的最长时限
ENGINE_OFFLINE_RESUMABLE_SECS = 60

# == 应用运行时相关配置
#
# 默认运行时镜像名称
DEFAULT_RUNTIME_IMAGES = settings.get("DEFAULT_RUNTIME_IMAGES", "blueking")

# ------------------
# CI 相关配置
# ------------------

# 代码检查配置
CODE_CHECK_CONFIGS = settings.get("CODE_CHECK_CONFIGS", {})

# 开发者中心在蓝盾的项目 ID
BK_CI_PAAS_PROJECT_ID = settings.get("BK_CI_PAAS_PROJECT_ID", "bk_paas3")
# 云原生应用构建流水线 ID
BK_CI_BUILD_PIPELINE_ID = settings.get("BK_CI_BUILD_PIPELINE_ID", "")
# 云原生应用构建流水线调用用户（应使用虚拟账号）
BK_CI_CLIENT_USERNAME = settings.get("BK_CI_CLIENT_USERNAME", "blueking")

# ------------
# 增强服务相关
# ------------

# 各本地增强服务 vendor 基础配置
SERVICES_VENDOR_CONFIGS: Dict[str, Dict] = settings.get("SERVICES_VENDOR_CONFIGS", {})

# 后端轮询任务：刷新远程增强服务信息 - 默认轮询间隔
REMOTE_SERVICES_UPDATE_INTERVAL_MINUTES = 5

# 是否禁用定时任务调度器
DISABLE_PERIODICAL_JOBS = settings.get("DISABLE_PERIODICAL_JOBS", False)

# 默认远程服务配置
SERVICE_REMOTE_ENDPOINTS: List[Dict] = get_service_remote_endpoints(settings)

# Transform to basic data type instead of using BoxList directly to avoid not pickle-able bug
# See: paasng/paasng/dev_resources/servicehub/remote/store.py for more information
if hasattr(SERVICE_REMOTE_ENDPOINTS, "to_list"):
    SERVICE_REMOTE_ENDPOINTS = SERVICE_REMOTE_ENDPOINTS.to_list()

# 独立增强服务实例（不归属于开发者中心应用，由第三方系统直接申请）使用的远程增强服务方案，
# 按服务名配置该服务下的方案列表，未配置的服务不可申请。
# 格式：{"<service_name>": [{"name": "<方案名>", "plan_id": "<plan uuid>", "owners": ["<owner>"], "params": {...}}]}
# - owners 为可使用该方案的归属方，归属方由系统 API 调用方的角色决定
# - name 为方案名，调用方申请时必须传入；一个归属方可使用同一服务下的多个方案，但其可用方案的 name 不能重复
# - params 可选，为额外的申请参数模板，可用的变量：owner、key（申请时的幂等键）、tenant_id、operator
# - 这些方案不参与常规的方案选择，每个方案应配置独立的实例池，并放通其 owners 的访问来源 IP
# - 注意：这些方案与普通方案同属一个远程增强服务，在方案列表中会一起出现，代码不做隔离，
#   由运维保证不将其配置到应用的绑定策略中暴露给普通用户
STANDALONE_SERVICE_PLANS: Dict[str, List[Dict]] = settings.get("STANDALONE_SERVICE_PLANS", {})

# ---------------
# 应用市场相关配置
# ---------------

BK_CONSOLE_DBCONF = get_database_conf(
    settings, encrypted_url_var="PAAS_LEGACY_DATABASE_URL", env_var_prefix="BK_CONSOLE_", for_tests=RUNNING_TESTS
)

# 是否需要填写应用联系人
APP_REQUIRE_CONTACTS = settings.get("APP_REQUIRE_CONTACTS", False)

# --------------
# 平台日志相关配置
# --------------

# 是否将 PaaS API 请求日志发送给 Redis 队列
PAAS_API_LOG_REDIS_HANDLER = settings.get(
    "PAAS_API_LOG_REDIS_HANDLER",
    {
        # 开关，默认不发送
        "enabled": False,
        "url": "redis://localhost:6379/0",
        "queue_name": "paas_ng-meters",
        "tags": [],
    },
)

# --------------
# 应用日志相关配置
# --------------
# 默认的日志采集器类型, 可选值 "ELK", "BK_LOG"
# 低于 k8s 1.12 的集群不支持蓝鲸日志平台采集器, 如需要支持 k8s 1.12 版本(含) 以下集群, 默认值不能设置成 BK_LOG
LOG_COLLECTOR_TYPE = settings.get("LOG_COLLECTOR_TYPE", "ELK")
# 蓝鲸日志平台的 API 是否已经注册在 APIGW，未注册则走 ESB 调用日志平台 API
ENABLE_BK_LOG_APIGW = settings.get("ENABLE_BK_LOG_APIGW", True)
# 蓝鲸日志平台网关的环境，仅在 ENABLE_BK_LOG_APIGW=True 时生效
BK_LOG_APIGW_SERVICE_STAGE = settings.get("BK_LOG_APIGW_SERVICE_STAGE", "stag")

# 启用后, 新创建的 SaaS 默认共用一份平台级 bk-log 采集项
ENABLE_SHARED_BK_LOG_INDEX = settings.get("ENABLE_SHARED_BK_LOG_INDEX", False)
# 日志 ES 服务地址
ELASTICSEARCH_HOSTS = settings.get(
    "ELASTICSEARCH_HOSTS", [{"host": "localhost", "port": "9200", "http_auth": "admin:blueking"}]
)

# 日志 ES 搜索超时时间
DEFAULT_ES_SEARCH_TIMEOUT = 30

# 日志 Index 名称模式
ES_K8S_LOG_INDEX_PATTERNS = settings.get("ES_K8S_LOG_INDEX_PATTERNS", "app_log-*")
# 接入层日志 Index 名称模式
ES_K8S_LOG_INDEX_NGINX_PATTERNS = settings.get("ES_K8S_LOG_INDEX_NGINX_PATTERNS", "app_log-nginx-(?P<date>.+)")

# 不允许查询日志的关键词
ES_JSON_FIELD_BLACKLIST = ["json.message", "json.asctime", "json.process"]
# 日志高亮标签，用于前端高亮显示结果
BK_LOG_HIGHLIGHT_TAG = ("[bk-mark]", "[/bk-mark]")

# ---------------
# 访问控制相关配置
# ---------------

# [region-aware] 访问控制主配置
ACCESS_CONTROL_CONFIG = settings.get(
    "ACCESS_CONTROL_CONFIG",
    {
        "module": ["user_access_control"],
        "enabled_by_default": [],
        "disable_switch_off": [],
        "user_type": "qq",
        # 用户字段名称
        "user_tips": "username_field",
        "redis": {},
    },
)

# 白名单策略默认生效时长，单位为天
# NOTE: 根据业务层的反馈, 白名单申请时间过短会导致开发商需要频发申请权限. 反馈建议默认时间设置成 90d - 180d 比较合适. 因此这里取值 90d
ACCESS_CONTROL_STRATEGY_DEFAULT_EXPIRES_DAYS = 90

# ---------------
# 访问统计相关配置
# ---------------

PAAS_ANALYSIS_BASE_URL = settings.get("PAAS_ANALYSIS_BASE_URL", "http://localhost:8085")
PAAS_ANALYSIS_JWT_CONF = settings.get("PAAS_ANALYSIS_JWT_CONF", {})

# ---------------
# 搜索服务相关配置
# ---------------

# 腾讯 iwiki 服务相关配置
IWIKI_WEB_UI_BASE_URL = settings.get("IWIKI_WEB_UI_BASE_URL", "http://localhost:8080")
IWIKI_API_BASE_URL = settings.get("IWIKI_API_BASE_URL", "http://localhost:8080")
IWIKI_API_RIO_GW_TOKEN = settings.get("IWIKI_API_RIO_GW_TOKEN", "")

# 腾讯码客相关配置
MK_SEARCH_API_BASE_URL = settings.get("MK_SEARCH_API_BASE_URL", "http://localhost:8080")
MK_SEARCH_API_RIO_GW_TOKEN = settings.get("MK_SEARCH_API_RIO_GW_TOKEN", "")
MK_SEARCH_API_PRIVATE_TOKEN = settings.get("MK_SEARCH_API_PRIVATE_TOKEN", "")

# ---------------
# 应用一键迁移配置
# ---------------
# 一键迁移超时时间
LEGACY_APP_MIGRATION_PROCESS_TIMEOUT = 600

# 一键迁移部署超时时间
LEGACY_APP_MIGRATION_DEPLOY_TIMEOUT = 1200

# 迁移超期未完成提醒，天数，超过期限后每次正式部署都有弹框提醒
MIGRATION_REMIND_DAYS = 7

# 迁移时，是否 patch 用户代码
IS_PATCH_CODE_IN_MGRLEGACY = settings.get("IS_PATCH_CODE_IN_MGRLEGACY", True)

# ------------------
# 蓝鲸文档中心配置
# ------------------
# 蓝鲸PaaS3.0资料库地址
BKDOC_URL = settings.get("BKDOC_URL", "http://localhost:8080")

# 文档应用的应用ID
BK_DOC_APP_ID = settings.get("BK_DOC_APP_ID", "bk_docs_center")

BK_DOCS_URL_PREFIX = settings.get("BK_DOCS_URL_PREFIX", "https://bk.tencent.com/docs")

# PaaS 产品文档版本号，社区版年度大版本更新后需要更新对应的文档版本号
BK_PAAS_DOCS_VER = settings.get("BK_PAAS_DOCS_VER", "1.5")

# PaaS 产品文档前缀，蓝鲸文档中心最新的方案需要各个产品自己添加语言、版本号
PAAS_DOCS_URL_PREFIX = f"{BK_DOCS_URL_PREFIX}/markdown/ZH/PaaS/{BK_PAAS_DOCS_VER}"

# 平台FAQ 地址
PLATFORM_FAQ_URL = settings.get("PLATFORM_FAQ_URL", f"{PAAS_DOCS_URL_PREFIX}/BaseGuide/faq")

# 是否有人工客服
SUPPORT_LIVE_AGENT = settings.get("SUPPORT_LIVE_AGENT", False)
# 人工客服配置
LIVE_AGENT_CONFIG = settings.get("LIVE_AGENT_CONFIG", {"text": "联系客服", "link": "about:blank"})

# 是否开启终端色彩
COLORFUL_TERMINAL_OUTPUT = True


# ---------------------
# s-mart 包构建工具相关配置
# ---------------------

# 是否启用 S-Mart 包构建功能
FE_FEATURE_SETTINGS_SMART_APP_BUILDER = settings.get("FE_FEATURE_SETTINGS_SMART_APP_BUILDER", False)

# CNB 构建工具镜像名
SMART_BUILDER_SHIM_IMAGE = settings.get("SMART_BUILDER_SHIM_IMAGE", "")

# S-Mart Builder 镜像名
SMART_BUILDER_IMAGE = settings.get("SMART_BUILDER_IMAGE", "")

# S-Mart 包构建进程超时, 单位为 秒
SMART_BUILD_PROCESS_TIMEOUT = int(settings.get("SMART_BUILD_PROCESS_TIMEOUT", 60 * 15))
# S-Mart 构建锁从提交请求开始计时，默认跟随构建超时，长构建可单独配置完整流程的时长。
SMART_BUILD_LOCK_TIMEOUT = int(settings.get("SMART_BUILD_LOCK_TIMEOUT", SMART_BUILD_PROCESS_TIMEOUT))


# ------------------
# S-Mart 应用镜像化配置
# ------------------

# S-Mart 镜像仓库的 Registry 的域名
SMART_DOCKER_REGISTRY_HOST = settings.get("SMART_DOCKER_REGISTRY_ADDR", "index.docker.io")
# S-Mart 镜像仓库的命名空间, 即在 Registry 中的项目名
SMART_DOCKER_REGISTRY_NAMESPACE = settings.get("SMART_DOCKER_NAMESPACE", "bkpaas/docker")
# 用于访问 Registry 的账号
SMART_DOCKER_REGISTRY_USERNAME = settings.get("SMART_DOCKER_USERNAME", "bkpaas")
# 用于访问 Registry 的密码
SMART_DOCKER_REGISTRY_PASSWORD = settings.get("SMART_DOCKER_PASSWORD", "blueking")
# S-Mart slug-app 基础镜像信息
SMART_IMAGE_NAME = f"{SMART_DOCKER_REGISTRY_NAMESPACE}/slug-app"
SMART_IMAGE_TAG = f"{parse_image(settings.get('APP_IMAGE', '')).tag or 'latest'}"

# S-Mart CNB 镜像信息
SMART_CNB_IMAGE_CONF = settings.get("SMART_CNB_IMAGE_CONF", {})
SMART_CNB_DEFAULT_IMAGE_ID = "default"
if SMART_CNB_DEFAULT_IMAGE_ID not in SMART_CNB_IMAGE_CONF:
    SMART_CNB_IMAGE_CONF[SMART_CNB_DEFAULT_IMAGE_ID] = {
        "name": f"{SMART_DOCKER_REGISTRY_NAMESPACE}/run-heroku-bionic",
        "tag": "v1.0.4",
    }

# 确保 S-Mart CNB 镜像名称以 SMART_DOCKER_REGISTRY_NAMESPACE 开头
smart_cnb_image_name_prefix = f"{SMART_DOCKER_REGISTRY_NAMESPACE}/"
for image_conf in SMART_CNB_IMAGE_CONF.values():
    image_name = image_conf.get("name", "")
    if not image_name.startswith(smart_cnb_image_name_prefix):
        image_conf["name"] = f"{smart_cnb_image_name_prefix}{image_name}"

# slugbuilder build 的超时时间, 单位秒
BUILD_PROCESS_TIMEOUT = int(settings.get("BUILD_PROCESS_TIMEOUT", 60 * 15))

# 部署协调器锁超时时间，单位秒
DEPLOY_LOCK_TIMEOUT = int(settings.get("DEPLOY_LOCK_TIMEOUT", 60 * 15))

# 部署后进程就绪等待上限，单位秒
DEPLOYMENT_READY_TIMEOUT = int(settings.get("DEPLOYMENT_READY_TIMEOUT", 60 * 15))

# 构建 token 的签名密钥：Ed25519 私钥（PKCS#8 PEM）列表，轮换期间可同时配置多把。
# 使用 `python manage.py generate_build_token_signing_key` 生成，
# 使用 `python manage.py export_build_token_jwks` 导出公钥集合，分发给各集群的镜像代理
BUILD_TOKEN_SIGNING_KEYS = settings.get("BUILD_TOKEN_SIGNING_KEYS", [])
# 当前用于签发构建 token 的密钥 kid，仅配置一把密钥时可留空
BUILD_TOKEN_ACTIVE_KID = settings.get("BUILD_TOKEN_ACTIVE_KID", "")

# 构建调试: 构建容器在成功/失败后保留的时长, 默认 30 分钟
BUILD_DEBUG_EXIT_DELAY = settings.get("BUILD_DEBUG_EXIT_DELAY", "30m")

# ------------------
# App 应用镜像仓库配置
# ------------------
# App 镜像仓库的 Registry 的域名
APP_DOCKER_REGISTRY_HOST = settings.get("APP_DOCKER_REGISTRY_ADDR", "index.docker.io")
# 是否跳过校验 App 镜像仓库的证书
APP_DOCKER_REGISTRY_SKIP_TLS_VERIFY = settings.get("APP_DOCKER_REGISTRY_SKIP_TLS_VERIFY", False)
# App 镜像仓库的命名空间, 即在 Registry 中的项目名
APP_DOCKER_REGISTRY_NAMESPACE = settings.get("APP_DOCKER_NAMESPACE", "bkpaas/docker")
# 用于访问 Registry 的账号
APP_DOCKER_REGISTRY_USERNAME = settings.get("APP_DOCKER_USERNAME", "bkpaas")
# 用于访问 Registry 的密码
APP_DOCKER_REGISTRY_PASSWORD = settings.get("APP_DOCKER_PASSWORD", "blueking")

# ------------------
# bk-lesscode 相关配置
# ------------------
# 是否允许创建 LessCode 应用
ENABLE_BK_LESSCODE = settings.get("ENABLE_BK_LESSCODE", True)
# bk_lesscode 注册在 APIGW 上的环境
BK_LESSCODE_APIGW_STAGE = settings.get("BK_LESSCODE_APIGW_STAGE", "prod")
# bk_lesscode 平台访问地址
BK_LESSCODE_URL = settings.get("BK_LESSCODE_URL", "")
BK_LESSCODE_TIPS = settings.get("BK_LESSCODE_TIPS", "")

# -----------------
# 源码托管相关配置项
# -----------------

DOCKER_REGISTRY_CONFIG = settings.get(
    "DOCKER_REGISTRY_CONFIG", {"DEFAULT_REGISTRY": "https://hub.docker.com", "ALLOW_THIRD_PARTY_REGISTRY": False}
)

# 源码包上传接口（upload_via_url）的包地址白名单配置
#
# 仅当请求携带的源码包地址的主机地址匹配本列表中的任一主机地址时，请求才能正常进行。
# 配置项中的主机地址可带或不带端口号，不带端口时表示允许该协议的默认端口访问（80/443），仅支持 http/https 协议
#
# 举例来说，配置 ["example.com"] 后：
#   - http://example.com:80/path/to/package：通过（显式指定了默认端口）
#   - https://example.com/path/to/package：通过（端口省略）
#   - http://example.com:8080/path/to/package：不通过
#
# 默认为空列表，表示不放通任何地址
SRC_PACKAGE_UPLOAD_ALLOWED_HOSTS: list[str] = settings.get("SRC_PACKAGE_UPLOAD_ALLOWED_HOSTS", [])

# 若配置了 BK_REPO_URL，自动将其主机地址添加到 SRC_PACKAGE_UPLOAD_ALLOWED_HOSTS 中，
# 因为源码包上传场景中， bk-repo 是最常用的可靠来源地址
if _bk_repo_host := extract_host_from_url(BK_REPO_URL):  # noqa: SIM102
    if _bk_repo_host not in SRC_PACKAGE_UPLOAD_ALLOWED_HOSTS:
        SRC_PACKAGE_UPLOAD_ALLOWED_HOSTS.append(_bk_repo_host)

# 应用镜像仓库地址白名单配置。
#
# 应用模块使用镜像仓库地址时，仅允许使用主机匹配本列表任一条目的地址。
# 配置项中的主机地址可带或不带端口号；镜像仓库地址不包含协议，因此带端口时必须与白名单条目精确匹配。
# 未显式填写 registry 主机的镜像地址（如 nginx）会按 docker.io 处理；如需允许此类短镜像名，请配置 docker.io。
#
# 默认值为 None，与 SRC_PACKAGE_UPLOAD_ALLOWED_HOSTS 不同，表示不限制主机，允许用户配置任意地址。
# 配置为空列表 [] 时，表示不放通任何地址。
APP_IMAGE_REPO_URL_ALLOWED_HOSTS: list[str] | None = settings.get("APP_IMAGE_REPO_URL_ALLOWED_HOSTS", None)

# 应用普通源码仓库地址白名单配置。
#
# 应用模块使用普通源码仓库地址时，仅允许使用主机匹配本列表任一条目的地址。
# 配置项中的主机地址可带或不带端口号，不带端口时表示允许该协议的默认端口访问，
# 支持 http/https/git/svn/ssh 协议。
#
# 默认值为 None，与 SRC_PACKAGE_UPLOAD_ALLOWED_HOSTS 不同，表示不限制主机，允许用户配置任意地址。
# 配置为空列表 [] 时，表示不放通任何地址。
APP_SOURCE_REPO_URL_ALLOWED_HOSTS: list[str] | None = settings.get("APP_SOURCE_REPO_URL_ALLOWED_HOSTS", None)


# -----------------
# 插件开发中心配置项
# -----------------
# 插件中心「源码仓库」相关配置
PLUGIN_REPO_CONF = settings.get("PLUGIN_REPO_CONF")

# 插件开发中心在权限中心注册的系统 ID
IAM_PLUGINS_CENTER_SYSTEM_ID = settings.get("IAM_PLUGINS_CENTER_SYSTEM_ID", default="bk_plugins")

# 是否跳过插件开发中心的权限模型注册（执行 migrate 时推送到权限中心 V3）。
# 与 BK_IAM_SKIP 不同，只影响插件开发中心，不影响开发者中心自身的权限模型注册
BK_PLUGINS_IAM_SKIP = settings.get("BK_PLUGINS_IAM_SKIP", False)

# 是否在开发者中心应用列表中展示插件应用
DISPLAY_BK_PLUGIN_APPS = settings.get("DISPLAY_BK_PLUGIN_APPS", True)

# 插件开发中心在蓝盾的项目 ID
PLUGIN_CENTER_PROJECT_ID = settings.get("PLUGIN_CENTER_PROJECT_ID", default="bkplugins")

# 插件开发者中心访问地址
PLUGIN_CENTER_URL = settings.get("PLUGIN_CENTER_URL", default=f"{BKPAAS_URL}/plugin-center")

# 插件应用的默认 LOGO
PLUGIN_APP_DEFAULT_LOGO = settings.get(
    "PLUGIN_APP_DEFAULT_LOGO", default=f"{BKPAAS_URL}/static/images/plugin-default.svg"
)

# -----------------
# 蓝鲸监控配置项
# -----------------
# 是否支持使用蓝鲸监控，影响：资源使用量、应用 metric 采集、告警策略下发、告警记录查询等功能
ENABLE_BK_MONITOR = settings.get("ENABLE_BK_MONITOR", False)
# 蓝鲸监控运维相关的额外配置
BKMONITOR_METRIC_RELABELINGS = settings.get("BKMONITOR_METRIC_RELABELINGS", [])
# 蓝鲸监控的API是否已经注册在 APIGW
ENABLE_BK_MONITOR_APIGW = settings.get("ENABLE_BK_MONITOR_APIGW", True)
# Rabbitmq 监控配置项, 格式如 {'enabled': True, 'metric_name_prefix': '', 'service_name': 'rabbitmq'}
RABBITMQ_MONITOR_CONF = settings.get("RABBITMQ_MONITOR_CONF", {})
# Bkrepo 监控配置项, 格式如 {'enabled': True, 'metric_name_prefix': '', 'service_name': 'bkrepo'}
BKREPO_MONITOR_CONF = settings.get("BKREPO_MONITOR_CONF", {})
# Gcs_mysql 监控配置项, 格式如 {'enabled': True, 'metric_name_prefix': '', 'service_name': 'gcs_mysql'}
GCS_MYSQL_MONITOR_CONF = settings.get("GCS_MYSQL_MONITOR_CONF", {})
# Redis 监控配置项, 格式如 {'enabled': True, 'metric_name_prefix': '', 'service_name': 'bk_paas_redis'}
# service_name 为 svc-redis 注册的服务名, 不能填平台自带的旧版本地 Redis 服务 'redis'
REDIS_MONITOR_CONF = settings.get("REDIS_MONITOR_CONF", {})
# 蓝鲸监控网关的环境
BK_MONITOR_APIGW_SERVICE_STAGE = settings.get("BK_MONITOR_APIGW_SERVICE_STAGE", "stage")

# ---------------------------------------------
# 蓝鲸通知中心配置
# ---------------------------------------------
# 通知中心的功能可通过配置开启
ENABLE_BK_NOTICE = settings.get("ENABLE_BK_NOTICE", False)
# 对接通知中心的环境，默认为生产环境
BK_NOTICE_ENV = settings.get("BK_NOTICE_ENV", "prod")
BK_NOTICE = {
    "STAGE": BK_NOTICE_ENV,
    "LANGUAGE_COOKIE_NAME": LANGUAGE_COOKIE_NAME,
    "DEFAULT_LANGUAGE": "en",
    "PLATFORM": BK_APP_CODE,  # 平台注册的 code，用于获取系统通知消息时进行过滤
    "BK_API_URL_TMPL": BK_API_URL_TMPL,
    "BK_API_APP_CODE": BK_APP_CODE,  # 用于调用 apigw 认证
    "BK_API_SECRET_KEY": BK_APP_SECRET,  # 用于调用 apigw 认证
}
# bk-notice-sdk 支持多租户需要显式配置 BK_APP_TENANT_ID=system
BK_APP_TENANT_ID = "system"

# ---------------------------------------------
# 蓝鲸审计中心配置
# ---------------------------------------------
# 审计中心-审计配置-接入-数据上报中获取这两项配置信息的值
BK_AUDIT_DATA_TOKEN = settings.get("BK_AUDIT_DATA_TOKEN", "")
BK_AUDIT_ENDPOINT = settings.get("BK_AUDIT_ENDPOINT", "")

ENABLE_BK_AUDIT = bool(BK_AUDIT_DATA_TOKEN)
BK_AUDIT_SETTINGS = {
    "log_queue_limit": 50000,
    "exporters": ["bk_audit.contrib.opentelemetry.exporters.OTLogExporter"],
    "service_name_handler": "bk_audit.contrib.opentelemetry.utils.ServiceNameHandler",
    "ot_endpoint": BK_AUDIT_ENDPOINT,
    "bk_data_token": BK_AUDIT_DATA_TOKEN,
}

# ---------------------------------------------
# 蓝鲸容器服务配置
# ---------------------------------------------
# 是否部署了 BCS，影响访问控制台等功能
ENABLE_BCS = settings.get("ENABLE_BCS", True)

# BCS 集群 Server URL 模板（用于 API 访问/ kubectl 配置）
BCS_CLUSTER_SERVER_URL_TMPL = settings.get(
    "BCS_CLUSTER_SERVER_URL_TMPL", f"http://bcs-api.{BK_DOMAIN}/clusters/{{cluster_id}}/"
)

# ---------------------------------------------
# KMS 凭证托管（SaaS 运行环境敏感变量）
# ---------------------------------------------
# 是否为 SaaS 敏感环境变量启用 KMS 托管（环境变量 PAAS_SAAS_KMS_ENABLED），与平台自身凭证开关独立
SAAS_KMS_ENABLED = settings.get("SAAS_KMS_ENABLED", False)
# KMS 管理接口的直连地址（不经过 API 网关）
KMS_API_BASE_URL = settings.get("KMS_API_BASE_URL", "")
# 调用 KMS 管理接口时携带的 X-Bk-Username
KMS_API_USERNAME = settings.get("KMS_API_USERNAME", "admin")
KMS_API_TIMEOUT_SECONDS = settings.get("KMS_API_TIMEOUT_SECONDS", default=10, cast="@float")
# 访问 KMS 管理接口的 TLS 文件路径（PEM），任一项非空即启用，此时 KMS_API_BASE_URL 须为 https。
# CA 为空时使用 requests 默认的 CA 集合；同时配置客户端证书与私钥则启用双向认证，私钥不能加密
KMS_API_TLS_CA_FILE = settings.get("KMS_API_TLS_CA_FILE", "")
KMS_API_TLS_CERT_FILE = settings.get("KMS_API_TLS_CERT_FILE", "")
KMS_API_TLS_KEY_FILE = settings.get("KMS_API_TLS_KEY_FILE", "")
# 是否校验 KMS 服务端证书中的域名，仅在启用 TLS 时生效。关闭后同一 CA 签发的任意证书都能冒充 KMS。
# 现有 KMS 服务端证书没有有效 SAN，因此默认关闭
KMS_API_TLS_CHECK_HOSTNAME = settings.get("KMS_API_TLS_CHECK_HOSTNAME", False)

# 预建的 KMS scope：数字 ID 用于 KMS 请求，名称用于 OpenBao 路径与 role
KMS_SAAS_SCOPE_ID = settings.get("KMS_SAAS_SCOPE_ID", default=0, cast="@int")
KMS_SAAS_SCOPE_NAME = settings.get("KMS_SAAS_SCOPE_NAME", "")
# OpenBao 地址、KV v2 挂载路径与 Kubernetes 认证挂载点
KMS_OPENBAO_SERVER = settings.get("KMS_OPENBAO_SERVER", "")
KMS_OPENBAO_KV_PATH = settings.get("KMS_OPENBAO_KV_PATH", "secret")
KMS_OPENBAO_K8S_AUTH_MOUNT = settings.get("KMS_OPENBAO_K8S_AUTH_MOUNT", "kubernetes")
# 集群中唯一一份 mTLS 客户端证书 Secret（含 ca.crt、tls.crt、tls.key），由 ClusterSecretStore 跨 namespace 引用
KMS_OPENBAO_MTLS_SECRET_NAMESPACE = settings.get("KMS_OPENBAO_MTLS_SECRET_NAMESPACE", "")
KMS_OPENBAO_MTLS_SECRET_NAME = settings.get("KMS_OPENBAO_MTLS_SECRET_NAME", "openbao-mtls-client")
# ESO 刷新周期；就绪等待的轮询间隔与超时（秒）
KMS_SECRET_REFRESH_INTERVAL = settings.get("KMS_SECRET_REFRESH_INTERVAL", "1h")
KMS_SECRET_READY_POLL_INTERVAL_SECONDS = settings.get("KMS_SECRET_READY_POLL_INTERVAL_SECONDS", default=5, cast="@int")
KMS_SECRET_READY_TIMEOUT_SECONDS = settings.get("KMS_SECRET_READY_TIMEOUT_SECONDS", default=300, cast="@int")

# ---------------------------------------------
# （internal）内部配置，仅开发项目与特殊环境下使用
# ---------------------------------------------

FOR_TESTS_LEGACY_APP_CODE = settings.get("FOR_TESTS_LEGACY_APP_CODE", "test-app")
# 用于测试的真实可连接的 svn 服务器地址，如提供，将会在单元测试执行真实的 export 等操作
FOR_TESTS_SVN_SERVER_CONF = settings.get("FOR_TESTS_SVN_SERVER_CONF")
FOR_TESTS_APP_SVN_INFO = settings.get("FOR_TESTS_APP_SVN_INFO")

PAAS_X_BK_DATA_DB_CONF = settings.get("PAAS_X_BK_DATA_DB_CONF", {})
DEBUG_FORCE_DISABLE_CSRF = settings.get("DEBUG_FORCE_DISABLE_CSRF", False)

# Sentry 错误收集服务配置
SENTRY_CONFIG = settings.get("SENTRY_CONFIG", {})

# openTelemetry trace 配置，默认不启用
ENABLE_OTEL_TRACE = settings.get("ENABLE_OTEL_TRACE", False)
OTEL_INSTRUMENT_DB_API = settings.get("OTEL_INSTRUMENT_DB_API", True)
# 上报数据服务名称
OTEL_SERVICE_NAME = settings.get("OTEL_SERVICE_NAME", "bkpaas3-apiserver")
# sdk 采样规则（always_on / always_off / parentbased_always_on...）
OTEL_SAMPLER = settings.get("OTEL_SAMPLER", "always_on")
OTEL_BK_DATA_TOKEN = settings.get("OTEL_BK_DATA_TOKEN", "")
OTEL_GRPC_URL = settings.get("OTEL_GRPC_URL", "")

if ENABLE_OTEL_TRACE:
    INSTALLED_APPS += ("paasng.misc.tracing",)

# 本选项默认关闭。表示注入到应用运行环境中的 {prefix}_SUB_PATH 环境变量总是使用真实值（基于算法的最短子路径）。
# 开启后将总是使用静态值：{region}-{engine-app-name} ，仅限特殊路由规则的部署环境启用。
FORCE_USING_LEGACY_SUB_PATH_VAR_VALUE = settings.get("FORCE_USING_LEGACY_SUB_PATH_VAR_VALUE", False)

# 是否启用格式为 `/{region}-{engine_app_name}/` 的子路径，仅供某些需向前兼容的特殊
# 环境下使用，默认关闭。
USE_LEGACY_SUB_PATH_PATTERN = settings.get("USE_LEGACY_SUB_PATH_PATTERN", False)

# 初始化的第三方应用(外链应用)的 code,多个以英文逗号分割
THIRD_APP_INIT_CODES = settings.get("THIRD_APP_INIT_CODES", "")

# 允许通过 API 创建第三方应用(外链应用)的系统ID,多个以英文逗号分割
ALLOW_THIRD_APP_SYS_IDS = settings.get("ALLOW_THIRD_APP_SYS_IDS", "")
ALLOW_THIRD_APP_SYS_ID_LIST = ALLOW_THIRD_APP_SYS_IDS.split(",") if ALLOW_THIRD_APP_SYS_IDS else []

# ---------------------------------------------
# 平台通知配置相关
# ---------------------------------------------

# 开发者中心管理员，主要用于应用运营报告通知
BKPAAS_PLATFORM_MANAGERS = settings.get("BKPAAS_PLATFORM_MANAGERS", [])
# 是否向平台管理员发送应用运营报告邮件
ENABLE_SEND_OPERATION_REPORT_EMAIL_TO_PLAT_MANAGE = settings.get(
    "ENABLE_SEND_OPERATION_REPORT_EMAIL_TO_PLAT_MANAGE", False
)

# 发送验证码，没有配置通知渠道的版本可以关闭该功能
ENABLE_VERIFICATION_CODE = settings.get("ENABLE_VERIFICATION_CODE", False)

# 引入 workloads 相关配置
# fmt: off
from . import workloads as workloads_settings

for key in dir(workloads_settings):
    if key in ["BASE_DIR", "SETTINGS_FILES_GLOB", "LOCAL_SETTINGS"] or not key.isupper():
        continue
    if key in locals() and getattr(workloads_settings, key) != locals()[key]:
        raise KeyError("Can't override apiserver settings, duplicated key: {}".format(key))
    locals()[key] = getattr(workloads_settings, key)
# fmt: on


# ---------------------------------------------
#  挂载卷相关配置
# ---------------------------------------------

# 持久存储默认存储类型
DEFAULT_PERSISTENT_STORAGE_CLASS_NAME = settings.get("DEFAULT_PERSISTENT_STORAGE_CLASS_NAME", "cfs")

# 持久存储默认存储大小
DEFAULT_PERSISTENT_STORAGE_SIZE = settings.get("DEFAULT_PERSISTENT_STORAGE_SIZE", "1Gi")

# 是否允许用户自定义持久存储大小 (默认不允许, 可通过 helm values 配置开启)
PERSISTENT_STORAGE_SIZE_ALLOW_CUSTOM: bool = settings.get("PERSISTENT_STORAGE_SIZE_ALLOW_CUSTOM", False)

# 自定义容量的最大值 (单位: Gi)
PERSISTENT_STORAGE_SIZE_MAX: int = settings.get("PERSISTENT_STORAGE_SIZE_MAX", 100)

# ---------------------------------------------
#  前端特性配置
# ---------------------------------------------
# 应用市场可见范围
FE_FEATURE_SETTINGS_MARKET_VISIBILITY = settings.get("FE_FEATURE_SETTINGS_MARKET_VISIBILITY", True)
# 聚合搜索
FE_FEATURE_SETTINGS_AGGREGATE_SEARCH = settings.get("FE_FEATURE_SETTINGS_AGGREGATE_SEARCH", False)
# 文档管理功能
FE_FEATURE_SETTINGS_DOCUMENT_MANAGEMENT = settings.get("FE_FEATURE_SETTINGS_DOCUMENT_MANAGEMENT", False)
# 记录本地开发时长，部分版本的普通应用还有该功能
FE_FEATURE_SETTINGS_DEVELOPMENT_TIME_RECORD = settings.get("FE_FEATURE_SETTINGS_DEVELOPMENT_TIME_RECORD", False)
# 显示应用版本
FE_FEATURE_SETTINGS_REGION_DISPLAY = settings.get("FE_FEATURE_SETTINGS_REGION_DISPLAY", False)
# 用于控制前端页面是否展示访问统计功能
FE_FEATURE_SETTINGS_ANALYTICS = settings.get("FE_FEATURE_SETTINGS_ANALYTICS", False)
# 镜像应用绑定源码仓库，仅用于代码检查
FE_FEATURE_SETTINGS_IMAGE_APP_BIND_REPO = settings.get("FE_FEATURE_SETTINGS_IMAGE_APP_BIND_REPO", False)
# 是否开启应用迁移相关功能
FE_FEATURE_SETTINGS_MGRLEGACY = settings.get("FE_FEATURE_SETTINGS_MGRLEGACY", False)
# 是否开启迁移至云原生应用的相关功能（注：启用该特性需要配置 MGRLEGACY_CLOUD_NATIVE_TARGET_CLUSTER）
FE_FEATURE_SETTINGS_CNATIVE_MGRLEGACY = settings.get("FE_FEATURE_SETTINGS_CNATIVE_MGRLEGACY", False)
# 应用令牌，用于 APP 调用用户态的云 API
FE_FEATURE_SETTINGS_APP_ACCESS_TOKEN = settings.get("FE_FEATURE_SETTINGS_APP_ACCESS_TOKEN", False)
# 是否显示沙箱
FE_FEATURE_SETTINGS_DEV_SANDBOX = settings.get("FE_FEATURE_SETTINGS_DEV_SANDBOX", False)
# 是否在应用左侧导航展示 Agent 沙箱。feature flag 未启用时不展示。
# 与上面的 DEV_SANDBOX（沙箱开发）不是同一个开关。
FE_FEATURE_SETTINGS_AGENT_SANDBOX = settings.get("FE_FEATURE_SETTINGS_AGENT_SANDBOX", False)

# ---------------------------------------------
# Agent Sandbox 网关权限授权配置
# ---------------------------------------------
# 开发者中心网关名称
APIGW_GRANT_GATEWAY_NAME: str = settings.get("APIGW_GRANT_GATEWAY_NAME", "paasv3")
# Agent Sandbox 相关的可授权 API 列表。如果有新增接口需要开放, 需要同步更新该配置项
APIGW_GRANT_AGENT_SANDBOX_APIS: list[str] = settings.get(
    "APIGW_GRANT_AGENT_SANDBOX_APIS",
    [
        "create_agent_sandbox",
        "list_agent_sandboxes",
        "destroy_agent_sandbox",
        "exec_in_agent_sandbox",
        "upload_to_agent_sandbox",
        "download_from_agent_sandbox",
        "create_agent_sandbox_volume",
        "delete_agent_sandbox_volume",
        "list_agent_sandbox_volumes",
        "list_agent_sandbox_volume_files",
        "stat_agent_sandbox_volume_file",
        "preview_agent_sandbox_volume_file",
        "get_agent_sandbox_volume_file_download_url",
        "delete_agent_sandbox_volume_file",
    ],
)

# ---------------------------------------------
# Agent Sandbox 镜像仓库配置，业务镜像构建完成后推送到该仓库，例如 skill 镜像等
# ---------------------------------------------
# 镜像仓库的域名
AGENT_SANDBOX_DOCKER_REGISTRY_HOST = settings.get("AGENT_SANDBOX_DOCKER_REGISTRY_HOST", APP_DOCKER_REGISTRY_HOST)
# 镜像仓库的命名空间
AGENT_SANDBOX_DOCKER_REGISTRY_NAMESPACE = settings.get("AGENT_SANDBOX_DOCKER_REGISTRY_NAMESPACE", "bkpaas-sandbox")
# 是否跳过校验镜像仓库的证书
AGENT_SANDBOX_DOCKER_REGISTRY_SKIP_TLS_VERIFY = settings.get(
    "AGENT_SANDBOX_DOCKER_REGISTRY_SKIP_TLS_VERIFY", APP_DOCKER_REGISTRY_SKIP_TLS_VERIFY
)
# 镜像仓库账号
AGENT_SANDBOX_DOCKER_REGISTRY_USERNAME = settings.get(
    "AGENT_SANDBOX_DOCKER_REGISTRY_USERNAME", APP_DOCKER_REGISTRY_USERNAME
)
# 镜像仓库密码
AGENT_SANDBOX_DOCKER_REGISTRY_PASSWORD = settings.get(
    "AGENT_SANDBOX_DOCKER_REGISTRY_PASSWORD", APP_DOCKER_REGISTRY_PASSWORD
)

# ---------------------------------------------
# Agent Sandbox 制品存储配置，用于存储构建过程中的中间制品和 daemon 二进制
# ---------------------------------------------
# 用于存储 Agent Sandbox 相关中间制品的 bucket
AGENT_SANDBOX_PACKAGE_BUCKET = settings.get("AGENT_SANDBOX_PACKAGE_BUCKET", "bkpaas3-sandbox-packages")
# 存放 sandbox daemon 二进制的 bucket 和 key
AGENT_SANDBOX_DAEMON_BUCKET = settings.get("AGENT_SANDBOX_DAEMON_BUCKET", SERVICE_LOGO_BUCKET)
AGENT_SANDBOX_DAEMON_KEY = settings.get("AGENT_SANDBOX_DAEMON_KEY", "sandbox/daemon")

# ---------------------------------------------
# Agent Sandbox 文件持久化配置(沙箱销毁后仍能访问其会话级 PV 中的产物文件)
# ---------------------------------------------
# 常驻 daemon 的固定访问地址(集群内 DNS)，挂 CFS 根目录、对外提供 jail 化的文件操作接口
AGENT_SANDBOX_RESIDENT_DAEMON_URL = settings.get("AGENT_SANDBOX_RESIDENT_DAEMON_URL", "")
# 与常驻 daemon 共享的静态 token(对应 daemon 侧的 TOKEN 环境变量)
AGENT_SANDBOX_RESIDENT_DAEMON_TOKEN = settings.get("AGENT_SANDBOX_RESIDENT_DAEMON_TOKEN", "")
# 存放沙箱 PV 产物归档的 bkrepo bucket
AGENT_SANDBOX_ARTIFACT_BUCKET = settings.get("AGENT_SANDBOX_ARTIFACT_BUCKET", "bkpaas3-sandbox-artifacts")

# mount_path 黑名单：沙箱容器内不允许用户挂载共享卷的路径前缀列表
# 参考 Daytona "不可挂 /proc /sys /etc" 的约束并进一步收紧。
# 沙箱镜像由平台管控，挂载到这些目录可能覆盖 daemon 或基础工具链。
AGENT_SANDBOX_MOUNT_PATH_DENY_PREFIXES = settings.get(
    "AGENT_SANDBOX_MOUNT_PATH_DENY_PREFIXES",
    ["/proc", "/sys", "/dev", "/boot", "/etc", "/var", "/usr", "/lib", "/lib64", "/bin", "/sbin", "/root", "/tmp"],
)

# ---------------------------------------------
# e2b 沙箱状态对账
# ---------------------------------------------
# 对账周期。沙箱由网关按空闲超时自行回收，本地记录靠这个任务收敛，
# 周期即用户看到的状态最大滞后时间
AGENT_SANDBOX_E2B_RECONCILE_INTERVAL_MINUTES = settings.get("AGENT_SANDBOX_E2B_RECONCILE_INTERVAL_MINUTES", 5)
# 单轮对账的执行上限。超时即中断本轮，下一轮从头再来（对账是幂等的）。
# 与调度周期分开配置：周期决定状态滞后多久，这个决定单轮最多跑多久。
# 互斥锁的存活时间由它推导，因此调大它就等于放宽锁的兜底时间
AGENT_SANDBOX_E2B_RECONCILE_TIME_LIMIT_SECONDS = settings.get("AGENT_SANDBOX_E2B_RECONCILE_TIME_LIMIT_SECONDS", 600)
# 是否清理网关侧无人认领的孤儿实例。
AGENT_SANDBOX_E2B_ORPHAN_CLEANUP_ENABLED = settings.get("AGENT_SANDBOX_E2B_ORPHAN_CLEANUP_ENABLED", True)
# 孤儿实例的安全窗口。从对账任务首次观察到该实例起算，用于避开
# 「网关已创建、本地尚未落库」的时间差，防止误删正在创建的沙箱
AGENT_SANDBOX_E2B_ORPHAN_SAFETY_WINDOW_MINUTES = settings.get("AGENT_SANDBOX_E2B_ORPHAN_SAFETY_WINDOW_MINUTES", 10)
# 已终止记录的保留天数，超过则从主表删除
AGENT_SANDBOX_E2B_TERMINATED_RETENTION_DAYS = settings.get("AGENT_SANDBOX_E2B_TERMINATED_RETENTION_DAYS", 30)

# ---------------------------------------------
# e2b 沙箱模板
# ---------------------------------------------
# 单个应用可创建的自定义模板数量上限
AGENT_SANDBOX_E2B_MAX_CUSTOM_TEMPLATES_PER_APP = settings.get("AGENT_SANDBOX_E2B_MAX_CUSTOM_TEMPLATES_PER_APP", 30)
# 模板系统盘所在 PVC 的存储类，须在所有启用 e2b 的集群中存在
AGENT_SANDBOX_E2B_TEMPLATE_STORAGE_CLASS = settings.get("AGENT_SANDBOX_E2B_TEMPLATE_STORAGE_CLASS", "cbs")

# 是否展示应用可用性保障
FE_FEATURE_SETTINGS_APP_AVAILABILITY_LEVEL = settings.get("FE_FEATURE_SETTINGS_APP_AVAILABILITY_LEVEL", False)
# 是否展示 MCP Server 云 API 权限
FE_FEATURE_SETTINGS_MCP_SERVER_API = settings.get("FE_FEATURE_SETTINGS_MCP_SERVER_API", True)
# 是否开启域名 txt 校验文件（通过 ingress-nginx configuration-snippet 返回内容，需集群开启 allow-snippet-annotations）
ENABLE_DOMAIN_TXT_VERIFICATION = settings.get("ENABLE_DOMAIN_TXT_VERIFICATION", False)

# 部署应用时, 是否检查 apiserver 与 operator 的版本一致性
APISERVER_OPERATOR_VERSION_CHECK = settings.get("APISERVER_OPERATOR_VERSION_CHECK", True)
# apiserver 的版本号
APISERVER_VERSION = settings.get("APISERVER_VERSION")

# ---------------------------------------------
#  前端加密配置项
# ---------------------------------------------

# ENABLE_FRONTEND_ENCRYPT: 是否启用前端加密
ENABLE_FRONTEND_ENCRYPT = settings.get("ENABLE_FRONTEND_ENCRYPT", False)
# 具体加密使用的算法
FRONTEND_ENCRYPT_CIPHER_TYPE = "SM2"

# SM2 密钥生成方式请参考 apiserver/README.md 中的「前端加密配置」章节
# SM2 公钥, PEM 格式, Base64 编码，加载时解码
_FRONTEND_ENCRYPT_PUBLIC_KEY_BASE64 = settings.get("FRONTEND_ENCRYPT_PUBLIC_KEY_BASE64")
FRONTEND_ENCRYPT_PUBLIC_KEY = (
    base64.b64decode(_FRONTEND_ENCRYPT_PUBLIC_KEY_BASE64).decode() if _FRONTEND_ENCRYPT_PUBLIC_KEY_BASE64 else None
)
# SM2 私钥, PEM 格式, Base64 编码，加载时解码
_FRONTEND_ENCRYPT_PRIVATE_KEY_BASE64 = settings.get("FRONTEND_ENCRYPT_PRIVATE_KEY_BASE64")
FRONTEND_ENCRYPT_PRIVATE_KEY = (
    base64.b64decode(_FRONTEND_ENCRYPT_PRIVATE_KEY_BASE64).decode() if _FRONTEND_ENCRYPT_PRIVATE_KEY_BASE64 else None
)
