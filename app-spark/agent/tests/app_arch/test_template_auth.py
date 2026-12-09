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

Agent 自身不引入 Django 依赖，因此这里在临时目录渲染模板并在其独立 venv 中验证核心路径：
沙箱预览自动注入用户，以及 PaaS 部署下的 /healthz 放行、未登录 302/401（含 POST 写请求）、
有效登录与会话复用 200、CSRF 校验、凭据失效降级未登录与上游故障 503。
"""

import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from app_spark_agent.app_arch.python import sync_python_project
from app_spark_agent.app_supervisor import uv_environ

_COMMON_SETUP = """
import django
django.setup()

from http import HTTPStatus
from django.http import JsonResponse
from django.test import Client
from django.urls import path
import config.urls as root_urls

def whoami(request):
    return JsonResponse({
        "username": request.user.username,
        "display_name": getattr(request.user, "display_name", ""),
        "tenant_id": getattr(request.user, "tenant_id", ""),
    })

root_urls.urlpatterns = [path("whoami", whoami), path("api/whoami", whoami), *root_urls.urlpatterns]
"""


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
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("BKPAAS_")}
    for args in (("manage.py", "check"), ("manage.py", "migrate", "--noinput")):
        proc = subprocess.run(
            [str(python), *args],
            cwd=workspace,
            env=clean_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"{' '.join(args)} failed:\n{proc.stdout}\n{proc.stderr}"
    return workspace, python


def _run_template_script(workspace: Path, python: Path, body: str, extra_env: dict[str, str]) -> None:
    clean_env = {
        k: v for k, v in os.environ.items() if not k.startswith(("BKPAAS_", "BK_LOGIN_", "BK_API_", "DJANGO_"))
    }
    clean_env["DJANGO_SETTINGS_MODULE"] = "config.settings"
    clean_env.update(extra_env)

    script = f"{textwrap.dedent(_COMMON_SETUP)}\n{textwrap.dedent(body)}"
    result = subprocess.run(
        [str(python), "-c", script],
        cwd=workspace,
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"template auth test failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"


def test_preview_mode_injects_preview_user(synced_template_project: tuple[Path, Path]) -> None:
    workspace, python = synced_template_project
    _run_template_script(
        workspace,
        python,
        """
        resp = Client().get("/whoami")
        assert resp.status_code == HTTPStatus.OK
        assert resp.json() == {"username": "dev_user", "display_name": "dev_user", "tenant_id": "default"}
        """,
        {},
    )


def test_paas_mode_auth_backbone(synced_template_project: tuple[Path, Path]) -> None:
    workspace, python = synced_template_project
    _run_template_script(
        workspace,
        python,
        """
        from unittest.mock import patch
        from bkpaas_auth.core.exceptions import ResponseError, ServiceError
        from bkpaas_auth.core.token import TokenRequestBackend, UserAccount

        # 匿名访问（含开启 CSRF 的 POST 写请求）：/healthz 放行，页面 302 跳蓝鲸登录，/api/ 返回 401 而非 CSRF 403。
        anon = Client(enforce_csrf_checks=True)
        assert anon.get("/healthz").status_code == HTTPStatus.OK
        page = anon.get("/whoami")
        assert page.status_code == HTTPStatus.FOUND
        assert page["Location"].startswith("https://paas.example.com/login/?c_url=")
        assert anon.post("/whoami").status_code == HTTPStatus.FOUND
        api_get = anon.get("/api/whoami")
        assert api_get.status_code == HTTPStatus.UNAUTHORIZED
        assert api_get.json()["code"] == "AUTHENTICATION_REQUIRED"
        api_post = anon.post("/api/whoami")
        assert api_post.status_code == HTTPStatus.UNAUTHORIZED
        assert api_post.json()["code"] == "AUTHENTICATION_REQUIRED"
        assert api_post.json()["login_url"].startswith("https://paas.example.com/login/?c_url=")

        # 有效凭据：首次验票注入身份，第二次请求经 signed_cookies + monkey patch 复用会话不再重复验票；
        # 且已认证写请求仍受完整 CSRF 保护（缺 token 403，带轮换后的 token 200）。
        account = UserAccount(bk_username="alice", display_name="Alice", tenant_id="tenant-1")
        with patch.object(TokenRequestBackend, "request_user_account", return_value=account) as mock_req:
            authed = Client(enforce_csrf_checks=True)
            authed.cookies["bk_token"] = "valid-token"
            first = authed.get("/whoami")
            assert first.status_code == HTTPStatus.OK
            assert first.json() == {"username": "alice", "display_name": "Alice", "tenant_id": "tenant-1"}
            assert mock_req.call_count == 1

            second = authed.get("/whoami")
            assert second.status_code == HTTPStatus.OK
            assert second.json() == {"username": "alice", "display_name": "Alice", "tenant_id": "tenant-1"}
            assert mock_req.call_count == 1

            assert authed.post("/api/whoami").status_code == HTTPStatus.FORBIDDEN
            csrf_token = authed.cookies["csrftoken"].value
            ok_post = authed.post("/api/whoami", HTTP_X_CSRFTOKEN=csrf_token)
            assert ok_post.status_code == HTTPStatus.OK
            assert ok_post.json()["username"] == "alice"

        # APIGW 模式下过期/无效 bk_token 抛 ResponseError，应按未登录处理（302/401）而非卡在 503。
        with patch.object(TokenRequestBackend, "request_user_account", side_effect=ResponseError("invalid token")):
            expired = Client()
            expired.cookies["bk_token"] = "expired-token"
            assert expired.get("/whoami").status_code == HTTPStatus.FOUND
            assert expired.get("/api/whoami").status_code == HTTPStatus.UNAUTHORIZED

        # 上游登录服务异常或畸形响应：页面与 API 均返回 503，避免 302 死循环。
        for exc in (ServiceError("timeout"), KeyError("data")):
            with patch.object(TokenRequestBackend, "request_user_account", side_effect=exc):
                broken = Client()
                broken.cookies["bk_token"] = "any-token"
                assert broken.get("/whoami").status_code == HTTPStatus.SERVICE_UNAVAILABLE
                assert broken.get("/api/whoami").status_code == HTTPStatus.SERVICE_UNAVAILABLE
        """,
        {
            "BKPAAS_ENVIRONMENT": "prod",
            "BKPAAS_APP_ID": "demo-app",
            "BKPAAS_APP_SECRET": "paas-secret-value",
            "BKPAAS_LOGIN_URL": "https://paas.example.com/login/",
            "BK_API_URL_TMPL": "https://bkapi.example.com/api/{api_name}/",
            "BKPAAS_MULTI_TENANT_MODE": "true",
        },
    )
