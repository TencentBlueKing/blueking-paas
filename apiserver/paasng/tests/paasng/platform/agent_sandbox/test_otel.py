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

from datetime import datetime
from unittest import mock
from uuid import uuid4

import pytest

from paasng.accessories.servicehub.exceptions import ServiceObjNotFound
from paasng.accessories.servicehub.manager import EnvVariableGroup, SharedServiceInfo, mixed_service_mgr
from paasng.accessories.servicehub.services import ServiceObj
from paasng.accessories.servicehub.sharing import ServiceSharingManager
from paasng.platform.agent_sandbox.constants import OTEL_ADDON_SERVICE_NAME
from paasng.platform.agent_sandbox.otel import resolve_otel_env_vars
from tests.utils.mocks.services import create_local_mysql_service, provision_with_credentials

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])

_OTEL_PROD_VARS = {
    "OTEL_TRACE": True,
    "OTEL_SAMPLER": "parentbased_always_on",
    "OTEL_BK_DATA_TOKEN": "prod-token",
    "OTEL_GRPC_URL": "http://bk-report.example.com:4317",
}
_OTEL_STAG_VARS = {
    "OTEL_TRACE": True,
    "OTEL_SAMPLER": "parentbased_always_on",
    "OTEL_BK_DATA_TOKEN": "stag-token",
    "OTEL_GRPC_URL": "http://bk-report.example.com:4317",
}


def _otel_service() -> ServiceObj:
    return ServiceObj(uuid=str(uuid4()), name=OTEL_ADDON_SERVICE_NAME, logo="", is_visible=True)


def _group(service: ServiceObj, data: dict) -> EnvVariableGroup:
    return EnvVariableGroup(service=service, data=data, created_at=datetime(2026, 1, 1))


class TestResolveOtelEnvVars:
    def test_returns_empty_when_service_not_registered(self, bk_app):
        with mock.patch(
            "paasng.platform.agent_sandbox.otel.mixed_service_mgr.find_by_name",
            side_effect=ServiceObjNotFound("missing"),
        ):
            assert resolve_otel_env_vars(bk_app) == {}

    def test_returns_empty_when_apm_not_provisioned(self, bk_app):
        service = _otel_service()
        with (
            mock.patch(
                "paasng.platform.agent_sandbox.otel.mixed_service_mgr.find_by_name",
                return_value=service,
            ),
            mock.patch(
                "paasng.platform.agent_sandbox.otel.mixed_service_mgr.get_env_var_groups",
                return_value=[],
            ),
        ):
            assert resolve_otel_env_vars(bk_app) == {}

    def test_uses_prod_credentials(self, bk_app, bk_prod_env, bk_stag_env):
        service = _otel_service()

        def _groups(engine_app, service=None, filter_enabled=False):
            if engine_app == bk_prod_env.engine_app:
                return [_group(service, _OTEL_PROD_VARS)]
            if engine_app == bk_stag_env.engine_app:
                return [_group(service, _OTEL_STAG_VARS)]
            return []

        with (
            mock.patch(
                "paasng.platform.agent_sandbox.otel.mixed_service_mgr.find_by_name",
                return_value=service,
            ),
            mock.patch(
                "paasng.platform.agent_sandbox.otel.mixed_service_mgr.get_env_var_groups",
                side_effect=_groups,
            ),
        ):
            result = resolve_otel_env_vars(bk_app)

        assert result["OTEL_BK_DATA_TOKEN"] == "prod-token"
        assert result["OTEL_TRACE"] == "true"
        assert result["OTEL_SAMPLER"] == "parentbased_always_on"
        assert result["OTEL_GRPC_URL"] == "http://bk-report.example.com:4317"

    def test_ignores_stag_when_prod_has_no_instance(self, bk_app, bk_prod_env, bk_stag_env):
        service = _otel_service()

        def _groups(engine_app, service=None, filter_enabled=False):
            if engine_app == bk_stag_env.engine_app:
                return [_group(service, _OTEL_STAG_VARS)]
            return []

        with (
            mock.patch(
                "paasng.platform.agent_sandbox.otel.mixed_service_mgr.find_by_name",
                return_value=service,
            ),
            mock.patch(
                "paasng.platform.agent_sandbox.otel.mixed_service_mgr.get_env_var_groups",
                side_effect=_groups,
            ),
        ):
            assert resolve_otel_env_vars(bk_app) == {}

    def test_uses_shared_apm_credentials(self, bk_app, bk_module, bk_module_2):
        service = _otel_service()
        shared_info = SharedServiceInfo(service=service, module=bk_module, ref_module=bk_module_2)
        with (
            mock.patch.object(mixed_service_mgr, "find_by_name", return_value=service),
            mock.patch.object(ServiceSharingManager, "get_shared_info", return_value=shared_info) as get_shared_info,
            mock.patch.object(mixed_service_mgr, "get_env_vars", return_value=_OTEL_PROD_VARS) as get_env_vars,
        ):
            result = resolve_otel_env_vars(bk_app)

        get_shared_info.assert_called_once_with(service)
        get_env_vars.assert_called_once_with(
            bk_module_2.get_envs("prod").engine_app, service=service, filter_enabled=True
        )
        assert result["OTEL_BK_DATA_TOKEN"] == "prod-token"

    def test_ignores_unrelated_shared_service_failure(self, bk_app, bk_module, bk_module_2, bk_prod_env):
        """默认模块直绑 APM 时，不应读取其他共享服务的凭据。"""
        mysql = create_local_mysql_service()
        provision_with_credentials(bk_module_2, mysql, credentials={"MYSQL_HOST": "mysql.example.com"})
        ServiceSharingManager(bk_module).create(mysql, bk_module_2)
        otel = _otel_service()

        def _groups(engine_app, service=None, filter_enabled=False):
            if service == mysql:
                raise TimeoutError("shared MySQL timed out")
            return [_group(otel, _OTEL_PROD_VARS)]

        with (
            mock.patch.object(mixed_service_mgr, "find_by_name", return_value=otel),
            mock.patch.object(mixed_service_mgr, "get_env_var_groups", side_effect=_groups) as get_groups,
        ):
            result = resolve_otel_env_vars(bk_app)

        assert result["OTEL_BK_DATA_TOKEN"] == "prod-token"
        get_groups.assert_called_once_with(bk_prod_env.engine_app, service=otel, filter_enabled=True)

    def test_lookup_failure_returns_empty(self, bk_app):
        with mock.patch(
            "paasng.platform.agent_sandbox.otel.mixed_service_mgr.find_by_name",
            side_effect=RuntimeError("servicehub unavailable"),
        ):
            assert resolve_otel_env_vars(bk_app) == {}
