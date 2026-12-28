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

"""申请或复用增强服务的预览实例，将凭据缓存在当前 Runtime 的内存中。"""

from collections.abc import Awaitable, Callable
from typing import Literal

from pydantic import BaseModel

from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.app_arch.pyproject import WorkspacePyproject
from app_spark_agent.app_arch.stacks import AppStack
from app_spark_agent.app_supervisor.preview_addons import ADDON_DISPLAY_NAMES
from app_spark_agent.control_plane import ControlPlaneClient, ControlPlaneError
from app_spark_agent.workspace import DynamicEnvWorkspace


class ProvisionAddonResult(BaseModel):
    """provision_addon 交回模型的结构。不含任何连接密码。"""

    status: Literal["ok", "failed"]
    detail: str


def build_provision_addon_tool(
    workspace: DynamicEnvWorkspace,
    *,
    control_plane: ControlPlaneClient | None,
) -> Callable[[AddonKind], Awaitable[ProvisionAddonResult]]:
    """Build the tool that provisions or refreshes a project's preview add-on."""

    async def provision_addon(kind: AddonKind) -> ProvisionAddonResult:
        """Provision or reuse a preview add-on and cache its credentials in memory.

        Leaves project files and the running application unchanged.
        """
        if WorkspacePyproject(workspace.path).stack is AppStack.FASTAPI:
            return ProvisionAddonResult(
                status="failed", detail="This add-on requires Django. The project uses FastAPI."
            )

        if control_plane is None:
            return ProvisionAddonResult(
                status="failed", detail="The control plane is not configured in this environment."
            )

        try:
            env = await control_plane.ensure_addon(kind)
        except ControlPlaneError as exc:
            detail = exc.detail or "the service is temporarily unavailable"
            return ProvisionAddonResult(status="failed", detail=f"Could not provision {kind}: {detail}")

        workspace.set_addon_env(kind, env)
        if not workspace.has_addon_env(kind):
            return ProvisionAddonResult(status="failed", detail=f"No connection settings were returned for {kind}.")

        name = ADDON_DISPLAY_NAMES.get(kind, kind)
        return ProvisionAddonResult(status="ok", detail=f"{name} has been provisioned for the preview environment.")

    return provision_addon
