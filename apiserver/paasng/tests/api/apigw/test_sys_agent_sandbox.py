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

from unittest import mock

import pytest
from django.utils import timezone
from rest_framework import status

from paasng.infras.sysapi_client.constants import ClientRole
from paasng.infras.sysapi_client.models import AuthenticatedAppAsClient, SysAPIClient
from paasng.platform.agent_sandbox.constants import SandboxDeleteSource, SandboxStatus
from paasng.platform.agent_sandbox.exceptions import SandboxError
from paasng.platform.agent_sandbox.models import Sandbox
from paasng.platform.applications.models import Application
from tests.utils.helpers import create_app

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])

NON_AIDEV_CLIENTS = ["sys_api_client", "sys_lesscode_api_client", "sys_own_app_api_client"]
NON_APP_SCOPED_MAINTAINER_CLIENTS = ["sys_api_client", "sys_lesscode_api_client", "sys_aidev_api_client"]


def _collection_url(app_code: str) -> str:
    return f"/sys/api/agent_sandbox/applications/{app_code}/sandboxes/"


def _base_url(sandbox_id: str) -> str:
    return f"/sys/api/agent_sandbox/sandboxes/{sandbox_id}"


def _app_scoped_sandbox_url(app_code: str, sandbox_id: str) -> str:
    return f"/sys/api/agent_sandbox/applications/{app_code}/sandboxes/{sandbox_id}"


def _new_sandbox(app: Application, name: str, status_val: str) -> Sandbox:
    sandbox = Sandbox.objects.new(application=app, name=name, snapshot="python:3.11-alpine", creator="test-user")
    sandbox.status = status_val
    if status_val == SandboxStatus.DELETED.value:
        sandbox.deleted_at = timezone.now()
    sandbox.save(update_fields=["status", "deleted_at"])
    return sandbox


def _bind_client_to_app(app_code: str) -> None:
    """将当前测试用的角色 110 客户端通过 AuthenticatedAppAsClient 绑定到应用"""
    client = SysAPIClient.objects.filter(
        name="test_client", role=ClientRole.NON_SYSTEM_APP_SCOPED_MAINTAINER.value
    ).get()
    AuthenticatedAppAsClient.objects.create(bk_app_code=app_code, client=client)


class TestSysListAgentSandboxes:
    """应用态查询沙箱列表接口测试"""

    def test_list_success(self, sys_aidev_api_client, ai_agent_app: Application):
        """AIDEV 可以查询 AI Agent 应用下未删除的沙箱及状态, 也可按状态筛选"""
        running = _new_sandbox(ai_agent_app, "running", SandboxStatus.RUNNING.value)
        pending = _new_sandbox(ai_agent_app, "pending", SandboxStatus.PENDING.value)
        deleted = _new_sandbox(ai_agent_app, "deleted", SandboxStatus.DELETED.value)

        resp = sys_aidev_api_client.get(_collection_url(ai_agent_app.code))

        assert resp.status_code == status.HTTP_200_OK, resp.json()
        assert [(item["uuid"], item["status"]) for item in resp.json()] == [
            (str(pending.uuid), SandboxStatus.PENDING.value),
            (str(running.uuid), SandboxStatus.RUNNING.value),
        ]

        resp = sys_aidev_api_client.get(
            _collection_url(ai_agent_app.code), data={"status": SandboxStatus.DELETED.value}
        )
        assert resp.status_code == status.HTTP_200_OK, resp.json()
        assert [item["uuid"] for item in resp.json()] == [str(deleted.uuid)]

    def test_basic_maintainer_denied(self, sys_api_client, ai_agent_app: Application):
        """BASIC_MAINTAINER 拥有部分系统 API 权限, 但不能调用仅 AIDEV 可用的接口"""
        resp = sys_api_client.get(_collection_url(ai_agent_app.code))

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "SYSAPI_CLIENT_PERM_DENIED"

    def test_non_ai_agent_app_denied(self, sys_aidev_api_client, bk_app: Application):
        """对非 AI Agent 应用调用时返回 403"""
        assert bk_app.is_ai_agent_app is False

        resp = sys_aidev_api_client.get(_collection_url(bk_app.code))

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "AI_AGENT_APP_REQUIRED"


class TestSysRetrieveAgentSandbox:
    """应用态查询单个沙箱接口测试"""

    def test_retrieve_running_sandbox(self, sys_aidev_api_client, ai_agent_app: Application):
        """AIDEV 可以查询 AI Agent 应用下未删除的沙箱详情"""
        sandbox = _new_sandbox(ai_agent_app, "retrieve-running", SandboxStatus.RUNNING.value)

        resp = sys_aidev_api_client.get(_base_url(sandbox.uuid.hex))

        assert resp.status_code == status.HTTP_200_OK, resp.json()
        data = resp.json()
        assert data["uuid"] == str(sandbox.uuid)
        assert data["name"] == sandbox.name
        assert data["status"] == SandboxStatus.RUNNING.value

    def test_retrieve_soft_deleted_sandbox(self, sys_aidev_api_client, ai_agent_app: Application):
        """已软删除的沙箱仍返回 200, status 为 deleted"""
        sandbox = _new_sandbox(ai_agent_app, "retrieve-deleted", SandboxStatus.DELETED.value)
        assert sandbox.deleted_at is not None

        resp = sys_aidev_api_client.get(_base_url(sandbox.uuid.hex))

        assert resp.status_code == status.HTTP_200_OK, resp.json()
        assert resp.json()["status"] == SandboxStatus.DELETED.value

    def test_retrieve_not_found(self, sys_aidev_api_client, ai_agent_app: Application):
        """不存在的沙箱 UUID 返回 404"""
        resp = sys_aidev_api_client.get(_base_url("00000000000000000000000000000000"))

        assert resp.status_code == status.HTTP_404_NOT_FOUND

    def test_retrieve_does_not_touch_active(self, sys_aidev_api_client, ai_agent_app: Application):
        """查询不刷新 last_active_at, 不延长闲置回收期限"""
        sandbox = _new_sandbox(ai_agent_app, "retrieve-no-touch", SandboxStatus.RUNNING.value)
        last_active_before = sandbox.last_active_at
        expired_before = sandbox.expired_at
        assert last_active_before is not None

        resp = sys_aidev_api_client.get(_base_url(sandbox.uuid.hex))

        assert resp.status_code == status.HTTP_200_OK, resp.json()

        sandbox.refresh_from_db()
        assert sandbox.last_active_at == last_active_before
        assert sandbox.expired_at == expired_before

    def test_non_ai_agent_app_denied(self, sys_aidev_api_client, bk_app: Application):
        """对非 AI Agent 应用的沙箱调用时返回 403"""
        assert bk_app.is_ai_agent_app is False
        sandbox = _new_sandbox(bk_app, "retrieve-denied", SandboxStatus.RUNNING.value)

        resp = sys_aidev_api_client.get(_base_url(sandbox.uuid.hex))

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "AI_AGENT_APP_REQUIRED"

    def test_basic_maintainer_denied(self, sys_api_client, ai_agent_app: Application):
        """BASIC_MAINTAINER 不能调用仅 AIDEV 可用的接口"""
        sandbox = _new_sandbox(ai_agent_app, "retrieve-perm", SandboxStatus.RUNNING.value)

        resp = sys_api_client.get(_base_url(sandbox.uuid.hex))

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "SYSAPI_CLIENT_PERM_DENIED"


class TestSysDestroyAgentSandbox:
    """应用态删除沙箱接口测试"""

    def _destroy(self, client, sandbox: Sandbox):
        """请求删除接口并 mock 底层删除, 返回响应与 delete_sandbox 的 mock"""
        with mock.patch("paasng.platform.agent_sandbox.views.sys_api.delete_sandbox") as mock_delete:
            resp = client.delete(_base_url(sandbox.uuid.hex))
        return resp, mock_delete

    def test_destroy_success(self, sys_aidev_api_client, ai_agent_app: Application):
        """AIDEV 可以删除未删除的沙箱, delete_source 记为 SYSTEM"""
        sandbox = _new_sandbox(ai_agent_app, "to-destroy", SandboxStatus.RUNNING.value)

        resp, mock_delete = self._destroy(sys_aidev_api_client, sandbox)

        assert resp.status_code == status.HTTP_204_NO_CONTENT
        mock_delete.assert_called_once_with(sandbox, delete_source=SandboxDeleteSource.SYSTEM)

    def test_destroy_sandbox_of_any_app(self, sys_aidev_api_client, bk_app: Application):
        """应用态接口可删除任意应用下的沙箱"""
        assert bk_app.is_ai_agent_app is False
        sandbox = _new_sandbox(bk_app, "any-app-sbx", SandboxStatus.RUNNING.value)

        resp, mock_delete = self._destroy(sys_aidev_api_client, sandbox)

        assert resp.status_code == status.HTTP_204_NO_CONTENT
        mock_delete.assert_called_once_with(sandbox, delete_source=SandboxDeleteSource.SYSTEM)

    def test_destroy_already_deleted_or_not_found(self, sys_aidev_api_client, ai_agent_app: Application):
        """已软删除的沙箱与不存在的 UUID 都返回 404"""
        sandbox = _new_sandbox(ai_agent_app, "already-deleted", SandboxStatus.DELETED.value)

        resp = sys_aidev_api_client.delete(_base_url(sandbox.uuid.hex))
        assert resp.status_code == status.HTTP_404_NOT_FOUND

        resp = sys_aidev_api_client.delete(_base_url("00000000000000000000000000000000"))
        assert resp.status_code == status.HTTP_404_NOT_FOUND

    def test_destroy_failed(self, sys_aidev_api_client, ai_agent_app: Application):
        """底层删除失败时返回统一的删除失败错误码"""
        sandbox = _new_sandbox(ai_agent_app, "destroy-fail", SandboxStatus.RUNNING.value)

        with mock.patch(
            "paasng.platform.agent_sandbox.views.sys_api.delete_sandbox",
            side_effect=SandboxError("failed to delete sandbox"),
        ):
            resp = sys_aidev_api_client.delete(_base_url(sandbox.uuid.hex))

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.json()["code"] == "AGENT_SANDBOX_DELETE_FAILED"

    @pytest.mark.parametrize("client_fixture", NON_AIDEV_CLIENTS)
    def test_non_aidev_client_denied(
        self, client_fixture: str, request: pytest.FixtureRequest, ai_agent_app: Application
    ):
        """非 AIDEV 调用方 (含 BASIC_MAINTAINER / LESSCODE / NON_SYSTEM_APP_SCOPED_MAINTAINER) 返回 403"""
        client = request.getfixturevalue(client_fixture)
        sandbox = _new_sandbox(ai_agent_app, "perm-denied", SandboxStatus.RUNNING.value)

        resp = client.delete(_base_url(sandbox.uuid.hex))

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "SYSAPI_CLIENT_PERM_DENIED"


class TestSysAppScopedCreateAgentSandbox:
    """应用身份角色创建沙箱接口测试 (仅 NON_SYSTEM_APP_SCOPED_MAINTAINER 可调用, 且只能为自身应用创建)"""

    def _create(self, client, app: Application, data: dict | None = None, *, caller_app_code: str | None = None):
        """请求创建接口并 mock 底层创建, 返回响应与 create_sandbox 的 mock.

        :param caller_app_code: 模拟网关认证的来源应用 (request.app), 默认与路径 app.code 一致.
        """
        with (
            mock.patch(
                "paasng.platform.agent_sandbox.views.creation.create_sandbox",
                return_value=Sandbox.objects.new(application=app, name="created", snapshot="python:3.11-alpine"),
            ) as mock_create,
            mock.patch(
                "paasng.platform.applications.mixins.get_verified_app_code_from_request",
                return_value=caller_app_code or app.code,
            ),
        ):
            resp = client.post(_collection_url(app.code), data=data or {}, format="json")
        return resp, mock_create

    def test_create_success(self, sys_own_app_api_client, bk_app: Application):
        """自身应用管理角色 (应用身份, 经网关应用认证) 可以为自己 (路径 app_code == 鉴权 app) 创建沙箱"""
        assert bk_app.is_ai_agent_app is False
        _bind_client_to_app(bk_app.code)

        resp, mock_create = self._create(sys_own_app_api_client, bk_app, {"name": "dbm-sbx"})

        assert resp.status_code == status.HTTP_201_CREATED, resp.json()
        assert resp.json()["name"] == "created"
        assert mock_create.call_args.kwargs["application"] == bk_app
        # 应用态没有用户身份, creator 留空
        assert mock_create.call_args.kwargs["creator"] is None

    def test_create_requires_gateway_app_auth(self, sys_own_app_api_client, bk_app: Application):
        """自身应用管理角色是应用身份角色; 仅通过 SysAPIClient private token 认证 (无网关应用认证) 时不成立."""
        with mock.patch("paasng.platform.agent_sandbox.views.creation.create_sandbox") as mock_create:
            resp = sys_own_app_api_client.post(_collection_url(bk_app.code), data={}, format="json")

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "SYSAPI_CLIENT_PERM_DENIED"
        mock_create.assert_not_called()

    def test_create_rejects_borrowed_private_token(self, sys_own_app_api_client, bk_app: Application):
        """应用 B 的网关身份 + 绑定到应用 A 的角色 110 客户端私有令牌, 主体不一致时拒绝"""
        app_a = create_app()
        # 应用 A 绑定了当前角色 110 客户端; 应用 B 仅绑定了自己的 BASIC_READER 客户端
        _bind_client_to_app(app_a.code)
        other_client = SysAPIClient.objects.create(
            name=f"authed-app-{bk_app.code}", role=ClientRole.BASIC_READER.value
        )
        AuthenticatedAppAsClient.objects.create(bk_app_code=bk_app.code, client=other_client)

        # 请求携带 A 客户端的私有令牌, 但网关应用身份与路径应用都是 B
        resp, mock_create = self._create(sys_own_app_api_client, bk_app)

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "SYSAPI_CLIENT_PERM_DENIED"
        mock_create.assert_not_called()

    def test_create_for_other_app_denied(self, sys_own_app_api_client, bk_app: Application):
        """自身应用管理角色只能为自己名下的应用创建沙箱, 鉴权 app 与路径 app_code 不一致时返回 403"""
        resp, mock_create = self._create(sys_own_app_api_client, bk_app, caller_app_code="another-app")

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "SYSAPI_CLIENT_PERM_DENIED"
        mock_create.assert_not_called()

    @pytest.mark.parametrize("client_fixture", NON_APP_SCOPED_MAINTAINER_CLIENTS)
    def test_non_app_scoped_maintainer_client_denied(
        self, client_fixture: str, request: pytest.FixtureRequest, bk_app: Application
    ):
        """非 NON_SYSTEM_APP_SCOPED_MAINTAINER 调用方 (含 AIDEV / BASIC_MAINTAINER / LESSCODE) 返回 403"""
        client = request.getfixturevalue(client_fixture)

        resp = client.post(_collection_url(bk_app.code), data={}, format="json")

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "SYSAPI_CLIENT_PERM_DENIED"


class TestSysAppScopedDestroyAgentSandbox:
    """应用身份角色销毁沙箱接口测试 (仅 NON_SYSTEM_APP_SCOPED_MAINTAINER 可调用, 且只能删除自己应用的沙箱)"""

    def _destroy(self, client, sandbox: Sandbox, *, caller_app_code: str, app_code: str):
        """请求平台销毁接口并 mock 底层删除, 返回响应与 delete_sandbox 的 mock.

        :param caller_app_code: 模拟网关认证的来源应用 (request.app).
        :param app_code: 路径中的应用 code.
        """
        with (
            mock.patch("paasng.platform.agent_sandbox.views.sys_api.delete_sandbox") as mock_delete,
            mock.patch(
                "paasng.platform.applications.mixins.get_verified_app_code_from_request",
                return_value=caller_app_code,
            ),
        ):
            resp = client.delete(_app_scoped_sandbox_url(app_code, sandbox.uuid.hex))
        return resp, mock_delete

    def test_destroy_success(self, sys_own_app_api_client, bk_app: Application):
        """自身应用管理角色 (应用身份, 经网关应用认证) 可以销毁自己应用名下的沙箱"""
        _bind_client_to_app(bk_app.code)
        sandbox = _new_sandbox(bk_app, "to-destroy", SandboxStatus.RUNNING.value)

        resp, mock_delete = self._destroy(
            sys_own_app_api_client, sandbox, caller_app_code=bk_app.code, app_code=bk_app.code
        )

        assert resp.status_code == status.HTTP_204_NO_CONTENT
        mock_delete.assert_called_once_with(sandbox, delete_source=SandboxDeleteSource.SYSTEM)

    def test_destroy_sandbox_of_other_app_denied(self, sys_own_app_api_client, bk_app: Application):
        """沙箱不归属路径应用时返回 404, 即使网关应用身份与路径应用一致"""
        _bind_client_to_app(bk_app.code)
        app_a = create_app()
        sandbox = _new_sandbox(app_a, "other-app-sbx", SandboxStatus.RUNNING.value)

        resp, mock_delete = self._destroy(
            sys_own_app_api_client, sandbox, caller_app_code=bk_app.code, app_code=bk_app.code
        )

        assert resp.status_code == status.HTTP_404_NOT_FOUND
        mock_delete.assert_not_called()

    def test_destroy_already_deleted_or_not_found(self, sys_own_app_api_client, bk_app: Application):
        """已软删除的沙箱与不存在的 UUID 都返回 404"""
        _bind_client_to_app(bk_app.code)
        sandbox = _new_sandbox(bk_app, "already-deleted", SandboxStatus.DELETED.value)

        with mock.patch(
            "paasng.platform.applications.mixins.get_verified_app_code_from_request",
            return_value=bk_app.code,
        ):
            resp = sys_own_app_api_client.delete(_app_scoped_sandbox_url(bk_app.code, sandbox.uuid.hex))
            assert resp.status_code == status.HTTP_404_NOT_FOUND

            resp = sys_own_app_api_client.delete(_app_scoped_sandbox_url(bk_app.code, "0" * 32))
            assert resp.status_code == status.HTTP_404_NOT_FOUND

    def test_destroy_failed(self, sys_own_app_api_client, bk_app: Application):
        """底层删除失败时返回统一的删除失败错误码"""
        _bind_client_to_app(bk_app.code)
        sandbox = _new_sandbox(bk_app, "destroy-fail", SandboxStatus.RUNNING.value)

        with (
            mock.patch(
                "paasng.platform.agent_sandbox.views.sys_api.delete_sandbox",
                side_effect=SandboxError("failed to delete sandbox"),
            ),
            mock.patch(
                "paasng.platform.applications.mixins.get_verified_app_code_from_request",
                return_value=bk_app.code,
            ),
        ):
            resp = sys_own_app_api_client.delete(_app_scoped_sandbox_url(bk_app.code, sandbox.uuid.hex))

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.json()["code"] == "AGENT_SANDBOX_DELETE_FAILED"

    def test_destroy_requires_gateway_app_auth(self, sys_own_app_api_client, bk_app: Application):
        """仅通过 SysAPIClient private token 认证 (无网关应用认证) 时返回 403"""
        sandbox = _new_sandbox(bk_app, "no-gateway-auth", SandboxStatus.RUNNING.value)

        with mock.patch("paasng.platform.agent_sandbox.views.sys_api.delete_sandbox") as mock_delete:
            resp = sys_own_app_api_client.delete(_app_scoped_sandbox_url(bk_app.code, sandbox.uuid.hex))

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "SYSAPI_CLIENT_PERM_DENIED"
        mock_delete.assert_not_called()

    def test_destroy_for_other_caller_app_denied(self, sys_own_app_api_client, bk_app: Application):
        """网关认证应用与路径 app_code 不一致时返回 403"""
        _bind_client_to_app(bk_app.code)
        sandbox = _new_sandbox(bk_app, "caller-mismatch", SandboxStatus.RUNNING.value)

        resp, mock_delete = self._destroy(
            sys_own_app_api_client, sandbox, caller_app_code="another-app", app_code=bk_app.code
        )

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "SYSAPI_CLIENT_PERM_DENIED"
        mock_delete.assert_not_called()

    def test_destroy_rejects_borrowed_private_token(self, sys_own_app_api_client, bk_app: Application):
        """应用 B 的网关身份 + 绑定到应用 A 的角色 110 客户端私有令牌, 主体不一致时拒绝"""
        app_a = create_app()
        _bind_client_to_app(app_a.code)
        other_client = SysAPIClient.objects.create(
            name=f"authed-app-{bk_app.code}", role=ClientRole.BASIC_READER.value
        )
        AuthenticatedAppAsClient.objects.create(bk_app_code=bk_app.code, client=other_client)
        sandbox = _new_sandbox(bk_app, "borrowed-token", SandboxStatus.RUNNING.value)

        resp, mock_delete = self._destroy(
            sys_own_app_api_client, sandbox, caller_app_code=bk_app.code, app_code=bk_app.code
        )

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "SYSAPI_CLIENT_PERM_DENIED"
        mock_delete.assert_not_called()

    @pytest.mark.parametrize("client_fixture", NON_APP_SCOPED_MAINTAINER_CLIENTS)
    def test_non_app_scoped_maintainer_client_denied(
        self, client_fixture: str, request: pytest.FixtureRequest, bk_app: Application
    ):
        """非 NON_SYSTEM_APP_SCOPED_MAINTAINER 调用方 (含 AIDEV / BASIC_MAINTAINER / LESSCODE) 返回 403"""
        client = request.getfixturevalue(client_fixture)
        sandbox = _new_sandbox(bk_app, "perm-denied", SandboxStatus.RUNNING.value)

        with mock.patch("paasng.platform.agent_sandbox.views.sys_api.delete_sandbox") as mock_delete:
            resp = client.delete(_app_scoped_sandbox_url(bk_app.code, sandbox.uuid.hex))

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "SYSAPI_CLIENT_PERM_DENIED"
        mock_delete.assert_not_called()
