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

"""支持在每次执行命令时动态注入环境变量的本地工作区。"""

from collections.abc import Callable, Mapping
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

type EnvProvider = Callable[[], Mapping[str, str]]


@dataclass(kw_only=True)
class DynamicEnvWorkspace(LocalWorkspace[object]):
    """由 LocalWorkspace 校验目录和访问权限，再包装命令执行入口。

    工作区创建后，环境变量仍可能在同一轮对话中变化，因此只传递回调，不提前取值。
    注入发生在 Shell 的 denied_env_patterns 过滤之后，env_provider 只能返回允许传给命令的变量。
    """

    env_provider: EnvProvider

    def get_workspace(self, ctx: RunContext[object], *, ref: WorkspaceRef | None) -> WorkspaceBackend | None:
        backend = super().get_workspace(ctx, ref=ref)
        if backend is None:
            return None
        return _EnvInjectingWorkspace(Workspace(backend), self.env_provider)


class _EnvInjectingWorkspace(WrapperWorkspace):
    """执行每条命令时读取最新环境变量，覆盖同名静态值，文件读写仍交给原工作区。

    ShellToolset 在 Agent 构造时会复制 env，之后修改原字典不会生效。
    """

    def __init__(self, wrapped: Workspace, env_provider: EnvProvider) -> None:
        super().__init__(wrapped)
        self._env_provider = env_provider

    async def run(
        self,
        command: WorkspaceCommand,
        *,
        shell: bool = False,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 - matches Workspace.run
    ) -> CommandResult:
        command_env = {**(env or {}), **self._env_provider()}
        return await self.wrapped.run(command, shell=shell, env=command_env, timeout=timeout)
