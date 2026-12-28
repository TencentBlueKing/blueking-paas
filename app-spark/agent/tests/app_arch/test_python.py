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

"""Python project-template and launch-command architecture."""

import importlib.util
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.app_arch.architecture import AppArchitecture
from app_spark_agent.app_arch.files import AppArchErrorCode, FileSyncResult, FileSyncStatus
from app_spark_agent.app_arch.python import (
    DJANGO_SCAFFOLD_FILES,
    EXISTS_DETAIL,
    PYTHON_PROJECT_FILES,
    REPLACED_LOCK_DETAIL,
    TEMPLATE_PROJECT_FILES,
    normalize_project_name,
    render_python_project,
    sync_python_project,
)
from app_spark_agent.app_supervisor import uv_environ

TEMPLATE = Path(__file__).parents[2] / "app-template"


def get_root_package(lock: Path) -> dict[str, object]:
    """Return the lock's entry for the project itself, the one uv records as virtual."""
    packages = tomllib.loads(lock.read_text())["package"]
    (root,) = [package for package in packages if package["source"] == {"virtual": "."}]
    return root


def collect_relative_files(root: Path) -> set[str]:
    """Return all workspace-relative file paths under root."""
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


class TestNormalizeName:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("todo-board", "todo-board"),
            ("Todo Board", "todo-board"),
            ("todo_board", "todo-board"),
            ("  Todo.._Board  ", "todo-board"),
            ("-todo-", "todo"),
            ("app2", "app2"),
        ],
    )
    def test_returns_the_form_uv_records(self, raw: str, expected: str) -> None:
        assert normalize_project_name(raw) == expected

    @pytest.mark.parametrize("raw", ["", "  ", "---", "待办看板", "todo!", "a" * 65])
    def test_refuses_what_cannot_become_a_project_name(self, raw: str) -> None:
        assert normalize_project_name(raw) is None


class TestInit:
    def test_a_new_workspace_gets_the_renamed_template(self, tmp_path: Path) -> None:
        result = sync_python_project(tmp_path, "Todo Board")

        assert type(result) is FileSyncResult
        assert result == FileSyncResult(
            status=FileSyncStatus.SYNCED,
            files=TEMPLATE_PROJECT_FILES,
            changed=TEMPLATE_PROJECT_FILES,
            detail="Created Python project todo-board.",
        )
        assert tomllib.loads((tmp_path / "pyproject.toml").read_text())["project"]["name"] == "todo-board"
        assert get_root_package(tmp_path / "uv.lock")["name"] == "todo-board"
        assert collect_relative_files(tmp_path) == set(TEMPLATE_PROJECT_FILES)

    def test_nothing_but_the_name_differs_from_the_template(self, tmp_path: Path) -> None:
        """锁文件其余部分逐字不变，uv 才认它没过期，新项目首次启动才能只走预热好的缓存。"""
        sync_python_project(tmp_path, "todo-board")

        for name in PYTHON_PROJECT_FILES:
            written = (tmp_path / name).read_text().splitlines()
            template = (TEMPLATE / name).read_text().splitlines()
            changed = [(old, new) for old, new in zip(template, written, strict=True) if old != new]
            assert changed == [('name = "app"', 'name = "todo-board"')]

        for name in DJANGO_SCAFFOLD_FILES:
            assert (tmp_path / name).read_text() == (TEMPLATE / name).read_text()

    def test_uv_still_considers_the_renamed_lock_fresh(self, tmp_path: Path) -> None:
        """改了名的锁文件不需要联网重锁：空缓存、断网下 uv 也认它与 pyproject.toml 一致。"""
        uv = shutil.which("uv")
        if uv is None:
            pytest.skip("needs the uv command")
        sync_python_project(tmp_path, "todo-board")

        result = subprocess.run(
            [uv, "lock", "--check", "--offline"],
            cwd=tmp_path,
            env={
                **uv_environ(os.environ),
                "UV_CACHE_DIR": str(tmp_path / "empty-cache"),
                "UV_PYTHON": sys.executable,
            },
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0, result.stderr

    def test_an_existing_project_is_left_alone(self, tmp_path: Path) -> None:
        """补一份模板锁只会造出一对互不匹配的文件；缺的锁由 uv add / uv sync 就地补。"""
        (tmp_path / "pyproject.toml").write_text("# the user's own\n")

        result = sync_python_project(tmp_path, "todo-board")

        assert result == FileSyncResult(
            status=FileSyncStatus.UNCHANGED,
            files=PYTHON_PROJECT_FILES,
            detail=EXISTS_DETAIL,
        )
        assert sorted(path.name for path in tmp_path.iterdir()) == ["pyproject.toml"]
        assert (tmp_path / "pyproject.toml").read_text() == "# the user's own\n"

    def test_a_lone_lock_is_replaced_with_a_matched_pair(self, tmp_path: Path) -> None:
        """只剩 uv.lock 时 launch 让模型调 init_project；这里再拒绝就成了死循环。

        uv add 在没有 pyproject.toml 的目录里直接失败，提示词又禁止手写这两个文件，所以
        init_project 是唯一能走通的一步。两个文件都按模板重写，仍是配套的一对。
        """
        (tmp_path / "uv.lock").write_text("# left behind\n")

        result = sync_python_project(tmp_path, "todo-board")

        assert result == FileSyncResult(
            status=FileSyncStatus.SYNCED,
            files=TEMPLATE_PROJECT_FILES,
            changed=TEMPLATE_PROJECT_FILES,
            detail=f"Created Python project todo-board. {REPLACED_LOCK_DETAIL}",
        )
        assert collect_relative_files(tmp_path) == set(TEMPLATE_PROJECT_FILES)
        assert get_root_package(tmp_path / "uv.lock")["name"] == "todo-board"

    def test_a_missing_template_is_returned_instead_of_raised(self, tmp_path: Path) -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()

        result = sync_python_project(workspace, "todo-board", template=tmp_path / "missing-template")

        assert result.status is FileSyncStatus.FAILED
        assert result.errcode == AppArchErrorCode.TEMPLATE_FAILED
        assert "Could not render the Python project template" in result.detail
        assert list(workspace.iterdir()) == []

    def test_an_invalid_name_writes_nothing(self, tmp_path: Path) -> None:
        result = sync_python_project(tmp_path, "待办看板")

        assert result == FileSyncResult(
            status=FileSyncStatus.FAILED,
            files=TEMPLATE_PROJECT_FILES,
            errcode=AppArchErrorCode.INVALID_PROJECT_NAME,
            detail=(
                "'待办看板' cannot be used as a project name. Use at most 64 "
                "lowercase ASCII letters, digits and hyphens, for example `todo-board`."
            ),
        )
        assert list(tmp_path.iterdir()) == []

    def test_pyproject_is_written_last_as_the_completion_marker(self) -> None:
        rendered = render_python_project("todo-board")

        assert tuple(rendered) == TEMPLATE_PROJECT_FILES
        assert tuple(rendered)[-1] == "pyproject.toml"


def load_template_settings(workspace: Path = TEMPLATE) -> Any:
    """Import app-template/config/settings.py freshly under the current environment."""
    spec = importlib.util.spec_from_file_location("template_settings", workspace / "config" / "settings.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MYSQL_ENV_KEYS = tuple(
    f"{prefix}_{suffix}"
    for prefix in ("MYSQL", "GCS_MYSQL")
    for suffix in ("HOST", "PORT", "NAME", "USER", "PASSWORD")
)


def _clear_template_auth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "BKPAAS_ENVIRONMENT",
        "BKPAAS_ENGINE_REGION",
        "BKPAAS_APP_ID",
        "BKPAAS_APP_SECRET",
        "BKPAAS_LOGIN_URL",
        "BKPAAS_MULTI_TENANT_MODE",
        "BK_LOGIN_URL",
        "BK_API_URL_TMPL",
        "DJANGO_SECRET_KEY",
        "DJANGO_DEBUG",
        *_MYSQL_ENV_KEYS,
    ):
        monkeypatch.delenv(key, raising=False)


def test_django_template_defaults_to_no_database(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_template_auth_env(monkeypatch)
    loaded = load_template_settings()
    assert loaded.DATABASES == {}
    assert not loaded.MYSQL_IN_USE
    assert loaded.SESSION_ENGINE == "django.contrib.sessions.backends.signed_cookies"


@pytest.mark.parametrize("prefix", ["MYSQL", "GCS_MYSQL"])
def test_django_template_only_uses_mysql_after_opt_in(
    monkeypatch: pytest.MonkeyPatch, prefix: str, tmp_path: Path
) -> None:
    _clear_template_auth_env(monkeypatch)
    for suffix, value in (
        ("HOST", "10.0.0.1"),
        ("PORT", "3306"),
        ("NAME", "app_db"),
        ("USER", "app_user"),
        ("PASSWORD", "secret"),
    ):
        monkeypatch.setenv(f"{prefix}_{suffix}", value)

    sync_python_project(tmp_path, "demo")
    before = load_template_settings(tmp_path)
    assert before.DATABASES == {}
    assert not before.MYSQL_ENABLED
    assert before.MYSQL_IN_USE
    assert before.AUTH_USER_MODEL == "bkpaas_auth.User"

    assert AppArchitecture(tmp_path).use_addon(AddonKind.MYSQL).status is FileSyncStatus.SYNCED
    loaded = load_template_settings(tmp_path)
    assert loaded.MYSQL_ENABLED
    db = loaded.DATABASES["default"]
    assert db["ENGINE"] == "django.db.backends.mysql"
    assert db["HOST"] == "10.0.0.1"
    assert db["NAME"] == "app_db"
    assert db["OPTIONS"]["charset"] == "utf8mb4"
    assert db["CONN_HEALTH_CHECKS"] is True


def test_django_template_rejects_partial_mysql_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _clear_template_auth_env(monkeypatch)
    monkeypatch.setenv("MYSQL_HOST", "10.0.0.1")
    sync_python_project(tmp_path, "demo")
    assert load_template_settings(tmp_path).DATABASES == {}
    assert AppArchitecture(tmp_path).use_addon(AddonKind.MYSQL).status is FileSyncStatus.SYNCED
    with pytest.raises(RuntimeError, match="Incomplete MySQL"):
        load_template_settings(tmp_path)


def test_django_template_settings_switch_by_bkpaas_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_template_auth_env(monkeypatch)
    # 沙箱/构建期即使存在 BKPAAS_MULTI_TENANT_MODE，也不能触发多租户启动校验。
    monkeypatch.setenv("BKPAAS_MULTI_TENANT_MODE", "true")

    sandbox = load_template_settings()
    assert sandbox.DEBUG is True
    assert sandbox.SECRET_KEY == "dev-insecure-change-me"
    assert sandbox.BKAUTH_ENABLE_MULTI_TENANT_MODE is False
    assert "config.auth.ImpersonateStaticUserMiddleware" in sandbox.MIDDLEWARE
    assert "bkpaas_auth.middlewares.CookieLoginMiddleware" not in sandbox.MIDDLEWARE
    assert "config.auth.BkLoginRequiredMiddleware" not in sandbox.MIDDLEWARE
    assert "django.middleware.clickjacking.XFrameOptionsMiddleware" not in sandbox.MIDDLEWARE

    # PaaS 部署环境强制关闭 DEBUG，按平台环境变量派生蓝鲸认证配置并启用完整中间件链。
    monkeypatch.setenv("BKPAAS_ENVIRONMENT", "prod")
    monkeypatch.setenv("DJANGO_DEBUG", "true")
    monkeypatch.setenv("BKPAAS_APP_ID", "demo-app")
    monkeypatch.setenv("BKPAAS_APP_SECRET", "paas-secret-value")
    monkeypatch.setenv("BKPAAS_LOGIN_URL", "https://paas.example.com/login/")
    monkeypatch.setenv("BK_API_URL_TMPL", "https://bkapi.example.com/api/{api_name}/")
    prod = load_template_settings()
    assert prod.DEBUG is False
    assert prod.BKAUTH_BACKEND_TYPE == "bk_token"
    assert prod.BKAUTH_ENABLE_MULTI_TENANT_MODE is True
    assert (
        prod.BKAUTH_USER_INFO_APIGW_URL
        == "https://bkapi.example.com/api/bk-login/prod/login/api/v3/open/bk-tokens/userinfo/"
    )
    assert prod.BKAUTH_USER_COOKIE_VERIFY_URL == "https://paas.example.com/login/api/v3/is_login/"
    assert "config.auth.ImpersonateStaticUserMiddleware" not in prod.MIDDLEWARE
    assert "bkpaas_auth.middlewares.CookieLoginMiddleware" in prod.MIDDLEWARE
    assert "config.auth.BkLoginRequiredMiddleware" in prod.MIDDLEWARE
    assert "django.middleware.clickjacking.XFrameOptionsMiddleware" in prod.MIDDLEWARE
    assert prod.X_FRAME_OPTIONS == "SAMEORIGIN"

    # PaaS 环境下缺少密钥必须拒绝启动，防止回退到开发占位密钥。
    monkeypatch.delenv("BKPAAS_APP_SECRET")
    with pytest.raises(RuntimeError, match="BKPAAS_APP_SECRET"):
        load_template_settings()


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        pytest.param(
            {
                "BKPAAS_LOGIN_URL": "https://paas.example.com/login",
                "BK_API_URL_TMPL": "https://bkapi.example.com/api/{api_name}",
                "BKPAAS_MULTI_TENANT_MODE": "true",
            },
            {
                "BKAUTH_BACKEND_TYPE": "bk_token",
                "BKAUTH_ENABLE_MULTI_TENANT_MODE": True,
                "BKAUTH_USER_INFO_APIGW_URL": (
                    "https://bkapi.example.com/api/bk-login/prod/login/api/v3/open/bk-tokens/userinfo/"
                ),
                "BKAUTH_USER_COOKIE_VERIFY_URL": "https://paas.example.com/login/api/v3/is_login/",
            },
            id="bk_token_apigw_without_trailing_slashes",
        ),
        pytest.param(
            {"BK_LOGIN_URL": "https://legacy.example.com/login/"},
            {
                "BKAUTH_BACKEND_TYPE": "bk_token",
                "BKAUTH_ENABLE_MULTI_TENANT_MODE": False,
                "BKAUTH_USER_INFO_APIGW_URL": "",
                "BKAUTH_USER_COOKIE_VERIFY_URL": "https://legacy.example.com/login/api/v3/is_login/",
            },
            id="bk_token_fallback_bk_login_url_no_apigw",
        ),
        pytest.param(
            {
                "BKPAAS_LOGIN_URL": "https://paas.example.com/login/",
                "BK_API_URL_TMPL": "https://bkapi.example.com/static-url/",
            },
            {
                "BKAUTH_BACKEND_TYPE": "bk_token",
                "BKAUTH_ENABLE_MULTI_TENANT_MODE": False,
                "BKAUTH_USER_INFO_APIGW_URL": "",
                "BKAUTH_USER_COOKIE_VERIFY_URL": "https://paas.example.com/login/api/v3/is_login/",
            },
            id="bk_token_apigw_tmpl_without_placeholder",
        ),
        pytest.param(
            {},
            {
                "BKAUTH_BACKEND_TYPE": "bk_token",
                "BKAUTH_ENABLE_MULTI_TENANT_MODE": False,
                "BKAUTH_USER_INFO_APIGW_URL": "",
                "BKAUTH_USER_COOKIE_VERIFY_URL": "",
            },
            id="bk_token_missing_login_url_and_apigw",
        ),
        pytest.param(
            {
                "BKPAAS_ENGINE_REGION": "ieod",
                "BKPAAS_LOGIN_URL": "https://login.example.com/",
                "BK_API_URL_TMPL": "https://bkapi.example.com/api/{api_name}/",
                "BKPAAS_MULTI_TENANT_MODE": "true",
            },
            {
                "BKAUTH_BACKEND_TYPE": "bk_ticket",
                "BKAUTH_ENABLE_MULTI_TENANT_MODE": False,
                "BKAUTH_USER_INFO_APIGW_URL": "",
                "BKAUTH_USER_COOKIE_VERIFY_URL": "https://login.example.com/user/get_info/",
            },
            id="bk_ticket_ieod_ignores_apigw_and_multi_tenant",
        ),
        pytest.param(
            {"BKPAAS_ENGINE_REGION": "ieod"},
            {
                "BKAUTH_BACKEND_TYPE": "bk_ticket",
                "BKAUTH_ENABLE_MULTI_TENANT_MODE": False,
                "BKAUTH_USER_INFO_APIGW_URL": "",
                "BKAUTH_USER_COOKIE_VERIFY_URL": "",
            },
            id="bk_ticket_ieod_missing_login_url",
        ),
    ],
)
def test_django_template_settings_auth_url_derivation(
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str],
    expected: dict[str, object],
) -> None:
    """覆盖 settings.py 中按区域与环境变量推导验票 URL 的所有 if/else 分支。"""
    _clear_template_auth_env(monkeypatch)
    monkeypatch.setenv("BKPAAS_ENVIRONMENT", "prod")
    monkeypatch.setenv("BKPAAS_APP_SECRET", "paas-secret-value")
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    loaded = load_template_settings()
    actual = {key: getattr(loaded, key) for key in expected}
    assert actual == expected
