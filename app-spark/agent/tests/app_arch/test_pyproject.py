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

"""Read, update and roll back workspace project metadata."""

from pathlib import Path

import pytest

from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.app_arch.app_desc import render_app_desc
from app_spark_agent.app_arch.architecture import AppArchitecture
from app_spark_agent.app_arch.pyproject import WorkspacePyproject
from app_spark_agent.app_arch.stacks import AppStack


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            '[project]\ndependencies = ["fastapi"]\n[tool.app-spark]\ntemplate = " Django "',
            AppStack.DJANGO,
            id="declared-django",
        ),
        pytest.param(
            '[project]\ndependencies = ["django"]\n[tool.app-spark]\ntemplate = "fastapi"',
            AppStack.FASTAPI,
            id="declared-fastapi",
        ),
        pytest.param(
            '[project]\ndependencies = ["FastAPI[standard]>=0.143.0"]', AppStack.FASTAPI, id="legacy-fastapi"
        ),
        pytest.param(
            '[project]\ndependencies = ["fastapi"]\n[tool.app-spark]\ntemplate = "unknown"',
            AppStack.FASTAPI,
            id="unrecognized-template",
        ),
        pytest.param('[project]\ndependencies = ["django", "fastapi"]', AppStack.FASTAPI, id="both-dependencies"),
        pytest.param('[project]\ndependencies = ["fastapi-utils"]', AppStack.DJANGO, id="unrelated-dependency"),
    ],
)
def test_stack_uses_project_metadata(tmp_path: Path, source: str, expected: AppStack) -> None:
    project = WorkspacePyproject(tmp_path)
    project.path.write_text(source)
    (tmp_path / "manage.py").touch()
    assert project.exists()
    assert project.stack is expected


def test_edits_share_one_document_until_saved_and_can_be_rolled_back(tmp_path: Path) -> None:
    original = (
        b'[project]\r\nname = "demo" # root\r\n'
        b'dependencies = ["Django>=6.0", "uvicorn[standard]==0.54.0"]\r\n'
        b'[tool.app-spark]\r\ntemplate = " Django "\r\naddons = [" REDIS "] # keep\r\n'
        b'[tool.other]\r\nname = "demo"\r\n'
    )
    project = WorkspacePyproject(tmp_path)
    project.path.write_bytes(original)
    assert project.template == "django"
    assert project.dependency_names == {"django", "uvicorn"}
    assert project.addons == {"redis"}

    project.name = "renamed"
    assert project.add_addon(AddonKind.MYSQL)
    assert not project.add_addon(AddonKind.MYSQL)
    assert project.addons == {"redis", "mysql"}
    assert project.path.read_bytes() == original

    project.save()
    updated = WorkspacePyproject(tmp_path)
    assert updated.name == "renamed"
    assert updated.addons == {"redis", "mysql"}
    assert 'name = "renamed" # root' in updated.text
    assert '[" REDIS ", "mysql"] # keep' in updated.text
    assert '[tool.other]\r\nname = "demo"' in updated.text

    project.restore()
    project.restore()
    assert project.path.read_bytes() == original
    assert project.name == "demo"
    assert project.addons == {"redis"}


@pytest.mark.parametrize(("source", "error"), [(b"invalid = [", "not valid TOML"), (b"\xff", "utf-8")])
def test_broken_metadata_allows_detection_but_refuses_edits(tmp_path: Path, source: bytes, error: str) -> None:
    project = WorkspacePyproject(tmp_path)
    project.path.write_bytes(source)
    (tmp_path / "main.py").touch()
    assert project.exists()
    assert project.stack is AppStack.DJANGO
    assert project.template is None
    assert not project.dependency_names
    assert not project.addons
    with pytest.raises(ValueError, match=error):
        project.add_addon(AddonKind.MYSQL)
    assert project.path.read_bytes() == source


def test_missing_project_does_not_create_a_file(tmp_path: Path) -> None:
    project = WorkspacePyproject(tmp_path)
    (tmp_path / "main.py").touch()
    assert not project.exists()
    assert project.stack is AppStack.DJANGO
    assert not project.addons
    with pytest.raises(FileNotFoundError):
        project.add_addon(AddonKind.MYSQL)
    project.restore()
    assert not project.path.exists()


def test_exists_requires_a_file(tmp_path: Path) -> None:
    project = WorkspacePyproject(tmp_path)
    project.path.mkdir()
    assert not project.exists()


def test_architecture_reads_once_per_sync_and_picks_up_external_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "pyproject.toml"
    desc = tmp_path / "app_desc.yaml"
    architecture = AppArchitecture(tmp_path)
    read_bytes = Path.read_bytes
    reads = 0

    def count_reads(file: Path) -> bytes:
        nonlocal reads
        if file == path:
            reads += 1
        return read_bytes(file)

    monkeypatch.setattr(Path, "read_bytes", count_reads)
    path.write_text('[project]\ndependencies = ["django"]\n[tool.app-spark]\naddons = ["mysql"]\n')
    architecture.sync()
    assert reads == 1
    assert desc.read_text() == render_app_desc(stack=AppStack.DJANGO, mysql_enabled=True)

    path.write_text('[tool.app-spark]\ntemplate = "fastapi"\n')
    architecture.sync()
    assert reads == 2
    assert desc.read_text() == render_app_desc(stack=AppStack.FASTAPI)
