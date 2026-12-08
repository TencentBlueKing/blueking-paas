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

"""Python 应用的运行时、启动命令和项目模板。

什么时候建、叫什么名字交给模型，文件内容交给程序：pyproject.toml 里服务器版本钉死、
uv.lock 与模板逐字一致、Django 最小骨架预置平台所需配置，这些是启动器、预览和部署依赖的基础，
不能指望模型每次照着抄对。
"""

import re
import shlex
import tomllib
from pathlib import Path

from app_spark_agent import settings
from app_spark_agent.app_arch.files import (
    AppArchErrorCode,
    FileSyncResult,
    FileSyncStatus,
    sync_text_files,
)
from app_spark_agent.app_arch.stacks import DEFAULT_APP_STACK, AppStack, get_stack_spec

PYTHON_VERSION = "3.14"
PYTHON_VERSION_FILENAME = ".python-version"
PYTHON_PROJECT_FILES = ("pyproject.toml", "uv.lock")

# 显式列出新项目骨架文件而不是遍历整个目录，防止本地开发或镜像构建时残留的 .venv / __pycache__
# 被误写进用户 workspace。
DJANGO_SCAFFOLD_FILES = (
    "manage.py",
    "config/__init__.py",
    "config/settings.py",
    "config/urls.py",
    "config/wsgi.py",
    "config/auth/__init__.py",
    "config/auth/apps.py",
    "config/auth/backends.py",
    "config/auth/middleware.py",
    "config/auth/templates/auth/login_unavailable.html",
)

# pyproject.toml 放最后写入，充当初始化完成的原子标记：如果写骨架或 uv.lock 中途失败，
# 重试 init_project 不会因为提前看到 pyproject.toml 而跳过补齐剩余文件。
TEMPLATE_PROJECT_FILES = (*DJANGO_SCAFFOLD_FILES, "uv.lock", "pyproject.toml")

# 听所有网卡，给沙箱外的预览代理和 PaaS Service 访问。判活仍只连 127.0.0.1。
APP_LISTEN_HOST = "0.0.0.0"

# 只收 PEP 503 规范化后的名字：uv 在 uv.lock 里记的就是这个形式。pyproject.toml 写成别的样子，
# uv 会判锁文件过期，新项目首次启动就得联网重新解析，模板预热的缓存也就白热了。
_PROJECT_NAME_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
PROJECT_NAME_MAX_LENGTH = 64

EXISTS_DETAIL = (
    "The workspace already has a pyproject.toml. Keep using it: add packages with "
    "`uv add` instead of creating the project again."
)

REPLACED_LOCK_DETAIL = (
    "The workspace had a uv.lock without a pyproject.toml, which uv cannot use; it was replaced "
    "together with the new pyproject.toml."
)


def render_python_version() -> str:
    """Return the runtime selector written to .python-version."""
    return f"{PYTHON_VERSION}\n"


def sync_python_version(workspace: Path) -> FileSyncResult:
    """Create or repair the Python runtime selector."""
    return sync_text_files(workspace, {PYTHON_VERSION_FILENAME: render_python_version()})


def build_server_args(port: int, *, stack: AppStack = DEFAULT_APP_STACK) -> tuple[str, ...]:
    """Return the WSGI/ASGI server arguments shared by preview and deployment for stack."""
    spec = get_stack_spec(stack)

    if stack is AppStack.DJANGO:
        # FIXME(mysql): 过渡期使用 SQLite 时显式锁死 --workers 1，覆盖 bk-buildpack-python 自动注入的
        # WEB_CONCURRENCY，避免多进程并发写同一个 db.sqlite3 触发 database is locked；同时配合
        # --threads 4 防止单线程同步 worker 在慢请求下阻塞整站。切到 MySQL 增强服务后放开 --workers。
        return (
            "-m",
            "gunicorn",
            spec.import_path,
            "--bind",
            f"{APP_LISTEN_HOST}:{port}",
            "--workers",
            "1",
            "--threads",
            "4",
            "--access-logfile",
            "-",
            "--error-logfile",
            "-",
        )

    return (
        "-m",
        "uvicorn",
        spec.import_path,
        "--host",
        APP_LISTEN_HOST,
        "--port",
        str(port),
    )


def build_proc_command(port: int, *, stack: AppStack = DEFAULT_APP_STACK) -> str:
    """Return the portable deployment command equivalent to the preview command on port."""
    spec = get_stack_spec(stack)
    serve_args = ("python", *build_server_args(port, stack=stack))

    if spec.pre_start_args is None:
        return shlex.join(serve_args)

    # FIXME(mysql): 过渡期使用 SQLite 时，独立容器的 hooks.preRelease 建表结果无法共享给 web 容器，
    # 所以暂时通过 sh -c 在 procCommand 里先跑 migrate 再 exec 启动服务器（开发者中心用
    # shlex.split 拆解 procCommand，不能裸写 &&）。后续接入开发者中心 MySQL 增强服务后，
    # 改为在 app_desc.yaml 声明 addons 与 hooks.preRelease，procCommand 恢复为单行 serve 命令。
    pre_start = shlex.join(("python", *spec.pre_start_args))
    serve = shlex.join(("exec", *serve_args))
    return shlex.join(("sh", "-c", f"{pre_start} && {serve}"))


def sync_python_project(
    workspace: Path,
    raw_name: str,
    template: Path | None = None,
) -> FileSyncResult:
    """Write the template under raw_name, when the workspace has no pyproject.toml."""

    # 所有失败结果折叠成 FileSyncResult 而不是抛异常：工具抛异常会打断整轮对话，折叠后模型可以换个名字重试。
    name = normalize_project_name(raw_name)
    if name is None:
        return FileSyncResult(
            status=FileSyncStatus.FAILED,
            files=TEMPLATE_PROJECT_FILES,
            errcode=AppArchErrorCode.INVALID_PROJECT_NAME,
            detail=(
                f"{raw_name!r} cannot be used as a project name. Use at most {PROJECT_NAME_MAX_LENGTH} "
                "lowercase ASCII letters, digits and hyphens, for example `todo-board`."
            ),
        )

    # 只看 pyproject.toml，与 launch 判「还没有项目」的条件（project_env.NO_PROJECT_DETAIL）一致，
    # 否则两边会把模型互相推给对方。有 pyproject.toml 就永不覆盖：不管是已有 Django 项目还是存量
    # FastAPI 项目，都不会被重写；files 只报项目依赖文件，避免把不存在的 Django 骨架报给存量 FastAPI 项目。
    if (workspace / "pyproject.toml").exists():
        return FileSyncResult(
            status=FileSyncStatus.UNCHANGED,
            files=PYTHON_PROJECT_FILES,
            detail=EXISTS_DETAIL,
        )

    # 反过来只剩 uv.lock 时，uv 什么也做不了（uv add 直接报找不到 pyproject.toml），而提示词又
    # 禁止模型手写或手改这两个文件。按模板一并重写，写出来的仍是配套的一对。
    replaced_lock = (workspace / "uv.lock").exists()
    try:
        rendered = render_python_project(name, template)
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        return FileSyncResult(
            status=FileSyncStatus.FAILED,
            files=TEMPLATE_PROJECT_FILES,
            errcode=AppArchErrorCode.TEMPLATE_FAILED,
            detail=f"Could not render the Python project template: {exc}",
        )

    result = sync_text_files(workspace, rendered)
    if result.status is FileSyncStatus.FAILED:
        return result

    created_detail = f"Created Python project {name}."
    detail = f"{created_detail} {REPLACED_LOCK_DETAIL}" if replaced_lock else created_detail
    return FileSyncResult(
        status=result.status,
        files=result.files,
        changed=result.changed,
        detail=detail,
    )


def normalize_project_name(raw: str) -> str | None:
    """Return raw in the normalized form uv records in uv.lock, or None when it has no such form."""
    name = re.sub(r"[\s._-]+", "-", raw.strip()).lower().strip("-")
    if len(name) > PROJECT_NAME_MAX_LENGTH or not _PROJECT_NAME_PATTERN.fullmatch(name):
        return None

    return name


def render_python_project(name: str, template: Path | None = None) -> dict[str, str]:
    """Return the template's project and scaffold files with the project renamed to name."""
    template_dir = settings.APP_TEMPLATE_DIR if template is None else template
    project_texts = {
        filename: (template_dir / filename).read_text(encoding="utf-8") for filename in PYTHON_PROJECT_FILES
    }
    template_name = tomllib.loads(project_texts["pyproject.toml"])["project"]["name"]

    # 按行替换而不是解析再写回：标准库只能读 TOML，不能写；而替换一行能保证锁文件里其余内容
    # 逐字不变，uv 才认它没过期。模板里项目名之外不能再有一行同样的 name，否则就分不清了。
    pattern = re.compile(rf'^name = "{re.escape(template_name)}"$', re.MULTILINE)
    renamed_project: dict[str, str] = {}
    for filename, text in project_texts.items():
        renamed, count = pattern.subn(f'name = "{name}"', text)
        if count != 1:
            raise RuntimeError(f"Expected the template's {filename} to name the project once, found {count}")

        renamed_project[filename] = renamed

    # 按 TEMPLATE_PROJECT_FILES 顺序输出，确保 pyproject.toml 最后落盘作为初始化完成的原子标记。
    rendered: dict[str, str] = {}
    for filename in DJANGO_SCAFFOLD_FILES:
        rendered[filename] = (template_dir / filename).read_text(encoding="utf-8")

    rendered["uv.lock"] = renamed_project["uv.lock"]
    rendered["pyproject.toml"] = renamed_project["pyproject.toml"]
    return rendered
