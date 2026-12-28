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

"""How the workspace application is started: the command, the environment, the log file."""

import os
from collections.abc import Mapping
from pathlib import Path

from app_spark_agent import settings
from app_spark_agent.app_arch.pyproject import WorkspacePyproject
from app_spark_agent.app_arch.python import build_server_args
from app_spark_agent.app_arch.stacks import AppStack
from app_spark_agent.app_supervisor.process import ProcessSpec
from app_spark_agent.app_supervisor.project_env import project_python, project_venv, strip_agent_environ
from app_spark_agent.app_supervisor.types import APP_PORT_ENV


def build_app_spec(
    workspace: Path,
    port: int,
    *,
    stack: AppStack | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> ProcessSpec:
    """Describe the server child that serves the workspace application."""
    resolved = WorkspacePyproject(workspace).stack if stack is None else stack
    return ProcessSpec(
        argv=(str(project_python(workspace)), *build_server_args(port, stack=resolved)),
        cwd=workspace,
        env=build_child_environ(workspace, port, extra_env=extra_env),
        log_path=Path(settings.APP_LOG_PATH),
    )


def build_child_environ(
    workspace: Path,
    port: int,
    source: Mapping[str, str] | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Copy the parent environment, drop every agent setting, and inject the app port.

    The child runs as if the project's venv were activated. Its interpreter already imports from
    that venv, but a command the application runs by name (`python`, `pip`, a console script)
    goes through PATH, which would otherwise lead into the Agent's venv.

    :param extra_env: Optional add-on credentials (for example MYSQL_*) merged after stripping,
        so they reach the app without ever being stored on disk by the Agent.
    """

    # 整段剥前缀，不是逐个 pop 已知密钥：新增配置忘了登记就会漏进应用，而应用是模型写的代码。
    env = strip_agent_environ(os.environ if source is None else source)

    venv = project_venv(workspace)
    env["VIRTUAL_ENV"] = str(venv)
    # 没有 PATH（或剥完只剩空）时 exec 按 os.defpath 找命令，只写项目 bin 会把系统目录一并丢掉。
    env["PATH"] = os.pathsep.join((str(venv / "bin"), env.get("PATH") or os.defpath))

    # 应用自己不选端口。加在剥离之后，这个 key 本身带前缀。
    env[APP_PORT_ENV] = str(port)
    if extra_env:
        env.update(extra_env)
    return env
