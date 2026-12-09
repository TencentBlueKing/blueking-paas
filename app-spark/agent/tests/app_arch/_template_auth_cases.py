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

"""在渲染后的 Django 模板独立 venv 内运行的认证链路测试，由 test_template_auth.py 驱动。"""

import unittest
from http import HTTPStatus
from unittest.mock import patch

import django

django.setup()

import config.urls as root_urls
from bkpaas_auth.core.exceptions import ResponseError, ServiceError
from bkpaas_auth.core.token import TokenRequestBackend, UserAccount
from django.http import HttpRequest, JsonResponse
from django.test import Client
from django.urls import path


def _whoami(request: HttpRequest) -> JsonResponse:
    return JsonResponse(
        {
            "username": request.user.username,
            "display_name": getattr(request.user, "display_name", ""),
            "tenant_id": getattr(request.user, "tenant_id", ""),
        }
    )


root_urls.urlpatterns = [
    path("whoami", _whoami),
    path("api/whoami", _whoami),
    *root_urls.urlpatterns,
]


class PreviewModeTests(unittest.TestCase):
    def test_injects_default_preview_user(self) -> None:
        resp = Client().get("/whoami")

        assert resp.status_code == HTTPStatus.OK
        assert resp.json() == {"username": "dev_user", "display_name": "dev_user", "tenant_id": "default"}


class PaasModeTests(unittest.TestCase):
    def test_anonymous_requests_enforced_except_healthz(self) -> None:
        client = Client()

        assert client.get("/healthz").status_code == HTTPStatus.OK

        page = client.get("/whoami")
        assert page.status_code == HTTPStatus.FOUND
        assert page["Location"].startswith("https://paas.example.com/login/?c_url=")

        api = client.get("/api/whoami")
        assert api.status_code == HTTPStatus.UNAUTHORIZED
        assert api.json()["code"] == "AUTHENTICATION_REQUIRED"
        assert api.json()["login_url"].startswith("https://paas.example.com/login/?c_url=")

    def test_valid_login_reuses_session_and_enforces_csrf(self) -> None:
        account = UserAccount(bk_username="alice", display_name="Alice", tenant_id="tenant-1")
        with patch.object(TokenRequestBackend, "request_user_account", return_value=account) as mock_req:
            client = Client(enforce_csrf_checks=True)
            client.cookies["bk_token"] = "valid-token"

            first = client.get("/whoami")
            assert first.status_code == HTTPStatus.OK
            assert first.json() == {"username": "alice", "display_name": "Alice", "tenant_id": "tenant-1"}
            assert mock_req.call_count == 1

            # 第二次请求通过 signed_cookies + monkey patch 复用会话，不再重复调用上游验票。
            second = client.get("/whoami")
            assert second.status_code == HTTPStatus.OK
            assert second.json() == {"username": "alice", "display_name": "Alice", "tenant_id": "tenant-1"}
            assert mock_req.call_count == 1

            # 已认证写请求受完整 CSRF 保护：缺 token 403，带轮换后的 token 200。
            assert client.post("/api/whoami").status_code == HTTPStatus.FORBIDDEN
            csrf_token = client.cookies["csrftoken"].value
            ok_post = client.post("/api/whoami", HTTP_X_CSRFTOKEN=csrf_token)
            assert ok_post.status_code == HTTPStatus.OK
            assert ok_post.json()["username"] == "alice"

    def test_expired_token_falls_back_to_anonymous(self) -> None:
        # APIGW 模式下过期/无效 bk_token 抛 ResponseError，应按未登录处理而非卡在 503。
        with patch.object(TokenRequestBackend, "request_user_account", side_effect=ResponseError("invalid token")):
            client = Client()
            client.cookies["bk_token"] = "expired-token"

            assert client.get("/whoami").status_code == HTTPStatus.FOUND
            assert client.get("/api/whoami").status_code == HTTPStatus.UNAUTHORIZED

    def test_upstream_failure_returns_503(self) -> None:
        for exc in (ServiceError("timeout"), KeyError("data")):
            with (
                self.subTest(exc=type(exc).__name__),
                patch.object(TokenRequestBackend, "request_user_account", side_effect=exc),
            ):
                client = Client()
                client.cookies["bk_token"] = "any-token"

                assert client.get("/whoami").status_code == HTTPStatus.SERVICE_UNAVAILABLE
                assert client.get("/api/whoami").status_code == HTTPStatus.SERVICE_UNAVAILABLE
