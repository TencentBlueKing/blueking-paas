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

from typing import Iterator
from unittest import mock

import pytest

from paas_wl.bk_app.agent_sandbox.constants import SANDBOX_MAIN_CONTAINER_NAME
from paas_wl.bk_app.agent_sandbox.kres_entities import AgentSandboxKresApp
from paasng.platform.agent_sandbox.constants import SandboxStatus
from paasng.platform.agent_sandbox.entities import WebConsoleSession
from paasng.platform.agent_sandbox.exceptions import SandboxNotRunning, SandboxWebConsoleError
from paasng.platform.agent_sandbox.models import Sandbox
from paasng.platform.agent_sandbox.sandbox import KubernetesSandbox, open_sandbox_webconsole

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])

POD_NAME = "sbx-pod"


@pytest.fixture()
def bcs_cluster() -> mock.MagicMock:
    """A cluster registered in BCS."""
    return mock.MagicMock(bcs_cluster_id="BCS-K8S-001", bcs_project_id="proj-001")


@pytest.fixture()
def _setup_k8s(stub_k8s_sandbox: KubernetesSandbox, bcs_cluster: mock.MagicMock, settings) -> Iterator[None]:
    """Mock the cluster lookup and Pod name resolution, which require a real cluster."""
    settings.ENABLE_BCS = True
    with (
        mock.patch("paasng.platform.agent_sandbox.sandbox.Cluster.objects.get", return_value=bcs_cluster),
        mock.patch.object(AgentSandboxKresApp, "get_kube_api_client"),
        mock.patch.object(stub_k8s_sandbox, "_resolve_pod_name", return_value=POD_NAME),
    ):
        yield


@pytest.fixture()
def bcs_client() -> Iterator[mock.MagicMock]:
    """The BCS client instance used by the sandbox."""
    with mock.patch("paasng.platform.agent_sandbox.sandbox.bcs_client_cls") as client_cls:
        yield client_cls.return_value


@pytest.mark.usefixtures("_setup_k8s")
class TestCreateWebConsole:
    def test_success(self, stub_k8s_sandbox: KubernetesSandbox, bcs_client: mock.MagicMock):
        bcs_client.create_web_console_sessions.return_value = {
            "code": 0,
            "data": {"session_id": "s-1", "web_console_url": "https://bcs.example.com/s-1"},
        }

        session = stub_k8s_sandbox.create_webconsole("admin")

        assert session == WebConsoleSession(session_id="s-1", web_console_url="https://bcs.example.com/s-1")
        kwargs = bcs_client.create_web_console_sessions.call_args.kwargs
        assert kwargs["json"] == {
            "namespace": stub_k8s_sandbox.namespace,
            "pod_name": POD_NAME,
            "container_name": SANDBOX_MAIN_CONTAINER_NAME,
            "command": "sh",
            "operator": "admin",
        }
        assert kwargs["path_params"]["cluster_id"] == "BCS-K8S-001"
        assert kwargs["path_params"]["project_id_or_code"] == "proj-001"

    def test_cluster_not_in_bcs(
        self, stub_k8s_sandbox: KubernetesSandbox, bcs_cluster: mock.MagicMock, bcs_client: mock.MagicMock
    ):
        bcs_cluster.bcs_cluster_id = None

        with pytest.raises(SandboxWebConsoleError) as exc_info:
            stub_k8s_sandbox.create_webconsole("admin")

        assert exc_info.value.detail
        bcs_client.create_web_console_sessions.assert_not_called()

    def test_bcs_disabled(self, stub_k8s_sandbox: KubernetesSandbox, bcs_client: mock.MagicMock, settings):
        settings.ENABLE_BCS = False

        with pytest.raises(SandboxWebConsoleError):
            stub_k8s_sandbox.create_webconsole("admin")
        bcs_client.create_web_console_sessions.assert_not_called()

    def test_bcs_returns_error(self, stub_k8s_sandbox: KubernetesSandbox, bcs_client: mock.MagicMock):
        bcs_client.create_web_console_sessions.return_value = {"code": 40001, "message": "no permission"}

        with pytest.raises(SandboxWebConsoleError) as exc_info:
            stub_k8s_sandbox.create_webconsole("admin")

        assert exc_info.value.detail == "no permission"

    def test_bcs_request_failed(self, stub_k8s_sandbox: KubernetesSandbox, bcs_client: mock.MagicMock):
        bcs_client.create_web_console_sessions.side_effect = RuntimeError("connection refused")

        with pytest.raises(SandboxWebConsoleError):
            stub_k8s_sandbox.create_webconsole("admin")

    def test_bcs_response_missing_url(self, stub_k8s_sandbox: KubernetesSandbox, bcs_client: mock.MagicMock):
        bcs_client.create_web_console_sessions.return_value = {"code": 0, "data": {"session_id": "s-1"}}

        with pytest.raises(SandboxWebConsoleError):
            stub_k8s_sandbox.create_webconsole("admin")


class TestOpenSandboxWebConsole:
    @pytest.fixture()
    def sandbox_obj(self, bk_app) -> Sandbox:
        """A sandbox record without real K8s resources."""
        return Sandbox.objects.new(application=bk_app, name="sbx-console", snapshot="python:3.11", creator="admin")

    def test_not_running(self, sandbox_obj: Sandbox):
        with (
            mock.patch("paasng.platform.agent_sandbox.sandbox.get_sandbox_client") as get_client,
            pytest.raises(SandboxNotRunning),
        ):
            open_sandbox_webconsole(sandbox_obj, "admin")
        get_client.assert_not_called()

    def test_running(self, sandbox_obj: Sandbox):
        sandbox_obj.status = SandboxStatus.RUNNING.value
        sandbox_obj.save(update_fields=["status"])
        session = WebConsoleSession(session_id="s-1", web_console_url="https://bcs.example.com/s-1")

        with mock.patch("paasng.platform.agent_sandbox.sandbox.get_sandbox_client") as get_client:
            get_client.return_value.create_webconsole.return_value = session
            assert open_sandbox_webconsole(sandbox_obj, "admin") == session

        get_client.return_value.create_webconsole.assert_called_once_with("admin")
