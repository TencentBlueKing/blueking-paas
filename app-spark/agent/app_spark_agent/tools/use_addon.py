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

"""将已申请的增强服务接入当前应用版本。"""

from collections.abc import Awaitable, Callable
from typing import Literal

from pydantic import BaseModel

from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.app_arch.architecture import AppArchitecture
from app_spark_agent.app_arch.files import FileSyncStatus
from app_spark_agent.control_plane import ControlPlaneClient, ControlPlaneError
from app_spark_agent.workspace import DynamicEnvWorkspace


class UseAddonResult(BaseModel):
    """Result of configuring the application to use an add-on."""

    status: Literal["ok", "failed"]
    detail: str


def build_use_addon_tool(
    workspace: DynamicEnvWorkspace, *, control_plane: ControlPlaneClient | None = None
) -> Callable[[AddonKind], Awaitable[UseAddonResult]]:
    """Build the tool that opts the application into a provisioned service."""

    async def use_addon(kind: AddonKind) -> UseAddonResult:
        """Connect the application to a provisioned add-on by updating project metadata and deployment hooks.

        Subsequent shell commands receive cached credentials. The application picks up the change on launch or release.
        """
        name = AddonKind.get_choice_label(kind)
        # Runtime 重建后凭据会丢失，只查询已有实例，避免接入时隐式申请。
        if not workspace.has_addon_env(kind):
            if control_plane is None:
                return UseAddonResult(
                    status="failed", detail="The control plane is not configured in this environment."
                )
            try:
                credentials = await control_plane.get_addon_env(kind)
            except ControlPlaneError as exc:
                detail = exc.detail or "the service is temporarily unavailable"
                return UseAddonResult(status="failed", detail=f"Could not retrieve {name} credentials: {detail}")
            if credentials is None:
                return UseAddonResult(status="failed", detail=f'Call provision_addon(kind="{kind}") first.')
            workspace.set_addon_env(kind, credentials)
            if not workspace.has_addon_env(kind):
                return UseAddonResult(status="failed", detail=f"No connection settings were returned for {name}.")

        try:
            result = AppArchitecture(workspace.path).use_addon(kind)
        except (OSError, ValueError) as exc:
            return UseAddonResult(status="failed", detail=f"Could not configure {name}: {exc}")
        if result.status is FileSyncStatus.FAILED:
            return UseAddonResult(status="failed", detail=result.detail)

        return UseAddonResult(status="ok", detail=f"Application configured to use {name} on next launch or release.")

    return use_addon
