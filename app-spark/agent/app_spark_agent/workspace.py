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

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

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

from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.app_arch.pyproject import WorkspacePyproject
from app_spark_agent.app_arch.stacks import resolve_workspace_stack
from app_spark_agent.app_supervisor.preview_addons import filter_addon_env, get_preview_addons


@dataclass(kw_only=True)
class DynamicEnvWorkspace(LocalWorkspace[object]):
    """在一个 Runtime 内按服务保存连接变量，执行命令时按当前版本声明注入。

    LocalWorkspace 负责校验目录和访问权限。动态变量在 Shell 过滤静态环境之后注入，
    因此只保留服务允许的连接字段，并避免在工作区的 repr 中暴露凭据。
    """

    _addon_env: dict[AddonKind, dict[str, str]] = field(default_factory=dict, init=False, repr=False, compare=False)

    @property
    def path(self) -> Path:
        """Return the directory pinned by LocalWorkspace."""
        return Path(self.working_dir)

    def set_addon_env(self, kind: AddonKind, env: Mapping[str, str]) -> None:
        """Replace only this add-on's variables, dropping stale fields."""
        if values := filter_addon_env(kind, env):
            self._addon_env[kind] = values
        else:
            self._addon_env.pop(kind, None)

    def has_addon_env(self, kind: AddonKind) -> bool:
        """Whether this workspace has cached connection variables for kind."""
        return kind in self._addon_env

    def get_command_env(self) -> dict[str, str]:
        """Select the variables declared by the current version for a single command."""
        if not self._addon_env:
            return {}
        project = WorkspacePyproject(self.path)
        stack = resolve_workspace_stack(self.path, pyproject=project)
        env: dict[str, str] = {}
        for kind in get_preview_addons(project, stack):
            env.update(self._addon_env.get(kind, {}))
        return env

    def get_workspace(self, ctx: RunContext[object], *, ref: WorkspaceRef | None) -> WorkspaceBackend | None:
        backend = super().get_workspace(ctx, ref=ref)
        if backend is None:
            return None
        return _EnvInjectingWorkspace(Workspace(backend), self)


class _EnvInjectingWorkspace(WrapperWorkspace):
    """执行每条命令时读取最新环境变量，覆盖同名静态值，文件读写仍交给原工作区。

    ShellToolset 在 Agent 构造时会复制 env，之后修改原字典不会生效。
    """

    def __init__(self, wrapped: Workspace, workspace: DynamicEnvWorkspace) -> None:
        super().__init__(wrapped)
        self._workspace = workspace

    async def run(
        self,
        command: WorkspaceCommand,
        *,
        shell: bool = False,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 - matches Workspace.run
    ) -> CommandResult:
        command_env = {**(env or {}), **self._workspace.get_command_env()}
        return await self.wrapped.run(command, shell=shell, env=command_env, timeout=timeout)
