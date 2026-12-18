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

"""Workspace [tool.app-spark].addons marker."""

import tomllib
from pathlib import Path

import pytest

from app_spark_agent.app_arch.addons import mark_mysql_enabled, read_workspace_addons, workspace_has_mysql
from app_spark_agent.app_arch.app_desc import render_app_desc, sync_app_desc
from app_spark_agent.app_arch.stacks import AppStack


def test_mark_mysql_enabled_inserts_addons_and_is_idempotent(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.app-spark]\ntemplate = "django"\n')

    assert mark_mysql_enabled(tmp_path) is True
    assert workspace_has_mysql(tmp_path)
    assert read_workspace_addons(tmp_path) == frozenset({"mysql"})
    text = (tmp_path / "pyproject.toml").read_text()
    assert 'addons = ["mysql"]' in text
    assert 'template = "django"' in text

    assert mark_mysql_enabled(tmp_path) is False
    assert text == (tmp_path / "pyproject.toml").read_text()


def test_mark_mysql_enabled_extends_an_existing_addons_list(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.app-spark]\ntemplate = "django"\naddons = ["redis"]\n')

    assert mark_mysql_enabled(tmp_path) is True
    assert read_workspace_addons(tmp_path) == frozenset({"mysql", "redis"})


def test_mark_mysql_enabled_ignores_addons_in_other_tables(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.other]\naddons = ["redis"]\n\n[tool.app-spark]\ntemplate = "django"\n'
    )

    assert mark_mysql_enabled(tmp_path) is True
    text = (tmp_path / "pyproject.toml").read_text()
    assert read_workspace_addons(tmp_path) == frozenset({"mysql"})
    # Other table must stay untouched.
    assert '[tool.other]\naddons = ["redis"]' in text


def test_mark_mysql_enabled_preserves_trailing_comment_on_addons(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.app-spark]\ntemplate = "django"\naddons = ["redis"] # keep redis\n'
    )

    assert mark_mysql_enabled(tmp_path) is True
    assert read_workspace_addons(tmp_path) == frozenset({"mysql", "redis"})
    text = (tmp_path / "pyproject.toml").read_text()
    assert text.count("addons") == 1
    assert "keep redis" in text


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("[tool.app-spark]\naddons = [\n", "not valid TOML"),
        ('tool = "invalid"\n', "must be a TOML table"),
        ('[tool]\napp-spark = "invalid"\n', "must be a TOML table"),
        ('[tool.app-spark]\naddons = "redis"\n', "array of strings"),
        ('[tool.app-spark]\naddons = ["mysql", 1]\n', "array of strings"),
    ],
)
def test_mark_mysql_enabled_leaves_invalid_config_untouched(tmp_path: Path, text: str, error: str) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text(text)

    with pytest.raises(ValueError, match=error):
        mark_mysql_enabled(tmp_path)
    assert path.read_text() == text


def test_sync_app_desc_writes_prerelease_only_when_mysql_is_marked(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.app-spark]\ntemplate = "django"\n')
    sync_app_desc(tmp_path, stack=AppStack.DJANGO)
    assert "preRelease" not in (tmp_path / "app_desc.yaml").read_text()

    mark_mysql_enabled(tmp_path)
    sync_app_desc(tmp_path, stack=AppStack.DJANGO)
    assert (tmp_path / "app_desc.yaml").read_text() == render_app_desc(stack=AppStack.DJANGO, mysql_enabled=True)


@pytest.mark.parametrize("extra", ["", '\n[tool.other]\naddons = ["redis"]\n'])
def test_mark_mysql_enabled_creates_missing_app_spark_section(tmp_path: Path, extra: str) -> None:
    path = tmp_path / "pyproject.toml"
    original = '[project]\nname = "legacy"\ndependencies = ["django"]\n' + extra
    path.write_text(original)

    assert mark_mysql_enabled(tmp_path) is True
    expected = tomllib.loads(original)
    expected.setdefault("tool", {})["app-spark"] = {"addons": ["mysql"]}
    assert tomllib.loads(path.read_text()) == expected
    assert workspace_has_mysql(tmp_path)
    assert mark_mysql_enabled(tmp_path) is False
