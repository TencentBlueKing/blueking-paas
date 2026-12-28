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

"""Only explicit add-on usage changes project files and deployment hooks."""

import tomllib
from pathlib import Path

import httpx2
import pytest

from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.app_arch.architecture import AppArchitecture
from app_spark_agent.app_arch.pyproject import WorkspacePyproject
from app_spark_agent.control_plane import ControlPlaneClient
from app_spark_agent.tools.use_addon import build_use_addon_tool
from app_spark_agent.workspace import DynamicEnvWorkspace


def _snapshot(workspace: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in workspace.rglob("*") if p.is_file()}


@pytest.mark.parametrize(
    ("status", "payload", "needs_provision"),
    [
        (404, {"code": "ADDON_NOT_PROVISIONED"}, True),
        (404, {"code": "CONVERSATION_NOT_FOUND"}, False),
        (502, {"code": "ADDON_UNAVAILABLE"}, False),
        (200, {"kind": "mysql", "env": {"UNRELATED": "private-value"}}, False),
        (200, {"kind": "mysql", "env": {}}, False),
    ],
)
async def test_lookup_failure_leaves_project_untouched(
    tmp_path: Path, status: int, payload: dict[str, object], needs_provision: bool
) -> None:
    AppArchitecture(tmp_path).init_project("demo")
    original = _snapshot(tmp_path)
    workspace = DynamicEnvWorkspace(tmp_path)

    def respond(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "GET"
        return httpx2.Response(status, json=payload)

    client = ControlPlaneClient(
        base_url="http://api.invalid/c/", token="test", transport=httpx2.MockTransport(respond)
    )
    try:
        result = await build_use_addon_tool(workspace, control_plane=client)(AddonKind.MYSQL)
    finally:
        await client.aclose()
    assert result.status == "failed"
    assert ('provision_addon(kind="mysql")' in result.detail) is needs_provision
    assert "private-value" not in result.detail
    assert not workspace.has_addon_env(AddonKind.MYSQL)
    assert _snapshot(tmp_path) == original


async def test_use_addon_preserves_edits_during_credential_lookup(tmp_path: Path) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text('[project]\ndependencies = ["django"]\n')
    edited = '[project]\ndependencies = ["django", "httpx"]\n[tool.app-spark]\ntemplate = "django"\n'

    def respond(request: httpx2.Request) -> httpx2.Response:
        assert request.method == "GET"
        path.write_text(edited)
        return httpx2.Response(200, json={"kind": "mysql", "env": {"MYSQL_HOST": "preview"}})

    client = ControlPlaneClient(
        base_url="http://api.invalid/c/", token="test", transport=httpx2.MockTransport(respond)
    )
    try:
        result = await build_use_addon_tool(DynamicEnvWorkspace(tmp_path), control_plane=client)(AddonKind.MYSQL)
    finally:
        await client.aclose()

    assert result.status == "ok"
    expected = tomllib.loads(edited)
    expected["tool"]["app-spark"]["addons"] = ["mysql"]
    assert tomllib.loads(path.read_text()) == expected
    assert "preRelease" in (tmp_path / "app_desc.yaml").read_text()


async def test_use_addon_only_updates_metadata_and_hooks_and_can_repair_after_cold_start(tmp_path: Path) -> None:
    AppArchitecture(tmp_path).init_project("demo")
    (tmp_path / "models.py").write_text("# Existing models")
    original = _snapshot(tmp_path)
    workspace = DynamicEnvWorkspace(tmp_path)
    workspace.set_addon_env(AddonKind.MYSQL, {"MYSQL_PASSWORD": "private-value"})
    tool = build_use_addon_tool(workspace)
    result = await tool(AddonKind.MYSQL)
    assert result.status == "ok"
    assert "MySQL" in result.detail
    assert "private-value" not in result.detail
    assert WorkspacePyproject(tmp_path).addons == {"mysql"}
    assert workspace.get_command_env() == {"MYSQL_PASSWORD": "private-value"}
    desc = tmp_path / "app_desc.yaml"
    assert "preRelease" in desc.read_text()
    assert "python manage.py migrate --noinput" in desc.read_text()
    updated = _snapshot(tmp_path)
    assert {p.name for p in original if original[p] != updated[p]} == {"pyproject.toml", "app_desc.yaml"}
    assert all(b"private-value" not in content for content in updated.values())

    desc.unlink()
    cold_workspace = DynamicEnvWorkspace(tmp_path)
    requests: list[str] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append(request.method)
        return httpx2.Response(200, json={"kind": "mysql", "env": {"MYSQL_HOST": "restored"}})

    client = ControlPlaneClient(
        base_url="http://api.invalid/c/", token="test", transport=httpx2.MockTransport(respond)
    )
    cold_tool = build_use_addon_tool(cold_workspace, control_plane=client)
    try:
        assert (await cold_tool(AddonKind.MYSQL)).status == "ok"
        assert (await cold_tool(AddonKind.MYSQL)).status == "ok"
    finally:
        await client.aclose()
    assert requests == ["GET"]
    assert cold_workspace.get_command_env() == {"MYSQL_HOST": "restored"}
    assert _snapshot(tmp_path) == updated


@pytest.mark.parametrize(
    ("project", "reason"),
    [
        (None, "init_project"),
        ('[tool.app-spark]\ntemplate = "fastapi"\naddons = ["mysql"]', "Django"),
        ('[tool.app-spark]\naddons = ["mysql"', "not valid TOML"),
        ('[tool.app-spark]\naddons = "mysql"', "array of strings"),
    ],
)
async def test_use_addon_rejects_invalid_project_without_changes(
    tmp_path: Path, project: str | None, reason: str
) -> None:
    path = tmp_path / "pyproject.toml"
    if project is not None:
        path.write_text(project)
    workspace = DynamicEnvWorkspace(tmp_path)
    workspace.set_addon_env(AddonKind.MYSQL, {"MYSQL_HOST": "preview"})
    result = await build_use_addon_tool(workspace)(AddonKind.MYSQL)
    assert result.status == "failed"
    assert reason in result.detail
    assert (path.read_text() if path.exists() else None) == project
    assert not (tmp_path / "app_desc.yaml").exists()
    assert workspace.get_command_env() == {}


async def test_hook_write_failure_does_not_activate_mysql(tmp_path: Path) -> None:
    path = tmp_path / "pyproject.toml"
    original = '[tool.app-spark]\ntemplate = "django"\n'
    path.write_text(original)
    (tmp_path / "app_desc.yaml").mkdir()
    workspace = DynamicEnvWorkspace(tmp_path)
    workspace.set_addon_env(AddonKind.MYSQL, {"MYSQL_HOST": "preview"})
    result = await build_use_addon_tool(workspace)(AddonKind.MYSQL)
    assert result.status == "failed"
    assert path.read_text() == original
    assert workspace.has_addon_env(AddonKind.MYSQL)
    assert workspace.get_command_env() == {}
