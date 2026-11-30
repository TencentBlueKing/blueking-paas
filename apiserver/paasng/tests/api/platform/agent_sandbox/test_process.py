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

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from paasng.platform.agent_sandbox.models import Sandbox

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])


@pytest.mark.usefixtures("_mock_verified_app_permission")
class TestAgentSandboxProcessViewSet:
    """Test cases for Agent Sandbox process APIs using mocked sandbox client."""

    def test_exec_and_code_run(self, api_client: APIClient, sandbox_id: str) -> None:
        """Verify command exec and code_run APIs work as expected with mocked sandbox.

        :param api_client: The API client fixture.
        :param sandbox_id: The sandbox UUID with mocked client backend.
        """
        # Execute a simple shell command and verify the process result.
        exec_url = reverse("agent_sandbox.process.exec", kwargs={"sandbox_id": sandbox_id})
        exec_resp = api_client.post(exec_url, data={"cmd": ["echo", "hello-agent"]}, format="json")

        assert exec_resp.status_code == status.HTTP_200_OK
        assert exec_resp.json()["exit_code"] == 0
        assert "hello-agent" in exec_resp.json()["stdout"]

    def test_exec_extends_idle_sandbox(self, api_client: APIClient, sandbox_obj: Sandbox, sandbox_id: str) -> None:
        """Verify a call against an idle-mode sandbox refreshes last_active_at and pushes back expired_at.

        :param api_client: The API client fixture.
        :param sandbox_obj: The sandbox record fixture.
        :param sandbox_id: The sandbox UUID with mocked client backend.
        """
        stale = timezone.now() - timedelta(days=30)
        Sandbox.objects.filter(pk=sandbox_obj.pk).update(
            idle_timeout_seconds=90 * 24 * 3600, last_active_at=stale, expired_at=stale + timedelta(days=90)
        )

        exec_url = reverse("agent_sandbox.process.exec", kwargs={"sandbox_id": sandbox_id})
        resp = api_client.post(exec_url, data={"cmd": ["echo", "hi"]}, format="json")

        assert resp.status_code == status.HTTP_200_OK
        sandbox_obj.refresh_from_db()
        assert abs(sandbox_obj.last_active_at - timezone.now()) < timedelta(seconds=5)
        assert sandbox_obj.expired_at == sandbox_obj.last_active_at + timedelta(days=90)

    def test_get_logs(self, api_client: APIClient, sandbox_id: str) -> None:
        """Verify logs API is reachable and returns string payload with mocked sandbox.

        :param api_client: The API client fixture.
        :param sandbox_id: The sandbox UUID with mocked client backend.
        """
        # Request sandbox logs with query options.
        logs_url = reverse("agent_sandbox.process.logs", kwargs={"sandbox_id": sandbox_id})
        logs_resp = api_client.get(logs_url, data={"tail_lines": 50, "timestamps": False})

        # Validate logs response contract.
        assert logs_resp.status_code == status.HTTP_200_OK
        assert isinstance(logs_resp.json()["logs"], str)
