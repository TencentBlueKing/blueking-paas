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

"""模型侧的 enable_mysql：开通预览 MySQL，写入仓库标记，不把密码交回模型。"""

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app_spark_agent.app_arch.addons import MYSQL_ADDON, mark_mysql_enabled, workspace_has_mysql
from app_spark_agent.app_arch.architecture import AppArchitecture
from app_spark_agent.app_arch.files import FileSyncStatus
from app_spark_agent.app_arch.stacks import AppStack, resolve_workspace_stack
from app_spark_agent.app_supervisor.preview_addons import PreviewAddonEnv
from app_spark_agent.control_plane import ControlPlaneClient, ControlPlaneError

SUCCESS_DETAIL = (
    "MySQL is ready for this project. Connection details are injected on the next launch_app "
    "(and into the shell). Define models, run makemigrations --noinput, then call launch_app again."
)

FASTAPI_DETAIL = "MySQL is only supported for Django projects. This workspace uses FastAPI."

NO_CONTROL_PLANE_DETAIL = "MySQL cannot be enabled here: the control plane is not configured in this environment."

NO_PROJECT_DETAIL = "Create the Django project with init_project before enabling MySQL."


class EnableMysqlResult(BaseModel):
    """enable_mysql 交回模型的结构。不含任何连接密码。"""

    status: Literal["ok", "failed"]
    detail: str = ""


def build_enable_mysql_tool(
    workspace: Path,
    *,
    control_plane: ControlPlaneClient | None,
    preview_addon_env: PreviewAddonEnv,
) -> Callable[[], Awaitable[EnableMysqlResult]]:
    """Return the enable_mysql tool bound to workspace and the control plane client.

    Name and docstring are what the model sees.
    """

    async def enable_mysql() -> EnableMysqlResult:
        """Provision preview MySQL when the app needs data that survives requests and restarts.

        Call this before defining Django models that must persist. It is a no-op if MySQL is
        already enabled. Takes no arguments and never returns passwords or connection strings —
        credentials are injected automatically on the next launch_app.
        """
        return await _enable_mysql(
            workspace,
            control_plane=control_plane,
            preview_addon_env=preview_addon_env,
        )

    return enable_mysql


async def _enable_mysql(
    workspace: Path,
    *,
    control_plane: ControlPlaneClient | None,
    preview_addon_env: PreviewAddonEnv,
) -> EnableMysqlResult:
    if not (workspace / "pyproject.toml").is_file():
        return EnableMysqlResult(status="failed", detail=NO_PROJECT_DETAIL)

    stack = resolve_workspace_stack(workspace)
    if stack is AppStack.FASTAPI:
        return EnableMysqlResult(status="failed", detail=FASTAPI_DETAIL)

    if control_plane is None:
        return EnableMysqlResult(status="failed", detail=NO_CONTROL_PLANE_DETAIL)

    already = workspace_has_mysql(workspace)
    try:
        env = await control_plane.ensure_addon(MYSQL_ADDON)
    except ControlPlaneError as exc:
        detail = exc.detail or "the MySQL service is temporarily unavailable"
        return EnableMysqlResult(status="failed", detail=f"Could not enable MySQL: {detail}")

    try:
        mark_mysql_enabled(workspace)
    except (OSError, ValueError) as exc:
        return EnableMysqlResult(
            status="failed", detail=f"MySQL was provisioned but the project marker could not be written: {exc}"
        )

    # Only expose MySQL to Shell once the marker is saved, so makemigrations sees the same DB as launch.
    preview_addon_env.replace(env)

    # Refresh app_desc.yaml so preRelease migrate is present before the next launch / publish.
    sync_result = AppArchitecture(workspace).sync(stack=stack)
    if sync_result.status is FileSyncStatus.FAILED:
        return EnableMysqlResult(
            status="failed",
            detail=(
                f"MySQL is marked enabled, but platform config sync failed ({sync_result.errcode}): "
                f"{sync_result.detail}"
            ),
        )

    detail = (
        SUCCESS_DETAIL
        if not already
        else (
            "MySQL was already enabled for this project. Connection details were refreshed; "
            "call launch_app to apply them to the running app."
        )
    )
    return EnableMysqlResult(status="ok", detail=detail)
