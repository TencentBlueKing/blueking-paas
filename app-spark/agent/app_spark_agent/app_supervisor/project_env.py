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

"""The workspace project's own Python environment: its uv settings and its sync.

依赖属于用户项目：pyproject.toml 与 uv.lock 在 workspace 里，随代码保存和下载；环境建在
workspace/.venv，launch 前由 uv sync 按锁文件对齐。平台只提供模板和包源。

项目由模型在真要开始写代码时用 init_project 工具（tools/init_project.py）从模板建，而不是
每轮 run 开始时自动拷：只聊天、不改文件的会话就不会因为两份模板文件而多出一次提交。
"""

import asyncio
import os
import shutil
import signal
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import IO

from app_spark_agent import settings
from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.app_arch.pyproject import WorkspacePyproject
from app_spark_agent.app_supervisor.types import AppLaunchFailed
from app_spark_agent.utils import killpg_ignore_absent

# init_project 判「已有项目」也只看 pyproject.toml：只剩 uv.lock 时它会按模板重建，这条指引才走得通。
NO_PROJECT_DETAIL = (
    "The workspace has no pyproject.toml, so there are no dependencies to install. "
    "Create the project with the `init_project` tool, then launch again."
)

# 冷缓存下首次联网解析加下载的上限。缓存预热过的模板只要零点几秒，这个值是给模型新加了
# 依赖、要现下的那一次留的。
SYNC_TIMEOUT_SECONDS = 300.0

# 失败时交回模型的 uv 输出尾巴。uv 把真正的原因写在最后几行，全文在应用日志里。
SYNC_OUTPUT_TAIL_CHARS = 2000

# 启动前钩子（如 Django migrate）的超时上限。建表正常在一两秒内完成，留足余量防冷盘抖动。
PRE_START_TIMEOUT_SECONDS = 60.0

# 指向 agent 自己的环境，交给项目的 uv 会出事：UV_PROJECT_ENVIRONMENT 会让 uv sync 把 agent
# 的 venv 按项目依赖「对齐」掉；VIRTUAL_ENV 是以 `uv run` 启动 agent 时留下的，只会招来
# 「与项目环境不符」的告警。
_AGENT_ENVIRONMENT_KEYS = frozenset({"VIRTUAL_ENV", "UV_PROJECT_ENVIRONMENT"})

# 预览库配置只由控制面注入。即使只继承了宿主机的一个 MYSQL_HOST，也会让无库模板启动失败。
ADDON_CONNECTION_KEYS: dict[AddonKind, frozenset[str]] = {
    AddonKind.MYSQL: frozenset(
        f"{prefix}_{field}"
        for prefix in ("MYSQL", "GCS_MYSQL")
        for field in ("HOST", "PORT", "NAME", "USER", "PASSWORD")
    ),
}
_ALL_CONNECTION_KEYS = frozenset(key for keys in ADDON_CONNECTION_KEYS.values() for key in keys)


def project_venv(workspace: Path) -> Path:
    """Return the virtual environment uv sync builds for the workspace project."""
    return workspace / ".venv"


def project_python(workspace: Path) -> Path:
    """Return the interpreter uv sync builds for the workspace project."""
    return project_venv(workspace) / "bin" / "python"


def strip_agent_environ(source: Mapping[str, str]) -> dict[str, str]:
    """Drop the Agent's settings, its venv and any inherited MySQL connection settings.

    The Agent's venv is also dropped from PATH. Left there (the image puts /app/.venv/bin first),
    a bare `python`, `pip` or `uvicorn` run by the model's Shell or by the application resolves to
    the Agent's own, so the model sees the Agent's packages instead of the project's, and a
    `pip install` changes the Agent itself.
    """
    agent_bins = _agent_bin_dirs(source)
    env = {
        key: value
        for key, value in source.items()
        if not key.startswith(settings.ENV_PREFIX)
        and key not in _AGENT_ENVIRONMENT_KEYS
        and key not in _ALL_CONNECTION_KEYS
    }
    if "PATH" in env:
        env["PATH"] = os.pathsep.join(
            entry for entry in env["PATH"].split(os.pathsep) if os.path.normpath(entry) not in agent_bins
        )
    return env


def _agent_bin_dirs(source: Mapping[str, str]) -> frozenset[str]:
    """Return the bin directories of the venvs the Agent runs in, normalized for comparison."""
    venvs = [source[key] for key in _AGENT_ENVIRONMENT_KEYS if source.get(key)]
    # 只认真在 venv 里跑的情况：不在 venv 里时 sys.prefix 是系统 Python，它的 bin（如 /usr/bin）
    # 绝不能从 PATH 里拿掉。
    if sys.prefix != sys.base_prefix:
        venvs.append(sys.prefix)
    return frozenset(os.path.normpath(os.path.join(venv, "bin")) for venv in venvs)


def uv_environ(source: Mapping[str, str]) -> dict[str, str]:
    """Copy source for running uv against the workspace project.

    Shared by the sync before each launch and the model's Shell, so that `uv add` in the shell
    resolves against the same index the launch installs from.

    The project's .venv is deliberately not put on PATH: it only exists after init_project and
    the first sync, and the model reaches it through `uv run` anyway.
    """
    env = strip_agent_environ(source)
    env["UV_DEFAULT_INDEX"] = settings.PACKAGE_INDEX_URL

    # 沙箱里只有镜像自带的 Python。模型改了 requires-python 时，宁可当场报「找不到解释器」，
    # 也不要卡在一次注定失败的下载上。
    env["UV_PYTHON_DOWNLOADS"] = "never"
    return env


def require_project(workspace: Path) -> WorkspacePyproject:
    """Return the workspace project required for launch.

    :raises AppLaunchFailed: The workspace has no pyproject.toml.
    """
    # uv 自己也会报找不到 pyproject.toml，但不会告诉模型该用哪个工具去建。
    project = WorkspacePyproject(workspace)
    if not project.exists():
        raise AppLaunchFailed(NO_PROJECT_DETAIL)
    return project


async def sync_project_environment(workspace: Path, log_path: Path) -> None:
    """Bring workspace/.venv in line with the project's lock file, installing what is missing."""
    require_project(workspace)

    uv = shutil.which("uv")
    if uv is None:
        raise AppLaunchFailed(
            "The platform's `uv` command is missing, so the project's dependencies cannot be installed. "
            "The workspace code did not cause this and cannot fix it; report it to the user."
        )

    # 不加 --frozen / --locked：模型手改 pyproject.toml 却没重新锁时，就地重锁比报错让它再跑一遍
    # 更直接。uv.lock 因此可能在 launch 时被改写，它本来就是项目文件，会随这一轮一起保存。
    await _run_logged_command(
        (uv, "sync", "--no-dev"),
        cwd=workspace,
        env=uv_environ(os.environ),
        log_path=log_path,
        timeout_seconds=SYNC_TIMEOUT_SECONDS,
        start_error="`uv sync` could not be started: {exc}",
        timeout_error=(
            f"Installing the project's dependencies did not finish within {SYNC_TIMEOUT_SECONDS:.0f}s; "
            "the package index may be unreachable from the sandbox. The last output of `uv sync`:\n{tail}"
        ),
        exit_error="Installing the project's dependencies failed (`uv sync` exited with {code}):\n{tail}",
    )


async def run_pre_start_command(
    workspace: Path,
    argv: tuple[str, ...],
    log_path: Path,
    *,
    env: Mapping[str, str],
) -> None:
    """Run one pre-start command in the project workspace and fail the launch when it does not finish."""

    # 错误里只留可执行文件名。调用方传入的往往是项目 .venv 里的绝对路径，整段贴给模型没有帮助。
    command_label = " ".join((Path(argv[0]).name, *argv[1:]))

    await _run_logged_command(
        argv,
        cwd=workspace,
        env=env,
        log_path=log_path,
        timeout_seconds=PRE_START_TIMEOUT_SECONDS,
        start_error=f"Pre-start command `{command_label}` could not be started: {{exc}}",
        timeout_error=(
            f"Pre-start command `{command_label}` did not finish within {PRE_START_TIMEOUT_SECONDS:.0f}s:\n{{tail}}"
        ),
        exit_error=f"Pre-start command `{command_label}` failed (exited with {{code}}):\n{{tail}}",
    )


async def _run_logged_command(
    argv: tuple[str, ...],
    *,
    cwd: Path,
    env: Mapping[str, str],
    log_path: Path,
    timeout_seconds: float,
    start_error: str,
    timeout_error: str,
    exit_error: str,
) -> None:
    """Run one workspace subprocess with its output appended to log_path and bounded by timeout_seconds."""

    # 输出直接写进日志文件，不走管道：超时或被取消时已经打出来的诊断照样留在日志里。
    # 也躲开了管道的一个坑：Process.wait() 要等管道读到 EOF 才返回，构建后端若 setsid 出一个
    # 继承了输出的进程，杀掉子进程组也关不掉写端，wait() 就永远等不到，launch 锁跟着不放。
    with _open_output(log_path) as output:
        start = output.seek(0, os.SEEK_END)
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=cwd,
                env=dict(env),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=output,
                stderr=asyncio.subprocess.STDOUT,
                # 独立进程组：超时或被取消时，连子进程拉起的构建后端或孙进程一起杀掉。
                start_new_session=True,
            )
        except OSError as exc:
            raise AppLaunchFailed(_render_error_message(start_error, exc=exc)) from exc

        try:
            await asyncio.wait_for(process.wait(), timeout_seconds)
        except TimeoutError:
            tail = await asyncio.to_thread(_read_tail, output, start)
            raise AppLaunchFailed(_render_error_message(timeout_error, tail=tail)) from None
        finally:
            # 超时之外，所在的 launch 被取消也走这里。不收掉就会留下一个没人等的孤儿进程。
            if process.returncode is None:
                killpg_ignore_absent(process.pid, signal.SIGKILL)
                await process.wait()

        if process.returncode != 0:
            tail = await asyncio.to_thread(_read_tail, output, start)
            raise AppLaunchFailed(_render_error_message(exit_error, code=process.returncode, tail=tail))


def _render_error_message(template: str, **values: object) -> str:
    """Replace known error placeholders without interpreting command output as a format string."""
    for name, value in values.items():
        template = template.replace(f"{{{name}}}", str(value))

    return template


def _open_output(log_path: Path) -> IO[bytes]:
    """Open log_path for uv to append to and for reading its output back."""
    try:
        return log_path.open("a+b")
    except OSError:
        # 日志写不进去也不能挡住 launch。换成临时文件，失败时照样有输出交回模型。
        return tempfile.TemporaryFile()


def _read_tail(output: IO[bytes], start: int) -> str:
    """Return the end of what was written to output from offset start on."""
    end = output.seek(0, os.SEEK_END)
    # 按字节往回多取一些：UTF-8 一个字符最多 4 字节，截在半个字符上的乱码落在字符截取之外。
    output.seek(max(start, end - SYNC_OUTPUT_TAIL_CHARS * 4))
    return output.read().decode(errors="replace")[-SYNC_OUTPUT_TAIL_CHARS:].strip()
