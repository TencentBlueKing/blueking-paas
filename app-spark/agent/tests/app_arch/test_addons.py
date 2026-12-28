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

from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.app_arch.app_desc import render_app_desc, sync_app_desc
from app_spark_agent.app_arch.pyproject import WorkspacePyproject
from app_spark_agent.app_arch.stacks import AppStack


def _declare_mysql(workspace: Path) -> bool:
    project = WorkspacePyproject(workspace)
    changed = project.add_addon(AddonKind.MYSQL)
    project.save()
    return changed


@pytest.mark.parametrize(
    "text",
    [
        '[project]\nname = "demo"',
        '[tool.app-spark]\ntemplate = "django"',
        'tool = "invalid"',
        "[tool]\napp-spark = []",
        '[tool.app-spark]\naddons = "mysql"',
        "[tool.app-spark.addons]\nmysql = true",
    ],
)
def test_addons_ignore_missing_or_invalid_values(tmp_path: Path, text: str) -> None:
    (tmp_path / "pyproject.toml").write_text(text)
    assert WorkspacePyproject(tmp_path).addons == frozenset()


def test_addons_normalize_nonempty_strings(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.app-spark]\naddons = [" MySQL ", "mysql", 1, " ", "REDIS"]')
    assert WorkspacePyproject(tmp_path).addons == frozenset({"mysql", "redis"})


def test_addon_declaration_inserts_addons_and_is_idempotent(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.app-spark]\ntemplate = "django"\n')

    assert _declare_mysql(tmp_path) is True
    assert WorkspacePyproject(tmp_path).addons == frozenset({"mysql"})
    text = (tmp_path / "pyproject.toml").read_text()
    assert 'addons = ["mysql"]' in text
    assert 'template = "django"' in text

    assert _declare_mysql(tmp_path) is False
    assert text == (tmp_path / "pyproject.toml").read_text()


def test_addon_declaration_extends_an_existing_addons_list(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.app-spark]\ntemplate = "django"\naddons = ["redis"]\n')

    assert _declare_mysql(tmp_path) is True
    assert WorkspacePyproject(tmp_path).addons == frozenset({"mysql", "redis"})


def test_addon_declaration_ignores_addons_in_other_tables(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.other]\naddons = ["redis"]\n\n[tool.app-spark]\ntemplate = "django"\n'
    )

    assert _declare_mysql(tmp_path) is True
    text = (tmp_path / "pyproject.toml").read_text()
    assert WorkspacePyproject(tmp_path).addons == frozenset({"mysql"})
    # Other table must stay untouched.
    assert '[tool.other]\naddons = ["redis"]' in text


def test_addon_declaration_preserves_trailing_comment_on_addons(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.app-spark]\ntemplate = "django"\naddons = ["redis"] # keep redis\n'
    )

    assert _declare_mysql(tmp_path) is True
    assert WorkspacePyproject(tmp_path).addons == frozenset({"mysql", "redis"})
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
def test_addon_declaration_leaves_invalid_config_untouched(tmp_path: Path, text: str, error: str) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text(text)

    with pytest.raises(ValueError, match=error):
        _declare_mysql(tmp_path)
    assert path.read_text() == text


def test_sync_app_desc_writes_prerelease_only_when_mysql_is_marked(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[tool.app-spark]\ntemplate = "django"\n')
    sync_app_desc(tmp_path, stack=AppStack.DJANGO)
    assert "preRelease" not in (tmp_path / "app_desc.yaml").read_text()

    _declare_mysql(tmp_path)
    sync_app_desc(tmp_path, stack=AppStack.DJANGO)
    assert (tmp_path / "app_desc.yaml").read_text() == render_app_desc(stack=AppStack.DJANGO, mysql_enabled=True)


@pytest.mark.parametrize("extra", ["", '\n[tool.other]\naddons = ["redis"]\n'])
def test_addon_declaration_creates_missing_app_spark_section(tmp_path: Path, extra: str) -> None:
    path = tmp_path / "pyproject.toml"
    original = '[project]\nname = "legacy"\ndependencies = ["django"]\n' + extra
    path.write_text(original)

    assert _declare_mysql(tmp_path) is True
    expected = tomllib.loads(original)
    expected.setdefault("tool", {})["app-spark"] = {"addons": ["mysql"]}
    assert tomllib.loads(path.read_text()) == expected
    assert _declare_mysql(tmp_path) is False
