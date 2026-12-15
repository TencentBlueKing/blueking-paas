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

"""app-spark-api settings.

默认情况下，本项目会读取根目录（manage.py 所在目录）下的 `settings_files` 子目录内的所有
YAML 文件和 `settings_local.yaml` 的内容，将其作为配置项使用。你也可以用
`APP_SPARK_API_SETTINGS` 环境变量指定其他配置文件，比如：

    # 多个配置文件使用 ; 分割
    export APP_SPARK_API_SETTINGS='common.yaml;dev.yaml'

指定其他文件后，`settings_files/*.yaml` 与 `settings_local.yaml` 仍然会生效，最终
配置会是所有内容合并后的结果。

每个配置项的说明、默认值和是否必填以 `conf.yaml.tpl` 为准。在这里增删改配置项时，同步更新它。

除了 YAML 外，每个配置项也可通过环境变量设置。比如，在 YAML 文件里的配置项 `SECRET_KEY: foo`，
也可使用以下环境变量修改：

    export APP_SPARK_API_SECRET_KEY='foo'

注意事项：

- 必须添加 `APP_SPARK_API_` 前缀
- 环境变量比 YAML 配置的优先级更高
- 环境变量可修改字典内的嵌套值，参考文档：https://www.dynaconf.com/envvars/
"""

from pathlib import Path
from typing import Any

import pymysql
from dynaconf import LazySettings, Validator

from .utils import build_rabbitmq_broker_url, get_database_conf

pymysql.install_as_MySQLdb()


BASE_DIR = Path(__file__).resolve().parents[2]


def build_logging_config(log_level: str, file_directory: str | None, always_console: bool) -> dict[str, Any]:
    """Build Django's logging configuration from this service's output settings.

    :param log_level: Minimum level for application logs.
    :param file_directory: Optional directory for a rotating text log.
    :param always_console: Also write to stdout when a log directory is configured.
    :return: Configuration accepted by Django's logging setup.
    """
    handlers: dict[str, Any] = {
        "console": {"class": "logging.StreamHandler", "stream": "ext://sys.stdout", "formatter": "standard"}
    }
    root_handlers = ["console"] if file_directory is None or always_console else []
    if file_directory is not None:
        log_directory = BASE_DIR / file_directory
        log_directory.mkdir(parents=True, exist_ok=True)
        handlers["file"] = {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": str(log_directory / "app-spark-api.log"),
            "maxBytes": 10 * 1024 * 1024,
            "backupCount": 5,
            "encoding": "utf-8",
            "formatter": "standard",
        }
        root_handlers.append("file")
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"standard": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
        "handlers": handlers,
        "root": {"handlers": root_handlers, "level": log_level},
        # Django installs its own handlers before applying LOGGING. Route its messages through
        # the selected outputs once, so warnings do not appear twice on the console.
        "loggers": {
            "django": {"handlers": root_handlers, "level": "WARNING", "propagate": False},
            "django.server": {"handlers": root_handlers, "level": log_level, "propagate": False},
        },
    }


# 默认加载的额外配置文件，主要用于本地开发
SETTINGS_FILES_GLOB = str(BASE_DIR / "settings_files/*.yaml")
LOCAL_SETTINGS = str(BASE_DIR / "settings_local.yaml")

settings = LazySettings(
    environments=False,
    load_dotenv=True,
    includes=[SETTINGS_FILES_GLOB, LOCAL_SETTINGS],
    validators=[
        Validator("BKKRILL_ENCRYPT_SECRET_KEY", must_exist=True),
    ],
    ENVVAR_PREFIX_FOR_DYNACONF="APP_SPARK_API",
    ENVVAR_FOR_DYNACONF="APP_SPARK_API_SETTINGS",
)

# Log to the console by default; a configured directory switches the default to a rotating file.
LOG_LEVEL = settings.get("LOG_LEVEL", "INFO")
LOGGING_DIRECTORY = settings.get("LOGGING_DIRECTORY", None)
LOGGING_ALWAYS_CONSOLE = settings.get("LOGGING_ALWAYS_CONSOLE", False)
LOGGING = build_logging_config(LOG_LEVEL, LOGGING_DIRECTORY, LOGGING_ALWAYS_CONSOLE)

# Django 项目使用的 SECRET_KEY，默认值不安全，建议使用真实生成的随机 secret 重载
# 示例命令： python -c "import secrets; print(secrets.token_urlsafe(50))"
SECRET_KEY = settings.get(
    "SECRET_KEY",
    "django-insecure-^_*&rfc*!0j9hbv72brmurr@8t^gd)$zq@19jb0xze-)7g^!0i",
)
DEBUG = settings.get("DEBUG", False)

# 允许通过什么域名访问服务，详见：https://docs.djangoproject.com/zh-hans/6.1/ref/settings/#allowed-hosts
ALLOWED_HOSTS = settings.get("ALLOWED_HOSTS", ["*"])

# 本服务在蓝鲸的应用身份，调用蓝鲸各服务（登录验票、开发者中心等）都用这一对。
# APP_SECRET 只留在本服务里，不会交给 Agent Runtime。
# 开发者中心网关按 bk-app-spark 预授权了发布要用的资源，换成别的 app_code 要自己去网关申请。
APP_CODE = settings.get("APP_CODE", "bk-app-spark")
APP_SECRET = settings.get("APP_SECRET", "")

# 用于签发用户态 AccessToken。注意 AccessToken 会进入用户沙箱，因此需要确保该应用权限可控。
# 目前该应用只应包含 AIDEV 相关的大模型调用权限，AGENT_MODEL_SOURCE 为 bkaidev 时必填。
USER_ACCESS_TOKEN_APP_CODE = settings.get("USER_ACCESS_TOKEN_APP_CODE", "")
USER_ACCESS_TOKEN_APP_SECRET = settings.get("USER_ACCESS_TOKEN_APP_SECRET", "")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # bkpaas_auth is used as the authentication lib for the project, based on contrib.auth but
    # with not real database users.
    "bkpaas_auth",
    "app_spark_api.infras.accounts.apps.AccountsConfig",
    "app_spark_api.core.projects.apps.ProjectsConfig",
    "app_spark_api.agent.conversations.apps.ConversationsConfig",
    "app_spark_api.agent.runtime.apps.RuntimeConfig",
    "app_spark_api.repository.storage.apps.StorageConfig",
    "app_spark_api.repository.git.apps.GitConfig",
    "app_spark_api.publication.apps.PublicationConfig",
    "app_spark_api.addons.apps.AddonsConfig",
]


# Required config for using `bkpaas-auth` lib
AUTH_USER_MODEL = "bkpaas_auth.User"
AUTHENTICATION_BACKENDS = [
    "bkpaas_auth.backends.UniversalAuthBackend",
    "bkpaas_auth.backends.APIGatewayAuthBackend",
]


MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "bkpaas_auth.middlewares.CookieLoginMiddleware",
    "bkpaas_auth.middlewares.UserTimezoneMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "app_spark_api.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [Path(__file__).resolve().parent.parent / "templates"],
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

WSGI_APPLICATION = "app_spark_api.wsgi.application"
ASGI_APPLICATION = "app_spark_api.asgi.application"

# --------
# django-ninja 相关配置
# --------

# 列表接口统一用「页码 + 每页条数」翻页，而不是 django-ninja 默认的 limit/offset：翻页参数
# 是所有列表接口的公共契约，定在这里而不是让每个 `@paginate` 各自传一遍，新接口默认就是对的。
NINJA_PAGINATION_CLASS = "ninja.pagination.PageNumberPagination"
# 默认每页条数（客户端可用 page_size 覆盖），上限见 NINJA_MAX_PER_PAGE_SIZE。
NINJA_PAGINATION_PER_PAGE = settings.get("NINJA_PAGINATION_PER_PAGE", 20)
NINJA_MAX_PER_PAGE_SIZE = settings.get("NINJA_MAX_PER_PAGE_SIZE", 100)

# ------------------------
# Django 基础配置（自定义）
# ------------------------

DATABASES = {}

# 当未配置 default 数据库时不再强制报错，以允许 `manage.py --help`、`django-admin check`
# 等不需要数据库的运维命令正常执行。数据库仍是正式运行时的必选项。
if default_db_conf := get_database_conf(settings):
    DATABASES["default"] = default_db_conf

# 五项没写时用占位拼 URL，不连接 RabbitMQ。
CELERY_BROKER_URL = build_rabbitmq_broker_url(settings)
# 不查询任务结果，也不部署 result backend。
CELERY_TASK_IGNORE_RESULT = True

# == 缓存相关配置项
# 配置了 DEFAULT_CACHE_CONFIG 就用它，否则使用临时文件作为缓存(仅适用于本地开发)
# WARNING: 生产环境请配置远程服务缓存, 如 RedisCache, DatabaseCache 等, 以保证多副本多 worker 时, 缓存数据一致, 否则可能无法正常工作
DEFAULT_CACHE_CONFIG = settings.get("DEFAULT_CACHE_CONFIG")
if DEFAULT_CACHE_CONFIG:
    CACHES = {"default": DEFAULT_CACHE_CONFIG}
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
            "LOCATION": "/tmp/django_cache",
        }
    }


# Password validation
# https://docs.djangoproject.com/en/6.1/ref/settings/#auth-password-validators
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

# 自动为当前访问用户创建用户 profile，表示对全员默认开放。关闭后，用户必须被手动添加到
# UserProfile 表中才能访问站点
AUTO_CREATE_REGULAR_USER = settings.get("AUTO_CREATE_REGULAR_USER", True)

# Internationalization
# https://docs.djangoproject.com/en/6.1/topics/i18n/

LANGUAGE_CODE = settings.get("LANGUAGE_CODE", "zh-hans")
LANGUAGES = tuple(
    settings.get(
        "LANGUAGES",
        (
            ("zh-hans", "简体中文"),
            ("en", "English"),
        ),
    )
)
TIME_ZONE = settings.get("TIME_ZONE", "Asia/Shanghai")
USE_I18N = True
USE_TZ = True

LOCALE_PATHS = (str(BASE_DIR / "locale"),)

# 国际化 cookie 信息必须跟整个蓝鲸体系保存一致
LANGUAGE_COOKIE_NAME = settings.get("LANGUAGE_COOKIE_NAME", "blueking_language")
LANGUAGE_COOKIE_PATH = settings.get("LANGUAGE_COOKIE_PATH", "/")
LANGUAGE_COOKIE_DOMAIN = settings.get("LANGUAGE_COOKIE_DOMAIN", settings.get("BK_COOKIE_DOMAIN"))

# 是否启用多租户模式，本配置项仅支持在初次部署时配置，部署后不支持动态调整
ENABLE_MULTI_TENANT_MODE = settings.get("ENABLE_MULTI_TENANT_MODE", False)

# --------
# 各系统地址相关配置
# --------

# 统一登录页面地址，用于模板渲染，必填
LOGIN_FULL = settings.get("LOGIN_FULL", "")

## 网关 API 访问地址模板，须含 {api_name}。平台注入名也是 BK_API_URL_TMPL。
## 两种常见形态都可以：
##   https://bkapi.example.com/api/{api_name}/
##   https://{api_name}.apigw.example.com
## bkaidev 的 LLM 基址从这个模板 + BKAIDEV_APIGW_ENVIRONMENT 拼出来，不要在 BKAIDEV_MODEL_CONFIG 里再配一份。
BK_API_URL_TMPL = settings.get("BK_API_URL_TMPL", "")

## 调用网关时使用的环境名（stage），各网关没有单独配置时都用它。
APIGW_ENVIRONMENT = settings.get("APIGW_ENVIRONMENT", "prod")

## 各网关可以用不同的环境，例如 bkaidev 用 prod、开发者中心用 stag。留空时用 APIGW_ENVIRONMENT。
BKAIDEV_APIGW_ENVIRONMENT = settings.get("BKAIDEV_APIGW_ENVIRONMENT") or APIGW_ENVIRONMENT
BKPAAS_APIGW_ENVIRONMENT = settings.get("BKPAAS_APIGW_ENVIRONMENT") or APIGW_ENVIRONMENT

## 开发者中心在 API 网关上的网关名。发布和建项目时注册用户都用它和 BK_API_URL_TMPL 拼地址。
## 开发者中心不同版本的网关名不一样，按实际部署覆盖。
BKPAAS_APIGW_NAME = settings.get("BKPAAS_APIGW_NAME", "bkpaas3")

## 开发者中心前端站点地址，只用来拼发布结果里的开发者中心页面链接（日志、部署管理、环境变量、成员、
## 部署详情）。网关模板只能拼出 API 地址，拼不出页面地址。留空时这些链接为空，发布本身不受影响。
BKPAAS_URL = settings.get("BKPAAS_URL", "")

## 项目可申请的增强服务在本部署开发者中心的申请规则，键是服务类型（见 addons.constants.AddonKind），
## 值可含 service_name（注册名）和 plan（方案名），如 {"mysql": {"service_name": "gcs_mysql"}}。
## 没配的项用 addons.constants.ADDON_SPECS 中的默认值（mysql 为 mysql + default）。注册名由部署决定，
## 开发者中心没有按类型查服务的接口，只能配置。已有预览实例的幂等键绑定了方案，部署用起来之后不要改 plan，
## 要换规格请运维改开发者中心里该方案映射的真实方案。启动时校验，配错进程起不来。
BKPAAS_ADDONS: dict[str, dict[str, str]] = dict(settings.get("BKPAAS_ADDONS") or {})

## 用户态 access_token 的签发地址。AGENT_MODEL_SOURCE 为 bkaidev 时必填。
## 支持直连 auth api 或 SSM 两种 backend，由 BKAUTH_BACKEND_TYPE 决定：bk_token 用 SSM，其余用 auth api。
TOKEN_AUTH_ENDPOINT = settings.get("TOKEN_AUTH_ENDPOINT", "")

## 换票请求体里的 env_name，可选 prod / test；BKAUTH_BACKEND_TYPE 为 bk_token 时不使用。
AUTH_ENV_NAME = settings.get("AUTH_ENV_NAME", "prod")

# --------
# 用户鉴权模块 bkpaas_auth SDK 相关配置
# --------

# 是否启用多租户模式, 需要和 ENABLE_MULTI_TENANT_MODE 保持一致
BKAUTH_ENABLE_MULTI_TENANT_MODE = ENABLE_MULTI_TENANT_MODE

## 用户身份校验类型，同时决定换票 backend：bk_token 直连 SSM，其余直连 auth api。
BKAUTH_BACKEND_TYPE = settings.get("BKAUTH_BACKEND_TYPE", "bk_token")
## bkpaas_auth 只认这两个名字，值直接取本服务的 APP_CODE / APP_SECRET，不单独配置。
BKAUTH_TOKEN_APP_CODE = APP_CODE
BKAUTH_TOKEN_SECRET_KEY = APP_SECRET

# 如果当前环境没有 bk-login 网关，则设置 BKAUTH_USER_INFO_APIGW_URL 为空字符串, bkpaas_auth 将使用 BKAUTH_USER_COOKIE_VERIFY_URL
# 如果设置了有效的 BKAUTH_USER_INFO_APIGW_URL, BKAUTH_USER_COOKIE_VERIFY_URL 配置将被忽略, 使用网关进行用户身份校验
# 多租户模式下(BKAUTH_ENABLE_MULTI_TENANT_MODE=True)必须设置有效的 BKAUTH_USER_INFO_APIGW_URL, 否则无法使用租户功能
BKAUTH_BK_LOGIN_APIGW_STAGE = settings.get("BKAUTH_BK_LOGIN_APIGW_STAGE", "prod")
BKAUTH_USER_INFO_APIGW_URL = settings.get("BKAUTH_USER_INFO_APIGW_URL", "")
BKAUTH_USER_COOKIE_VERIFY_URL = settings.get("BKAUTH_USER_COOKIE_VERIFY_URL", "")

BKAUTH_TOKEN_USER_INFO_ENDPOINT = settings.get("BKAUTH_TOKEN_USER_INFO_ENDPOINT", "")

# --------
# 项目 Project 源码相关配置（存储、远程仓库等）
# --------

## 蓝鲸制品库的连接配置，仅基础配置，具体仓库名和 key 在各自对应的模型中。
## 发布用的源码包只能存在制品库（要签预签名下载地址），所以这一项是必填的。
BLOBSTORE_BKREPO_CONFIG = settings.get("BLOBSTORE_BKREPO_CONFIG")

## 存放发布用源码包的制品库通用仓库名，需事先在 BLOBSTORE_BKREPO_CONFIG.PROJECT 下建好。
BLOBSTORE_BUCKET_SOURCE_PACKAGES = settings.get("BLOBSTORE_BUCKET_SOURCE_PACKAGES", "app-spark-source-packages")

## 蓝鲸数据库内容加密私钥（EncryptField）。进程启动必须配置，没有默认值。
## python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
_encrypt_key = settings.get("BKKRILL_ENCRYPT_SECRET_KEY")
BKKRILL_ENCRYPT_SECRET_KEY = _encrypt_key if isinstance(_encrypt_key, bytes) else str(_encrypt_key).encode()
ENCRYPT_CIPHER_TYPE = settings.get("ENCRYPT_CIPHER_TYPE", "FernetCipher")

## Git 持久化（repo-server）。字段见 RepoServerConfig。clone_url 是 Agent 侧地址，
## 与 base_url（本服务调 API）可以不同。
## 默认值仅用于让配置结构校验通过（typecheck、以及缺少配置时仍能启动）。repo-server.invalid
## 无法解析，真正使用时会连接失败。生产环境必须显式配置 REPO_SERVER。
REPO_SERVER = settings.get(
    "REPO_SERVER",
    {
        "type": "forgejo",
        "base_url": "http://repo-server.invalid",
        "clone_url": "http://repo-server.invalid",
        "org": "app-spark",
        "service_account": "app-spark-bot",
        "service_account_password": "unset",
    },
)


# --------
# Agent Runtime 驱动相关配置
# --------

## 用什么方式为一个会话拉起 Agent Runtime，可选值见 agent.runtime.constants.AgentRuntimeProviderType，
## local_process 在本机 spawn agent，预览由本服务反代。e2b 为每个会话创建一个沙箱，并在沙箱内
## 启动 Agent，预览直接打开 get_host 查回来的域名。
AGENT_RUNTIME_PROVIDER = settings.get("AGENT_RUNTIME_PROVIDER", "local_process")

## 上述驱动方式各自的配置，字段以对应的 config 类为准。
##
## local_process 类型配置示例（详见 LocalProcessConfig）：
##
## AGENT_RUNTIME_PROVIDER_CONFIG:
##   ## 必填。agent 项目目录。
##   agent_project_dir: /srv/app-spark/agent
##   ## 必填。各 Project 的 workspace 的父目录，实际工作目录为 {workspace_root}/{project_id}。
##   workspace_root: /var/lib/app-spark/workspaces
##   ## 必填。各会话状态目录的父目录。
##   state_root: /var/lib/app-spark/agent-state
##   ## 本服务对 agent 进程可达的地址，agent 用它把会话状态回写回来。默认 http://127.0.0.1:8000。
##   callback_base_url: http://127.0.0.1:8000
##   ## 等待新起的 Runtime 通过 /health 健康检查的超时秒数。
##   startup_timeout_seconds: 60
##   ## 其余要透给 agent 进程的 APP_SPARK_AGENT_* 变量。只收这个前缀，模型相关的变量也不收，
##   ## 那些由下面的 AGENT_MODEL_SOURCE 决定。
##   extra_env: {}
##
## e2b 类型配置示例（详见 E2BConfig）：
##
## AGENT_RUNTIME_PROVIDER_CONFIG:
##   ## 必填。E2B 兼容服务的 API 凭据和管理 API 地址，不使用 SDK 的公共默认值。
##   api_key: ''
##   api_url: https://example.com/e2b
##   ## 必填。本服务的对外地址，沙箱内的 agent 用它回写会话状态。
##   callback_base_url: https://app-spark.example.com
##   ## 必填。预装了 Agent 的沙箱模板（由 agent 镜像添加而来），没有默认值。
##   template: app-spark-agent
##   ## 可选。API 未返回 sandbox_domain 时的端口域名后缀。
##   domain: example.com
##   ## 可选。空闲多少秒后回收沙箱，默认 1800。同时作为 agent 的空闲退出时间；沙箱存活期在每轮
##   ## 对话开始和结束时续为这个秒数，预览和查询状态不续期。一轮进行中不再续。
##   idle_timeout_seconds: 1800
##   ## 可选。沙箱最长存活秒数，默认 86400；超过后在下一轮对话开始前重建，不打断进行中的对话。
##   ## 必须比 E2B 平台自己的沙箱存活上限小，至少留出最长一轮对话的时间：否则快到期的沙箱照常被
##   ## 复用，平台到点直接销毁它，Agent 来不及推送。
##   max_lifetime_seconds: 86400
##   ## 可选。Agent Runtime 监听的沙箱端口，默认 8000。
##   runtime_port: 8000
##   ## 可选。工作区应用固定监听的沙箱端口，默认 9000。
##   preview_port: 9000
##   ## 可选。暴露端口代理使用的协议，默认 https。预览由浏览器直接打开这个协议的地址，平台页面是
##   ## https 时这里也必须是 https，否则 iframe 会被当成混合内容拦掉。
##   port_scheme: https
##   ## 可选。沙箱内 agent 的 workspace 与状态目录，两者不能互相包含。
##   workspace_dir: /data/workspace
##   state_dir: /data/state
##   ## 可选。在沙箱内启动 agent 的命令。envd 不继承镜像的 PATH，所以默认用绝对路径。
##   agent_command: /app/.venv/bin/python -m app_spark_agent
##   ## 可选。provider 在沙箱内执行所有命令（启动、停止、探测 agent，读日志）所用的用户，默认 user。
##   agent_user: user
##   ## 可选。agent 输出日志在沙箱内的路径，启动失败时会截取末尾返回。
##   agent_log_path: /tmp/app-spark-agent.log
##   ## 可选。等待 agent 通过 /health 健康检查的超时秒数。
##   startup_timeout_seconds: 60
##   ## 其余要透给 agent 的 APP_SPARK_AGENT_* 变量，规则与 local_process 相同。
##   extra_env: {}
AGENT_RUNTIME_PROVIDER_CONFIG = settings.get("AGENT_RUNTIME_PROVIDER_CONFIG", {})

## Agent Runtime 调模型走哪条路，可选值见 agent.runtime.constants.ModelSource：
## bkaidev（默认）走 bkaidev 的 LLM 网关，拉起 Runtime 时用当前用户的登录态换一张用户态
## access_token 交给它；direct 直连模型厂商，用 AGENT_DIRECT_MODEL_CONFIG 里固定的 key。
AGENT_MODEL_SOURCE = settings.get("AGENT_MODEL_SOURCE", "bkaidev")

## AGENT_MODEL_SOURCE 为 direct 时必填，字段详见 DirectModelConfig。
##
## AGENT_DIRECT_MODEL_CONFIG:
##   ## 必填。pydantic-ai 的 <provider>:<model>；本地不花钱跑通可用 fake:write-file。
##   model: deepseek:deepseek-v4-flash
##   ## 可选。厂商 API Key，fake: 模型不需要。
##   api_key: ''
##   ## 以下均可选，只用于模型列表接口的展示，不注入 Runtime。
##   ## name 缺省取 model 冒号后的部分；context_window 是上下文窗口的 token 数，缺省为未知。
##   name: DeepSeek V4 Flash
##   context_window: 128000
AGENT_DIRECT_MODEL_CONFIG = settings.get("AGENT_DIRECT_MODEL_CONFIG", {})

## AGENT_MODEL_SOURCE 为 bkaidev 时可选，字段详见 BkAidevModelConfig。
##
## access_token 由本服务按「USER_ACCESS_TOKEN_APP_CODE + 当前用户」向 TOKEN_AUTH_ENDPOINT 申请，不落库、
## 不缓存：签发服务在现有 token 仍有效时原样返回，不会因为新开会话而把用户已有的 token 废掉。
## APP_SECRET 和 USER_ACCESS_TOKEN_APP_SECRET 都不会交给 Agent Runtime。
##
## LLM 基址不在这里配，由 {BK_API_URL_TMPL:bkaidev}/{BKAIDEV_APIGW_ENVIRONMENT}/openapi/aidev/gateway/llm/v1 拼出。
##
## BKAIDEV_MODEL_CONFIG:
##   ## 可选。默认模型，不在可选列表里时取列表第一个。
##   default_model_id: deepseek-v4-flash
##   ## 可选。可选模型的 ID 或通配模式（fnmatch，区分大小写），顺序即展示顺序，为空时不过滤。
##   available_models:
##     - deepseek-*-flash
##     - hy4-*
##     - qwen3-5-397B
BKAIDEV_MODEL_CONFIG = settings.get("BKAIDEV_MODEL_CONFIG", {})

# --------
# 本服务自己调模型（目前用于给从一句话创建的项目起名）
# --------

## 走哪条路，可选值见 ext.llm.config.LLMSource。与 Agent Runtime 的 AGENT_MODEL_SOURCE 分开配，这类小活儿
## 可以换更便宜、更快的模型：
## - bkaidev（默认）：走 bkaidev 的 LLM 网关，基址与 Agent Runtime 相同（BK_API_URL_TMPL + BKAIDEV_APIGW_ENVIRONMENT
##   拼出），凭用户态 access_token 调用。token 由有用户态的请求先换好，再交给后台任务；
## - direct：直连模型厂商，用 LLM_DIRECT_CONFIG 里固定的 key；
## - fake：不发起网络请求的假模型，本地不花钱跑通链路用。
LLM_SOURCE = settings.get("LLM_SOURCE", "bkaidev")

## LLM_SOURCE 为 bkaidev 时使用的模型 ID，不带厂商前缀。
LLM_BKAIDEV_MODEL_ID = settings.get("LLM_BKAIDEV_MODEL_ID", "deepseek-v4-flash")

## LLM_SOURCE 为 direct 时必填，字段详见 infras.llm.DirectLLMConfig。
##
## LLM_DIRECT_CONFIG:
##   ## 必填。pydantic-ai 的 <provider>:<model>。
##   model: deepseek:deepseek-v4-flash
##   ## 必填。厂商 API Key。
##   api_key: ''
LLM_DIRECT_CONFIG = settings.get("LLM_DIRECT_CONFIG", {})

## 单次模型请求的超时秒数。
LLM_TIMEOUT_SECONDS = settings.get("LLM_TIMEOUT_SECONDS", 30)

## 会话上下文文档存哪儿，字段见 ContextStorageConfig。一份 context 可能有好几 MB，所以走 blob
## 存储而不是塞进 MySQL 行里。会话冷启动就是从这里把文档取回来再注入新 Runtime。
AGENT_CONTEXT_STORAGE = settings.get(
    "AGENT_CONTEXT_STORAGE",
    {"backend": "host_tmp_path", "root": "/tmp/app-spark/agent-contexts"},
)

## 会话里用户上传的文件附件存哪儿，字段与 AGENT_CONTEXT_STORAGE 相同。附件的元数据在数据库里，
## 字节在这里；前端预览经本服务读出，Agent 从哪下载由存储后端决定（bk_repo 签预签名地址）。
AGENT_ATTACHMENT_STORAGE = settings.get(
    "AGENT_ATTACHMENT_STORAGE",
    {"backend": "host_tmp_path", "root": "/tmp/app-spark/agent-attachments"},
)

## 一个会话保留多少个最近的上下文版本。每一版单独存一份 blob（写入因此不用加锁、也不用维护
## 「最新」指针），代价是版本会累积，所以要有保留上限。冷启动只读最新一版，多留的几版是排障和
## 人工恢复的余量。
## 小于 1 会被抬回 1：最新那一版是冷启动唯一能依赖的东西，任何配置都不该把它清掉。
AGENT_CONTEXT_VERSIONS_KEPT = settings.get("AGENT_CONTEXT_VERSIONS_KEPT", 5)

## 一个会话保留多少个最近的检查点。冷启动只用最新的那一个（见 lifecycle.utils._restore_files），
## 多留的几行只用于排查；行本身很小，不钉住任何上下文版本。
AGENT_CHECKPOINTS_KEPT = settings.get("AGENT_CHECKPOINTS_KEPT", 3)

## 请求体读入内存的上限（字节）。必须调高：Runtime 回写状态走的是普通 JSON 请求体，而一份
## context 的压缩预算是 480,000 token（见 agent 侧 COMPACTION_TARGET_TOKENS），序列化之后远超
## Django 默认的 2.5MB。
DATA_UPLOAD_MAX_MEMORY_SIZE = settings.get("DATA_UPLOAD_MAX_MEMORY_SIZE", 64 * 1024 * 1024)


# 子路径部署：Ingress 会把此外前缀剥掉再转给应用（见 charts 中的 ingress.yaml）。
# 对外 URL 用 reverse_public()。Agent Runtime 回写地址是否带此外前缀由各 provider 决定。
# 空字符串视为未配置，与部署在站点根路径等价。
FORCE_SCRIPT_NAME = settings.get("FORCE_SCRIPT_NAME") or None

# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/6.2/howto/static-files/
STATIC_ROOT = str(BASE_DIR / "public" / "static")
# 未显式配置时跟 FORCE_SCRIPT_NAME 走，避免静态资源仍指向站点根路径。
_static_url = settings.get("STATIC_URL")
if _static_url is None:
    STATIC_URL = f"{FORCE_SCRIPT_NAME.rstrip('/')}/static/" if FORCE_SCRIPT_NAME else "/static/"
else:
    STATIC_URL = _static_url
