"""End-to-end tests of the Django app-template BlueKing authentication wiring.

These run inside a real synced app-template virtualenv so Django and bkpaas-auth do not need to
be added to app-spark-agent's own dependencies.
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
    """Execute body inside the synced template's Django environment."""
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


def test_preview_mode_injects_real_django_user(synced_template_project: tuple[Path, Path]) -> None:
    workspace, python = synced_template_project
    script = """
        client = Client()

        health = client.get("/healthz")
        assert health.status_code == 200
        assert health.content == b"ok"

        resp = client.get("/whoami")
        assert resp.status_code == 200
        assert resp.json() == {
            "authenticated": True,
            "username": "alice",
            "display_name": "alice",
            "tenant_id": "tenant-a",
            "in_db": True,
        }
        """
    _run_template_script(
        workspace,
        python,
        script,
        {"APP_SPARK_PREVIEW_USER": "alice", "APP_SPARK_PREVIEW_TENANT_ID": "tenant-a"},
    )


def test_paas_unauthenticated_requests_redirect_or_return_401_and_allow_healthz(
    synced_template_project: tuple[Path, Path],
) -> None:
    workspace, python = synced_template_project
    script = """
        from urllib.parse import parse_qs, urlsplit

        client = Client()

        # Health probe remains anonymous.
        assert client.get("/healthz").status_code == 200

        # AC-001: unauthenticated page request redirects to BlueKing login with https c_url.
        page = client.get(
            "/whoami?tab=overview",
            HTTP_X_FORWARDED_PROTO="https",
            HTTP_X_FORWARDED_HOST="demo-app.example.com",
        )
        assert page.status_code == 302
        location = urlsplit(page["Location"])
        assert location.scheme == "https"
        assert location.netloc == "paas.example.com"
        assert location.path == "/login/"
        assert parse_qs(location.query)["c_url"] == ["https://demo-app.example.com/whoami?tab=overview"]

        # API / JSON requests receive 401 with login_url instead of 302.
        api = client.get(
            "/api/whoami",
            HTTP_X_FORWARDED_PROTO="https",
            HTTP_X_FORWARDED_HOST="demo-app.example.com",
        )
        assert api.status_code == 401
        body = api.json()
        assert body["code"] == "AUTHENTICATION_REQUIRED"
        assert body["login_url"].startswith("https://paas.example.com/login/?c_url=")

        json_accept = client.get(
            "/whoami",
            HTTP_ACCEPT="application/json",
            HTTP_X_FORWARDED_PROTO="https",
            HTTP_X_FORWARDED_HOST="demo-app.example.com",
        )
        assert json_accept.status_code == 401
        """
    _run_template_script(
        workspace,
        python,
        script,
        {
            "BKPAAS_ENVIRONMENT": "prod",
            "DJANGO_DEBUG": "true",
            "APP_SPARK_PREVIEW_USER": "should-be-ignored",
            "BKPAAS_APP_ID": "demo-app",
            "BKPAAS_APP_SECRET": "paas-secret-value",
            "BKPAAS_LOGIN_URL": "https://paas.example.com/login/",
            "BK_API_URL_TMPL": "https://bkapi.example.com/api/{api_name}/",
        },
    )


def test_paas_bk_token_login_and_session_reuse_and_invalid_token_redirect(
    synced_template_project: tuple[Path, Path],
) -> None:
    workspace, python = synced_template_project
    script = """
        from unittest.mock import patch
        import httpx2

        calls = []

        def fake_http_get(url, **kwargs):
            calls.append((url, kwargs))
            token = kwargs["params"].get("bk_token")
            if token == "valid-token":
                return httpx2.Response(
                    200,
                    json={
                        "data": {
                            "bk_username": "alice",
                            "display_name": "Alice Zhang",
                            "tenant_id": "tenant-1",
                        }
                    },
                )
            return httpx2.Response(401, json={"error": {"message": "invalid bk_token"}})

        with patch("bkpaas_auth.core.token.http_get", side_effect=fake_http_get):
            client = Client()
            client.cookies["bk_token"] = "valid-token"

            # AC-002: valid bk_token authenticates and returns user info.
            first = client.get("/whoami")
            assert first.status_code == 200
            assert first.json() == {
                "authenticated": True,
                "username": "alice",
                "display_name": "Alice Zhang",
                "tenant_id": "tenant-1",
                "in_db": True,
            }
            assert len(calls) == 1
            assert calls[0][0] == "https://bkapi.example.com/api/bk-login/prod/login/api/v3/open/bk-tokens/userinfo/"

            # Second request with same cookie reuses signed_cookies session without re-verifying.
            second = client.get("/whoami")
            assert second.status_code == 200
            assert second.json()["username"] == "alice"
            assert len(calls) == 1

            # Expired/invalid bk_token redirects to login (302), not 503.
            client.cookies["bk_token"] = "expired-token"
            expired = client.get("/whoami")
            assert expired.status_code == 302
            assert expired["Location"].startswith("https://paas.example.com/login/?c_url=")
        """
    _run_template_script(
        workspace,
        python,
        script,
        {
            "BKPAAS_ENVIRONMENT": "prod",
            "BKPAAS_APP_ID": "demo-app",
            "BKPAAS_APP_SECRET": "paas-secret-value",
            "BKPAAS_LOGIN_URL": "https://paas.example.com/login/",
            "BK_API_URL_TMPL": "https://bkapi.example.com/api/{api_name}/",
            "BKPAAS_MULTI_TENANT_MODE": "true",
        },
    )


def test_paas_bk_ticket_login_and_invalid_ticket_redirect(synced_template_project: tuple[Path, Path]) -> None:
    workspace, python = synced_template_project
    script = """
        from unittest.mock import patch
        import httpx2

        calls = []

        def fake_http_get(url, **kwargs):
            calls.append((url, kwargs))
            if kwargs["params"].get("bk_ticket") == "valid-ticket":
                return httpx2.Response(200, json={"ret": 0, "data": {"username": "bob"}})
            return httpx2.Response(200, json={"ret": -1, "msg": "invalid ticket"})

        with patch("bkpaas_auth.core.token.http_get", side_effect=fake_http_get):
            client = Client()
            client.cookies["bk_ticket"] = "valid-ticket"

            resp = client.get("/whoami")
            assert resp.status_code == 200
            assert resp.json()["authenticated"] is True
            assert resp.json()["username"] == "bob"
            assert calls[0][0] == "https://login.woa.com/user/get_info/"

            client.cookies["bk_ticket"] = "bad-ticket"
            rejected = client.get("/whoami")
            assert rejected.status_code == 302
            assert rejected["Location"].startswith("https://login.woa.com/?c_url=")
        """
    _run_template_script(
        workspace,
        python,
        script,
        {
            "BKPAAS_ENVIRONMENT": "prod",
            "BKPAAS_ENGINE_REGION": "ieod",
            "BKPAAS_APP_SECRET": "paas-secret-value",
            "BKPAAS_LOGIN_URL": "https://login.woa.com/",
        },
    )


def test_paas_login_service_unavailable_returns_503_without_leaking_cookie(
    synced_template_project: tuple[Path, Path],
) -> None:
    workspace, python = synced_template_project
    script = """
        import logging
        from unittest.mock import patch
        import httpx2
        from bkpaas_auth.core.exceptions import HttpRequestError

        captured_logs = []

        class ListHandler(logging.Handler):
            def emit(self, record):
                captured_logs.append(self.format(record))

        auth_logger = logging.getLogger("config.auth.backends")
        handler = ListHandler()
        auth_logger.addHandler(handler)

        secret_cookie = "super-secret-bk-token-12345"

        # Case 1: network outage (HttpRequestError -> ServiceError).
        with patch("bkpaas_auth.core.token.http_get", side_effect=HttpRequestError("connect timeout")):
            client = Client()
            client.cookies["bk_token"] = secret_cookie

            page = client.get("/whoami")
            assert page.status_code == 503
            page_text = page.content.decode("utf-8")
            assert "蓝鲸登录服务暂时不可用" in page_text
            assert secret_cookie not in page_text

            api = client.get("/api/whoami")
            assert api.status_code == 503
            assert api.json()["code"] == "AUTH_SERVICE_UNAVAILABLE"

            # Health probe stays 200 even during a login outage.
            assert client.get("/healthz").status_code == 200

        assert all(secret_cookie not in line for line in captured_logs)

        # Case 2: upstream returns non-JSON 502 HTML (ServiceError).
        with patch("bkpaas_auth.core.token.http_get", return_value=httpx2.Response(502, text="<html>Bad Gateway</html>")):
            client = Client()
            client.cookies["bk_token"] = secret_cookie
            assert client.get("/whoami").status_code == 503
        """
    _run_template_script(
        workspace,
        python,
        script,
        {
            "BKPAAS_ENVIRONMENT": "prod",
            "BKPAAS_APP_ID": "demo-app",
            "BKPAAS_APP_SECRET": "paas-secret-value",
            "BKPAAS_LOGIN_URL": "https://paas.example.com/login/",
            "BK_API_URL_TMPL": "https://bkapi.example.com/api/{api_name}/",
        },
    )


def test_paas_missing_login_url_returns_503_fail_closed(synced_template_project: tuple[Path, Path]) -> None:
    workspace, python = synced_template_project
    script = """
        client = Client()
        page = client.get("/whoami")
        assert page.status_code == 503
        assert "蓝鲸登录服务暂时不可用" in page.content.decode("utf-8")

        api = client.get("/api/whoami")
        assert api.status_code == 503
        assert api.json()["code"] == "AUTH_SERVICE_UNAVAILABLE"

        assert client.get("/healthz").status_code == 200
        """
    _run_template_script(
        workspace,
        python,
        script,
        {
            "BKPAAS_ENVIRONMENT": "prod",
            "BKPAAS_APP_SECRET": "paas-secret-value",
        },
    )
