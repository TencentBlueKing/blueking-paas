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

"""Per-workspace add-on environment for command execution."""

from pathlib import Path
from typing import cast

import pytest

from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.app_supervisor.project_env import ADDON_CONNECTION_KEYS
from app_spark_agent.workspace import DynamicEnvWorkspace


def test_addon_env_replaces_one_service_and_tracks_version_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redis = cast(AddonKind, "redis")
    monkeypatch.setitem(ADDON_CONNECTION_KEYS, redis, frozenset({"REDIS_HOST"}))
    project = tmp_path / "pyproject.toml"
    workspace = DynamicEnvWorkspace(tmp_path)
    workspace.set_addon_env(redis, {"REDIS_HOST": "redis"})
    workspace.set_addon_env(AddonKind.MYSQL, {"MYSQL_HOST": "old", "MYSQL_PASSWORD": "old"})
    workspace.set_addon_env(AddonKind.MYSQL, {"GCS_MYSQL_HOST": "new", "REDIS_HOST": "wrong"})

    assert not workspace.get_command_env()
    project.write_text('[tool.app-spark]\naddons = ["mysql", "redis"]\n')
    assert workspace.get_command_env() == {"GCS_MYSQL_HOST": "new", "REDIS_HOST": "redis"}
    project.write_text('[tool.app-spark]\naddons = ["redis"]\n')
    assert workspace.get_command_env() == {"REDIS_HOST": "redis"}
    workspace.set_addon_env(redis, {})
    assert not workspace.has_addon_env(redis)
    assert not workspace.get_command_env()
    assert workspace.has_addon_env(AddonKind.MYSQL)


def test_command_env_is_private_to_the_workspace_and_copied_per_command(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.app-spark]\naddons = ["mysql"]\n')
    workspace = DynamicEnvWorkspace(tmp_path)
    credentials = {"MYSQL_PASSWORD": "test-secret", "APP_SPARK_AGENT_RUNTIME_TOKEN": "blocked"}
    workspace.set_addon_env(AddonKind.MYSQL, credentials)
    credentials.clear()

    assert "test-secret" not in repr(workspace)
    assert not DynamicEnvWorkspace(tmp_path).get_command_env()
    env = workspace.get_command_env()
    assert env == {"MYSQL_PASSWORD": "test-secret"}
    env.clear()
    assert workspace.get_command_env() == {"MYSQL_PASSWORD": "test-secret"}
