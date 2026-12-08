"""Integration tests for the Django app-template authentication middleware wiring.

These focus on the template's own middleware and settings glue (preview user injection, login
redirect / 401 / 503 handling, /healthz exemption, and session restoration), leaving bkpaas-auth's
own token/ticket HTTP protocol behavior to bkpaas-auth's test suite.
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

_PAAS_BASE_ENV = {
    "BKPAAS_ENVIRONMENT": "prod",
    "BKPAAS_APP_ID": "demo-app",
    "BKPAAS_APP_SECRET": "paas-secret-value",
    "BKPAAS_LOGIN_URL": "https://paas.example.com/login/",
    "BK_API_URL_TMPL": "https://bkapi.example.com/api/{api_name}/",
}

_COMMON_SETUP = """
import django
django.setup()

from django.contrib.auth import get_user_model
from django.http import JsonResponse
from django.test import Client
from django.urls import path
import config.urls as root_urls

def whoami(request):
    return JsonResponse({
        "authenticated": request.user.is_authenticated,
        "username": request.user.username,
        "display_name": getattr(request.user, "display_name", ""),
        "tenant_id": getattr(request.user, "tenant_id", ""),
        "in_db": get_user_model().objects.filter(username=request.user.username).exists(),
    })

root_urls.urlpatterns = [
    path("whoami", whoami),
    path("api/whoami", whoami),
    *root_urls.urlpatterns,
]
"""


@pytest.fixture(scope="module")
def synced_template_project(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Render app-template into a temporary workspace and install its locked dependencies."""
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("needs the uv command")

    workspace = tmp_path_factory.mktemp("django-auth-template")
    sync_python_project(workspace, "auth-demo")

    result = subprocess.run(
        [uv, "sync", "--frozen", "--no-dev"],
        cwd=workspace,
        env={**uv_environ(os.environ), "UV_PYTHON": sys.executable},
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"uv sync failed:\n{result.stdout}\n{result.stderr}"

    python = workspace / ".venv" / "bin" / "python"
    migrate = subprocess.run(
        [str(python), "manage.py", "migrate", "--noinput"],
        cwd=workspace,
        env={k: v for k, v in os.environ.items() if not k.startswith("BKPAAS_")},
        capture_output=True,
        text=True,
        check=False,
    )
    assert migrate.returncode == 0, f"migrate failed:\n{migrate.stdout}\n{migrate.stderr}"
    return workspace, python


def _run_template_script(workspace: Path, python: Path, body: str, extra_env: dict[str, str]) -> None:
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("BKPAAS_", "BKAUTH_", "BK_LOGIN_", "BK_API_", "APP_SPARK_PREVIEW_", "DJANGO_"))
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


def test_preview_mode_injects_real_django_user(synced_template_project: tuple[Path, Path]) -> None:
    workspace, python = synced_template_project
    _run_template_script(
        workspace,
        python,
        """
        client = Client()
        assert client.get("/healthz").status_code == 200
        resp = client.get("/whoami")
        assert resp.status_code == 200
        assert resp.json() == {
            "authenticated": True,
            "username": "alice",
            "display_name": "alice",
            "tenant_id": "tenant-a",
            "in_db": True,
        }
        """,
        {"APP_SPARK_PREVIEW_USER": "alice", "APP_SPARK_PREVIEW_TENANT_ID": "tenant-a"},
    )


def test_paas_unauthenticated_redirects_pages_and_returns_401_for_api(
    synced_template_project: tuple[Path, Path],
) -> None:
    workspace, python = synced_template_project
    _run_template_script(
        workspace,
        python,
        """
        from urllib.parse import parse_qs, urlsplit

        client = Client()
        assert client.get("/healthz").status_code == 200

        # AC-001: unauthenticated page redirects with https c_url; API returns 401 JSON.
        page = client.get(
            "/whoami?tab=overview",
            HTTP_X_FORWARDED_PROTO="https",
            HTTP_X_FORWARDED_HOST="demo-app.example.com",
        )
        assert page.status_code == 302
        location = urlsplit(page["Location"])
        assert (location.scheme, location.netloc, location.path) == ("https", "paas.example.com", "/login/")
        assert parse_qs(location.query)["c_url"] == ["https://demo-app.example.com/whoami?tab=overview"]

        api = client.get(
            "/api/whoami",
            HTTP_X_FORWARDED_PROTO="https",
            HTTP_X_FORWARDED_HOST="demo-app.example.com",
        )
        assert api.status_code == 401
        assert api.json()["code"] == "AUTHENTICATION_REQUIRED"
        assert api.json()["login_url"].startswith("https://paas.example.com/login/?c_url=")
        """,
        {**_PAAS_BASE_ENV, "DJANGO_DEBUG": "true", "APP_SPARK_PREVIEW_USER": "ignored"},
    )


def test_paas_authenticated_user_and_service_unavailable_handling(
    synced_template_project: tuple[Path, Path],
) -> None:
    workspace, python = synced_template_project
    _run_template_script(
        workspace,
        python,
        """
        from unittest.mock import patch
        from bkpaas_auth.core.exceptions import InvalidTokenCredentialsError, ServiceError
        from bkpaas_auth.core.token import TokenRequestBackend, UserAccount

        account = UserAccount(bk_username="alice", display_name="Alice Zhang", tenant_id="tenant-1")

        # AC-002: verified login restores user in DB and reuses signed-cookie session across requests.
        with patch.object(TokenRequestBackend, "request_user_account", return_value=account) as mock_verify:
            client = Client()
            client.cookies["bk_token"] = "valid-token"
            first = client.get("/whoami")
            assert first.status_code == 200
            assert first.json() == {
                "authenticated": True,
                "username": "alice",
                "display_name": "Alice Zhang",
                "tenant_id": "tenant-1",
                "in_db": True,
            }
            second = client.get("/whoami")
            assert second.status_code == 200
            assert second.json()["username"] == "alice"
            assert mock_verify.call_count == 1

        # Invalid/expired credentials still redirect (302), not 503.
        with patch.object(TokenRequestBackend, "request_user_account", side_effect=InvalidTokenCredentialsError("bad")):
            client = Client()
            client.cookies["bk_token"] = "expired-token"
            assert client.get("/whoami").status_code == 302

        # AC-003: upstream outage returns 503 for page and API, while /healthz stays 200.
        with patch.object(TokenRequestBackend, "request_user_account", side_effect=ServiceError("timeout")):
            client = Client()
            client.cookies["bk_token"] = "any-token"
            page = client.get("/whoami")
            assert page.status_code == 503
            assert "蓝鲸登录服务暂时不可用" in page.content.decode("utf-8")
            api = client.get("/api/whoami")
            assert api.status_code == 503
            assert api.json()["code"] == "AUTH_SERVICE_UNAVAILABLE"
            assert client.get("/healthz").status_code == 200
        """,
        {**_PAAS_BASE_ENV, "BKPAAS_MULTI_TENANT_MODE": "true"},
    )


def test_paas_missing_login_url_returns_503(synced_template_project: tuple[Path, Path]) -> None:
    workspace, python = synced_template_project
    _run_template_script(
        workspace,
        python,
        """
        client = Client()
        assert client.get("/whoami").status_code == 503
        assert client.get("/api/whoami").status_code == 503
        assert client.get("/healthz").status_code == 200
        """,
        {"BKPAAS_ENVIRONMENT": "prod", "BKPAAS_APP_SECRET": "paas-secret-value"},
    )
