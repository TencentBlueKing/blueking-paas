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

"""在渲染后的 Django 模板独立 venv 内运行的认证冒烟测试，由 test_template_auth.py 驱动。"""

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


def _whoami(request: HttpRequest) -> JsonResponse:
    return JsonResponse(
        {
            "username": request.user.username,
            "display_name": getattr(request.user, "display_name", ""),
            "tenant_id": getattr(request.user, "tenant_id", ""),
        }
    )


root_urls.urlpatterns = [path("whoami", _whoami), path("api/whoami", _whoami), *root_urls.urlpatterns]


class PreviewModeTests(unittest.TestCase):
    def test_injects_default_preview_user(self) -> None:
        resp = Client().get("/whoami")
        assert resp.status_code == HTTPStatus.OK
        assert resp.json() == {"username": "dev_user", "display_name": "dev_user", "tenant_id": "default"}


class PaasModeTests(unittest.TestCase):
    def test_auth_backbone(self) -> None:
        client = Client()
        assert client.get("/healthz").status_code == HTTPStatus.OK

        page = client.get("/whoami")
        assert page.status_code == HTTPStatus.FOUND
        assert page["Location"].startswith("https://paas.example.com/login/?c_url=")

        api = client.get("/api/whoami")
        assert api.status_code == HTTPStatus.UNAUTHORIZED
        assert api.json()["code"] == "AUTHENTICATION_REQUIRED"
        assert api.json()["login_url"].startswith("https://paas.example.com/login/?c_url=")

        # 有效登录首次验票，第二次请求经 signed_cookies + ProjectConfig.ready() 补丁复用会话。
        account = UserAccount(bk_username="alice", display_name="Alice", tenant_id="tenant-1")
        with patch.object(TokenRequestBackend, "request_user_account", return_value=account) as mock_req:
            client.cookies["bk_token"] = "valid-token"
            for _ in range(2):
                resp = client.get("/whoami")
                assert resp.status_code == HTTPStatus.OK
                assert resp.json() == {"username": "alice", "display_name": "Alice", "tenant_id": "tenant-1"}
            assert mock_req.call_count == 1
