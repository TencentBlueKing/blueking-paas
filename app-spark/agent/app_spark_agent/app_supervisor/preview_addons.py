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

"""Keep preview credentials in memory and apply them when each workspace command starts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from pydantic_ai import RunContext
from pydantic_ai.capabilities import LocalWorkspace
from pydantic_ai.workspaces import (
    CommandResult,
    Workspace,
    WorkspaceBackend,
    WorkspaceCommand,
    WorkspaceRef,
    WrapperWorkspace,
)

from app_spark_agent.app_supervisor.project_env import MYSQL_CONNECTION_KEYS


class PreviewAddonEnv:
    """Mutable bag of add-on environment variables for one Runtime."""

    def __init__(self) -> None:
        self._values: dict[str, str] = {}

    def replace(self, values: Mapping[str, str]) -> None:
        """Replace the credentials for subsequent commands, dropping stale keys."""

        # 工作区注入发生在 Shell 的 denied_env_patterns 过滤之后，只允许预览库连接字段。
        self._values = {key: value for key, value in values.items() if key in MYSQL_CONNECTION_KEYS}

    def as_dict(self) -> dict[str, str]:
        """Return a copy of the cached credentials."""

        return dict(self._values)


@dataclass(kw_only=True)
class PreviewWorkspace(LocalWorkspace[object]):
    """为 Agent 创建支持动态注入增强服务环境变量的本地工作区。

    由 LocalWorkspace 完成目录和访问权限校验，再用 _AddonEnvWorkspace 包装执行命令的入口。
    这里只传递共享的 addon_env，因为工作区创建后，模型仍可能在同一轮对话中开通 MySQL。
    """

    addon_env: PreviewAddonEnv

    def get_workspace(self, ctx: RunContext[object], *, ref: WorkspaceRef | None) -> WorkspaceBackend | None:
        backend = super().get_workspace(ctx, ref=ref)
        if backend is None:
            return None
        return _AddonEnvWorkspace(Workspace(backend), self.addon_env)


class _AddonEnvWorkspace(WrapperWorkspace):
    """每次执行 Shell 命令前，将最新的增强服务连接信息合并到本次命令的环境变量中。

    ShellToolset 在 Agent 构造时会复制 env，之后修改原字典不会生效，因此要在 run 时读取。
    文件读写等其他操作仍由原工作区处理。
    """

    def __init__(self, wrapped: Workspace, addon_env: PreviewAddonEnv) -> None:
        super().__init__(wrapped)
        self._addon_env = addon_env

    async def run(
        self,
        command: WorkspaceCommand,
        *,
        shell: bool = False,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 - matches Workspace.run
    ) -> CommandResult:
        command_env = {**(env or {}), **self._addon_env.as_dict()}
        return await self.wrapped.run(command, shell=shell, env=command_env, timeout=timeout)
