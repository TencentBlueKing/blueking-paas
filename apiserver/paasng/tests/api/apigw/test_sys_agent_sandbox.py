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

import pytest
from django.utils import timezone
from rest_framework import status

from paasng.platform.agent_sandbox.constants import SandboxStatus
from paasng.platform.agent_sandbox.models import Sandbox
from paasng.platform.applications.models import Application

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])


def _list_url(app_code: str) -> str:
    return f"/sys/api/agent_sandbox/applications/{app_code}/sandboxes/"


def _new_sandbox(app: Application, name: str, status_val: str) -> Sandbox:
    sandbox = Sandbox.objects.new(application=app, name=name, snapshot="python:3.11-alpine", creator="test-user")
    sandbox.status = status_val
    if status_val == SandboxStatus.DELETED.value:
        sandbox.deleted_at = timezone.now()
    sandbox.save(update_fields=["status", "deleted_at"])
    return sandbox


class TestSysListAgentSandboxes:
    """应用态查询沙箱列表接口测试"""

    def test_list_success(self, sys_aidev_api_client, ai_agent_app: Application):
        """AIDEV 可以查询 AI Agent 应用下未删除的沙箱及状态, 也可按状态筛选"""
        running = _new_sandbox(ai_agent_app, "running", SandboxStatus.RUNNING.value)
        pending = _new_sandbox(ai_agent_app, "pending", SandboxStatus.PENDING.value)
        deleted = _new_sandbox(ai_agent_app, "deleted", SandboxStatus.DELETED.value)

        resp = sys_aidev_api_client.get(_list_url(ai_agent_app.code))

        assert resp.status_code == status.HTTP_200_OK, resp.json()
        assert [(item["uuid"], item["status"]) for item in resp.json()] == [
            (str(pending.uuid), SandboxStatus.PENDING.value),
            (str(running.uuid), SandboxStatus.RUNNING.value),
        ]

        resp = sys_aidev_api_client.get(_list_url(ai_agent_app.code), data={"status": SandboxStatus.DELETED.value})
        assert resp.status_code == status.HTTP_200_OK, resp.json()
        assert [item["uuid"] for item in resp.json()] == [str(deleted.uuid)]

    def test_basic_maintainer_denied(self, sys_api_client, ai_agent_app: Application):
        """BASIC_MAINTAINER 拥有部分系统 API 权限, 但不能调用仅 AIDEV 可用的接口"""
        resp = sys_api_client.get(_list_url(ai_agent_app.code))

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "SYSAPI_CLIENT_PERM_DENIED"

    def test_non_ai_agent_app_denied(self, sys_aidev_api_client, bk_app: Application):
        """对非 AI Agent 应用调用时返回 403"""
        assert bk_app.is_ai_agent_app is False

        resp = sys_aidev_api_client.get(_list_url(bk_app.code))

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "AI_AGENT_APP_REQUIRED"
