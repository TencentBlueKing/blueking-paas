# -*- coding: utf-8 -*-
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

"""开发者中心页面以登录态调用的 Agent Sandbox 端点。"""

import uuid
from datetime import timedelta
from typing import Iterator
from unittest import mock

import pytest
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from paasng.platform.agent_sandbox.constants import SandboxStatus
from paasng.platform.agent_sandbox.entities import WebConsoleSession
from paasng.platform.agent_sandbox.exceptions import SandboxWebConsoleError
from paasng.platform.agent_sandbox.models import Sandbox
from paasng.platform.applications.models import Application
from tests.utils.auth import create_user

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])


def _list_url(app: Application) -> str:
    return reverse("agent_sandbox.console.sandboxes", kwargs={"code": app.code})


def _webconsole_url(app: Application, sandbox_id) -> str:
    return reverse("agent_sandbox.console.sandboxes.webconsole", kwargs={"code": app.code, "sandbox_id": sandbox_id})


@pytest.fixture()
def outsider_client() -> APIClient:
    """已登录但不是应用成员的用户。"""
    client = APIClient()
    client.force_authenticate(user=create_user())
    return client


@pytest.fixture()
def running_sandbox(sandbox_obj: Sandbox) -> Sandbox:
    """运行中的沙箱。"""
    sandbox_obj.status = SandboxStatus.RUNNING.value
    sandbox_obj.save(update_fields=["status"])
    return sandbox_obj


@pytest.fixture()
def mock_open_webconsole() -> Iterator[mock.MagicMock]:
    """Mock 掉创建会话的领域函数，它需要真实集群和 BCS。"""
    with mock.patch("paasng.platform.agent_sandbox.views.api.open_sandbox_webconsole") as m:
        m.return_value = WebConsoleSession(session_id="s-1", web_console_url="https://bcs.example.com/s-1")
        yield m


class TestList:
    def test_list(self, api_client: APIClient, bk_app: Application, running_sandbox: Sandbox):
        resp = api_client.get(_list_url(bk_app), data={"status": SandboxStatus.RUNNING.value})

        assert resp.status_code == status.HTTP_200_OK
        assert [item["uuid"] for item in resp.json()] == [str(running_sandbox.uuid)]

    def test_outsider_forbidden(self, outsider_client: APIClient, bk_app: Application, sandbox_obj: Sandbox):
        resp = outsider_client.get(_list_url(bk_app))

        assert resp.status_code == status.HTTP_403_FORBIDDEN


class TestWebConsole:
    def test_success(
        self,
        api_client: APIClient,
        bk_app: Application,
        bk_user,
        running_sandbox: Sandbox,
        mock_open_webconsole: mock.MagicMock,
    ):
        last_active_at = timezone.now() - timedelta(hours=1)
        running_sandbox.last_active_at = last_active_at
        running_sandbox.save(update_fields=["last_active_at"])

        resp = api_client.post(_webconsole_url(bk_app, running_sandbox.uuid))

        assert resp.status_code == status.HTTP_200_OK
        assert resp.json() == {"session_id": "s-1", "web_console_url": "https://bcs.example.com/s-1"}
        assert mock_open_webconsole.call_args.kwargs["operator"] == bk_user.username
        running_sandbox.refresh_from_db()
        assert running_sandbox.last_active_at == last_active_at

    def test_get_not_allowed(
        self, api_client: APIClient, bk_app: Application, running_sandbox: Sandbox, mock_open_webconsole
    ):
        resp = api_client.get(_webconsole_url(bk_app, running_sandbox.uuid))

        assert resp.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
        mock_open_webconsole.assert_not_called()

    def test_not_running(self, api_client: APIClient, bk_app: Application, sandbox_obj: Sandbox):
        resp = api_client.post(_webconsole_url(bk_app, sandbox_obj.uuid))

        assert resp.status_code == status.HTTP_409_CONFLICT
        assert resp.json()["code"] == "AGENT_SANDBOX_NOT_RUNNING"

    def test_bcs_failed(
        self,
        api_client: APIClient,
        bk_app: Application,
        running_sandbox: Sandbox,
        mock_open_webconsole: mock.MagicMock,
    ):
        mock_open_webconsole.side_effect = SandboxWebConsoleError("internal info", detail="no permission")

        resp = api_client.post(_webconsole_url(bk_app, running_sandbox.uuid))

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        body = resp.json()
        assert body["code"] == "AGENT_SANDBOX_WEB_CONSOLE_FAILED"
        assert "no permission" in body["detail"]
        assert "internal info" not in body["detail"]

    def test_sandbox_of_other_app(self, api_client: APIClient, bk_app: Application, mock_open_webconsole):
        resp = api_client.post(_webconsole_url(bk_app, uuid.uuid4()))

        assert resp.status_code == status.HTTP_404_NOT_FOUND
        mock_open_webconsole.assert_not_called()

    def test_outsider_forbidden(
        self, outsider_client: APIClient, bk_app: Application, running_sandbox: Sandbox, mock_open_webconsole
    ):
        resp = outsider_client.post(_webconsole_url(bk_app, running_sandbox.uuid))

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        mock_open_webconsole.assert_not_called()
