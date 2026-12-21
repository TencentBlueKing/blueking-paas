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

"""在渲染后的 Django 模板独立 venv 内运行的认证冒烟测试，由 test_auth.py 驱动。"""

import unittest
from http import HTTPStatus
from unittest.mock import patch

import django

django.setup()

import config.urls as root_urls
from bkpaas_auth.core.token import TokenRequestBackend, UserAccount
from django.http import HttpRequest, JsonResponse
from django.test import Client
from django.urls import path

_BROWSER_ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"


def _whoami(request: HttpRequest) -> JsonResponse:
    return JsonResponse(
        {
            "username": request.user.username,
            "display_name": getattr(request.user, "display_name", ""),
            "tenant_id": getattr(request.user, "tenant_id", ""),
        }
    )


root_urls.urlpatterns = [path("whoami", _whoami), *root_urls.urlpatterns]


class PreviewModeTests(unittest.TestCase):
    def test_injects_static_user(self) -> None:
        resp = Client().get("/whoami")
        assert resp.status_code == HTTPStatus.OK
        assert resp.json() == {"username": "dev_user", "display_name": "dev_user", "tenant_id": "default"}

    def test_prefers_bk_uid_cookie_in_preview_mode(self) -> None:
        client = Client()
        client.cookies["bk_uid"] = "alice"
        resp = client.get("/whoami")
        assert resp.status_code == HTTPStatus.OK
        assert resp.json() == {"username": "alice", "display_name": "alice", "tenant_id": "default"}

    def test_falls_back_to_static_user_when_bk_uid_invalid(self) -> None:
        for bad_uid in ("", "   ", "bad user", "<script>", "a" * 151):
            client = Client()
            client.cookies["bk_uid"] = bad_uid
            resp = client.get("/whoami")
            assert resp.status_code == HTTPStatus.OK
            assert resp.json() == {"username": "dev_user", "display_name": "dev_user", "tenant_id": "default"}


class PaasModeTests(unittest.TestCase):
    def test_auth_backbone(self) -> None:
        client = Client()
        ping = client.get("/ping")
        assert ping.status_code == HTTPStatus.OK
        assert ping.content == b"pong"

        # 浏览器导航明确偏好 text/html，未登录时跳转蓝鲸登录页。
        page = client.get("/whoami", HTTP_ACCEPT=_BROWSER_ACCEPT)
        assert page.status_code == HTTPStatus.FOUND
        assert page["Location"].startswith("https://paas.example.com/login/?c_url=")

        # 显式请求 JSON 或未偏好 HTML（如 fetch/curl 默认 Accept: */*）时返回 401 JSON。
        for accept in ("application/json", "*/*"):
            api = client.get("/whoami", HTTP_ACCEPT=accept)
            assert api.status_code == HTTPStatus.UNAUTHORIZED
            assert api.json()["code"] == "AUTHENTICATION_REQUIRED"
            assert api.json()["login_url"].startswith("https://paas.example.com/login/?c_url=")

        # 有效登录首次验票，第二次请求经会话 + ProjectConfig.ready() 补丁复用用户。
        account = UserAccount(bk_username="alice", display_name="Alice", tenant_id="tenant-1")
        with patch.object(TokenRequestBackend, "request_user_account", return_value=account) as mock_req:
            client.cookies["bk_token"] = "valid-token"
            for _ in range(2):
                resp = client.get("/whoami")
                assert resp.status_code == HTTPStatus.OK
                assert resp.json() == {"username": "alice", "display_name": "Alice", "tenant_id": "tenant-1"}
            assert mock_req.call_count == 1
