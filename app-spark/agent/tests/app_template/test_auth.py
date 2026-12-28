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

"""Django 应用模板认证链路的骨干集成测试。

Agent 自身不引入 Django 依赖，因此这里在临时目录渲染模板并在其独立 venv 中运行
auth_cases.py 里的标准 unittest 用例。
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.app_arch.architecture import AppArchitecture
from app_spark_agent.app_arch.files import FileSyncStatus
from app_spark_agent.app_arch.python import sync_python_project
from app_spark_agent.app_supervisor import uv_environ

_CASES_DIR = Path(__file__).resolve().parent
_STRIPPED_ENV_PREFIXES = ("BKPAAS_", "BK_LOGIN_", "BK_API_", "DJANGO_", "MYSQL_", "GCS_MYSQL_")

_MYSQL_ENV = {
    "MYSQL_HOST": "mysql.invalid",
    "MYSQL_PORT": "3306",
    "MYSQL_NAME": "test",
    "MYSQL_USER": "test",
    "MYSQL_PASSWORD": "test",
}

_PAAS_ENV = {
    "BKPAAS_ENVIRONMENT": "prod",
    "BKPAAS_APP_ID": "demo-app",
    "BKPAAS_APP_SECRET": "paas-secret-value",
    "BKPAAS_LOGIN_URL": "https://paas.example.com/login/",
    "BK_API_URL_TMPL": "https://bkapi.example.com/api/{api_name}/",
    "BKPAAS_MULTI_TENANT_MODE": "true",
}


@pytest.fixture(scope="module")
def synced_template_project(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Render app-template into a temporary workspace and install its locked dependencies."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("needs the uv command")

    workspace = tmp_path_factory.mktemp("django-auth-template")
    sync_python_project(workspace, "auth-demo")

    sync = subprocess.run(
        [uv, "sync", "--frozen", "--no-dev"],
        cwd=workspace,
        env={**uv_environ(os.environ), "UV_PYTHON": sys.executable},
        capture_output=True,
        text=True,
        check=False,
    )
    assert sync.returncode == 0, f"uv sync failed:\n{sync.stdout}\n{sync.stderr}"

    python = workspace / ".venv" / "bin" / "python"
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith(_STRIPPED_ENV_PREFIXES)}
    # Migrations require the application to opt in through use_addon.
    proc = subprocess.run(
        [str(python), "manage.py", "check"],
        cwd=workspace,
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"manage.py check failed:\n{proc.stdout}\n{proc.stderr}"
    return workspace, python


@pytest.fixture(scope="module")
def mysql_project(
    synced_template_project: tuple[Path, Path], tmp_path_factory: pytest.TempPathFactory
) -> tuple[Path, Path]:
    """Use the same interpreter with a second workspace that opts into MySQL."""
    _, python = synced_template_project
    workspace = tmp_path_factory.mktemp("mysql-auth-template")
    sync_python_project(workspace, "mysql-demo")
    assert AppArchitecture(workspace).use_addon(AddonKind.MYSQL).status is FileSyncStatus.SYNCED
    return workspace, python


def _run_template_suite(workspace: Path, python: Path, suite: str, extra_env: dict[str, str]) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith(_STRIPPED_ENV_PREFIXES)}
    env["DJANGO_SETTINGS_MODULE"] = "config.settings"
    env["PYTHONPATH"] = f"{workspace}{os.pathsep}{_CASES_DIR}"
    env.update(extra_env)

    result = subprocess.run(
        [str(python), "-m", "unittest", "-v", f"auth_cases.{suite}"],
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"template auth suite {suite} failed:\n{result.stdout}\n{result.stderr}"


def test_preview_mode_auth(synced_template_project: tuple[Path, Path]) -> None:
    workspace, python = synced_template_project
    _run_template_suite(workspace, python, "PreviewModeTests", {})


def test_paas_mode_auth(synced_template_project: tuple[Path, Path]) -> None:
    workspace, python = synced_template_project
    _run_template_suite(workspace, python, "PaasModeTests", _PAAS_ENV)


@pytest.mark.parametrize(("suite", "deployment_env"), [("PreviewModeTests", {}), ("PaasModeTests", _PAAS_ENV)])
def test_credentials_alone_keep_database_free_auth(
    synced_template_project: tuple[Path, Path], suite: str, deployment_env: dict[str, str]
) -> None:
    workspace, python = synced_template_project
    _run_template_suite(workspace, python, suite, {**_MYSQL_ENV, **deployment_env})


@pytest.mark.parametrize("deployment_env", [{}, _PAAS_ENV], ids=["preview", "paas"])
def test_mysql_mode_auth(mysql_project: tuple[Path, Path], deployment_env: dict[str, str]) -> None:
    workspace, python = mysql_project
    _run_template_suite(workspace, python, "MySQLModeTests", {**_MYSQL_ENV, **deployment_env})


@pytest.mark.parametrize(
    ("connected", "prefix"),
    [
        (False, "MYSQL"),
        (False, "GCS_MYSQL"),
        (True, "MYSQL"),
        (True, "GCS_MYSQL"),
        pytest.param(True, None, id="cold-runtime-without-credentials"),
    ],
)
def test_mysql_rejects_sqlite_test_settings(
    synced_template_project: tuple[Path, Path],
    mysql_project: tuple[Path, Path],
    tmp_path: Path,
    prefix: str | None,
    connected: bool,
) -> None:
    """声明了 MySQL 或已收到凭据的项目在切换测试设置后仍然禁止 SQLite。"""
    workspace, python = mysql_project if connected else synced_template_project
    (tmp_path / "test_settings.py").write_text(
        "from config.settings import *\n"
        "DATABASES = {'default': {'ENGINE': 'django.db.backends.sqlite3', 'NAME': ':memory:'}}\n"
        "MYSQL_ENABLED = False\n"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith(_STRIPPED_ENV_PREFIXES)}
    env["PYTHONPATH"] = str(tmp_path)
    if prefix:
        env.update({key.replace("MYSQL_", f"{prefix}_"): value for key, value in _MYSQL_ENV.items()})
    result = subprocess.run(
        [str(python), "manage.py", "test", "--settings=test_settings"],
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "ImproperlyConfigured: MySQL is enabled. SQLite is not supported" in result.stderr
