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

import pytest

from paasng.accessories.servicehub.exceptions import ServiceObjNotFound
from paasng.accessories.servicehub.manager import EnvVariableGroup
from paasng.platform.agent_sandbox.constants import OTEL_ADDON_SERVICE_NAME
from paasng.platform.agent_sandbox.otel import resolve_otel_env_vars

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


def _otel_service() -> mock.Mock:
    service = mock.Mock()
    service.name = OTEL_ADDON_SERVICE_NAME
    return service


def _group(service: mock.Mock, data: dict) -> EnvVariableGroup:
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
                "paasng.platform.agent_sandbox.otel.ServiceSharingManager.get_env_variable_groups",
                return_value=[],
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
                "paasng.platform.agent_sandbox.otel.ServiceSharingManager.get_env_variable_groups",
                return_value=[],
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
                "paasng.platform.agent_sandbox.otel.ServiceSharingManager.get_env_variable_groups",
                return_value=[],
            ),
            mock.patch(
                "paasng.platform.agent_sandbox.otel.mixed_service_mgr.get_env_var_groups",
                side_effect=_groups,
            ),
        ):
            assert resolve_otel_env_vars(bk_app) == {}

    def test_uses_shared_apm_credentials(self, bk_app):
        service = _otel_service()
        with (
            mock.patch(
                "paasng.platform.agent_sandbox.otel.mixed_service_mgr.find_by_name",
                return_value=service,
            ),
            mock.patch(
                "paasng.platform.agent_sandbox.otel.ServiceSharingManager.get_env_variable_groups",
                return_value=[_group(service, _OTEL_PROD_VARS)],
            ),
            mock.patch(
                "paasng.platform.agent_sandbox.otel.mixed_service_mgr.get_env_var_groups",
                return_value=[],
            ),
        ):
            result = resolve_otel_env_vars(bk_app)

        assert result["OTEL_BK_DATA_TOKEN"] == "prod-token"

    def test_lookup_failure_returns_empty(self, bk_app):
        with mock.patch(
            "paasng.platform.agent_sandbox.otel.mixed_service_mgr.find_by_name",
            side_effect=RuntimeError("servicehub unavailable"),
        ):
            assert resolve_otel_env_vars(bk_app) == {}
