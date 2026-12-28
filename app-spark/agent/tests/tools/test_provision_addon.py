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

"""Provisioning caches credentials without opting the workspace into the service."""

from http import HTTPStatus
from pathlib import Path

import httpx2

from app_spark_agent import settings
from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.app_arch.pyproject import WorkspacePyproject
from app_spark_agent.control_plane import ControlPlaneClient
from app_spark_agent.tools.provision_addon import build_provision_addon_tool
from app_spark_agent.workspace import DynamicEnvWorkspace


def _django_workspace(tmp_path: Path) -> Path:
    (tmp_path / "pyproject.toml").write_text('[tool.app-spark]\ntemplate = "django"\n')
    return tmp_path


def test_mysql_instructions_describe_setup_without_prescribing_model_changes_or_tests() -> None:
    database = settings.build_instructions().split("### Database", 1)[1].split("###", 1)[0]
    assert '`provision_addon(kind="mysql")`' in database
    assert '`use_addon(kind="mysql")`' in database
    assert "`launch_app`" in database
    assert "cannot create additional databases" in " ".join(database.split())
    assert "SQLite" in database
    assert "makemigrations" not in database
    assert "manage.py test" not in database
    assert "TestCase" not in database


async def test_provision_addon_caches_credentials_without_exposing_them(tmp_path: Path) -> None:
    workspace = _django_workspace(tmp_path)
    (workspace / "models.py").write_text("# Existing application code\n")
    (workspace / "app_desc.yaml").write_text("# Do not refresh this file during provisioning")
    original = {p.name: p.read_bytes() for p in workspace.iterdir()}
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
        base_url="http://api.invalid/c/",
        token="t",
        transport=httpx2.MockTransport(respond),
    )
    command_workspace = DynamicEnvWorkspace(tmp_path)
    tool = build_provision_addon_tool(command_workspace, control_plane=client)

    try:
        result = await tool(AddonKind.MYSQL)
        refreshed = await tool(AddonKind.MYSQL)
    finally:
        await client.aclose()

    for response in (result, refreshed):
        assert response.status == "ok"
        assert "s3cret-password" not in response.detail
        assert "MYSQL_PASSWORD" not in response.detail
        assert "cached" in response.detail
        assert "launch_app" not in response.detail
    assert "mysql" not in WorkspacePyproject(workspace).addons
    assert {p.name: p.read_bytes() for p in workspace.iterdir()} == original
    assert command_workspace.has_addon_env(AddonKind.MYSQL)
    assert command_workspace.get_command_env() == {}
    assert [request.url.path for request in captured] == ["/c/addons/mysql/"] * 2


async def test_empty_mysql_env_does_not_mark_project(tmp_path: Path) -> None:
    workspace = _django_workspace(tmp_path)
    command_workspace = DynamicEnvWorkspace(tmp_path)
    client = ControlPlaneClient(
        base_url="http://api.invalid/c/",
        token="t",
        transport=httpx2.MockTransport(lambda _: httpx2.Response(HTTPStatus.OK, json={"kind": "mysql", "env": {}})),
    )
    tool = build_provision_addon_tool(command_workspace, control_plane=client)
    try:
        result = await tool(AddonKind.MYSQL)
    finally:
        await client.aclose()

    assert result.status == "failed"
    assert "mysql" not in WorkspacePyproject(workspace).addons
    assert not command_workspace.has_addon_env(AddonKind.MYSQL)
    assert not (workspace / "app_desc.yaml").exists()


async def test_provisioning_does_not_require_or_create_application_files(tmp_path: Path) -> None:
    command_workspace = DynamicEnvWorkspace(tmp_path)
    client = ControlPlaneClient(
        base_url="http://api.invalid/c/",
        token="t",
        transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json={"env": {"MYSQL_HOST": "preview"}})),
    )
    try:
        result = await build_provision_addon_tool(command_workspace, control_plane=client)(AddonKind.MYSQL)
    finally:
        await client.aclose()

    assert result.status == "ok"
    assert command_workspace.has_addon_env(AddonKind.MYSQL)
    assert command_workspace.get_command_env() == {}
    assert not (tmp_path / "pyproject.toml").exists()
    assert not (tmp_path / "app_desc.yaml").exists()


async def test_provision_addon_rejects_fastapi_workspaces(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.app-spark]\ntemplate = "fastapi"\n')
    tool = build_provision_addon_tool(DynamicEnvWorkspace(tmp_path), control_plane=None)
    result = await tool(AddonKind.MYSQL)
    assert result.status == "failed"
    assert "FastAPI" in result.detail


async def test_provision_addon_without_control_plane_fails_clearly(tmp_path: Path) -> None:
    workspace = _django_workspace(tmp_path)
    tool = build_provision_addon_tool(DynamicEnvWorkspace(workspace), control_plane=None)
    result = await tool(AddonKind.MYSQL)
    assert result.status == "failed"
    assert "control plane" in result.detail.lower()
