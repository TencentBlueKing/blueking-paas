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

"""enable_mysql tool: provision, mark, inject — never return passwords."""

from http import HTTPStatus
from pathlib import Path

import httpx2

from app_spark_agent.app_arch.addons import workspace_has_mysql
from app_spark_agent.app_supervisor.preview_addons import PreviewAddonEnv
from app_spark_agent.control_plane import ControlPlaneClient
from app_spark_agent.tools.enable_mysql import build_enable_mysql_tool


def _django_workspace(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text('[tool.app-spark]\ntemplate = "django"\n')
    return tmp_path


async def test_enable_mysql_marks_project_injects_env_and_hides_password(tmp_path: Path) -> None:
    workspace = _django_workspace(tmp_path)
    captured: list[httpx2.Request] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        captured.append(request)
        return httpx2.Response(
            HTTPStatus.OK,
            json={
                "kind": "mysql",
                "env": {
                    "MYSQL_HOST": "10.0.0.1",
                    "MYSQL_PORT": "3306",
                    "MYSQL_NAME": "db",
                    "MYSQL_USER": "u",
                    "MYSQL_PASSWORD": "s3cret-password",
                },
            },
        )

    client = ControlPlaneClient(
        base_url="http://api.invalid/c/state/",
        token="t",
        transport=httpx2.MockTransport(respond),
    )
    addon_env = PreviewAddonEnv()
    shell_env: dict[str, str] = {}
    addon_env.attach_shell(shell_env)
    tool = build_enable_mysql_tool(workspace, control_plane=client, preview_addon_env=addon_env)

    try:
        result = await tool()
    finally:
        await client.aclose()

    assert result.status == "ok"
    assert "s3cret-password" not in result.detail
    assert "MYSQL_PASSWORD" not in result.detail
    assert workspace_has_mysql(workspace)
    assert shell_env["MYSQL_PASSWORD"] == "s3cret-password"
    assert captured[0].url.path.endswith("/addons/mysql/")
    assert "preRelease" in (workspace / "app_desc.yaml").read_text()


async def test_empty_mysql_env_does_not_mark_project(tmp_path: Path) -> None:
    workspace = _django_workspace(tmp_path)
    addon_env = PreviewAddonEnv()
    client = ControlPlaneClient(
        base_url="http://api.invalid/c/state/",
        token="t",
        transport=httpx2.MockTransport(lambda _: httpx2.Response(HTTPStatus.OK, json={"kind": "mysql", "env": {}})),
    )
    tool = build_enable_mysql_tool(workspace, control_plane=client, preview_addon_env=addon_env)
    try:
        result = await tool()
    finally:
        await client.aclose()

    assert result.status == "failed"
    assert not workspace_has_mysql(workspace)
    assert not addon_env.as_dict()
    assert not (workspace / "app_desc.yaml").exists()


async def test_failed_marker_write_keeps_shell_database_free(tmp_path: Path) -> None:
    workspace = _django_workspace(tmp_path)
    addon_env = PreviewAddonEnv()
    shell_env: dict[str, str] = {}
    addon_env.attach_shell(shell_env)

    def respond(_request: httpx2.Request) -> httpx2.Response:
        # The workspace changed while the provisioning request was in flight.
        (workspace / "pyproject.toml").unlink()
        return httpx2.Response(HTTPStatus.OK, json={"kind": "mysql", "env": {"MYSQL_HOST": "preview"}})

    client = ControlPlaneClient(
        base_url="http://api.invalid/c/state/", token="t", transport=httpx2.MockTransport(respond)
    )
    tool = build_enable_mysql_tool(workspace, control_plane=client, preview_addon_env=addon_env)
    try:
        result = await tool()
    finally:
        await client.aclose()

    assert result.status == "failed"
    assert "marker" in result.detail
    assert not shell_env
    assert not addon_env.as_dict()


async def test_enable_mysql_rejects_fastapi_workspaces(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.app-spark]\ntemplate = "fastapi"\n')
    tool = build_enable_mysql_tool(tmp_path, control_plane=None, preview_addon_env=PreviewAddonEnv())
    result = await tool()
    assert result.status == "failed"
    assert "FastAPI" in result.detail


async def test_enable_mysql_without_control_plane_fails_clearly(tmp_path: Path) -> None:
    workspace = _django_workspace(tmp_path)
    tool = build_enable_mysql_tool(workspace, control_plane=None, preview_addon_env=PreviewAddonEnv())
    result = await tool()
    assert result.status == "failed"
    assert "control plane" in result.detail.lower()
