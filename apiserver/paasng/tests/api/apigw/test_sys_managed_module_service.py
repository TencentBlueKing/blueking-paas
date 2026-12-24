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

"""AppSpark 发布时为自己管理的应用默认模块绑定增强服务的接口测试。"""

from unittest import mock

import pytest
from django_dynamic_fixture import G
from rest_framework import status

from paasng.accessories.servicehub.binding_policy.manager import SvcBindingPolicyManager
from paasng.accessories.servicehub.exceptions import BindServicePlanError, ServiceDisallowedError, ServiceObjNotFound
from paasng.accessories.servicehub.manager import mixed_service_mgr
from paasng.accessories.servicehub.services import ServiceInstanceObj, ServiceObj
from paasng.accessories.services.models import Plan, Service, ServiceCategory
from paasng.platform.applications.models import Application
from paasng.platform.modules.constants import SourceOrigin
from paasng.platform.modules.models import Module
from tests.utils.basic import generate_random_string

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])


def _url(app_code: str, module_name: str, service_name: str) -> str:
    return f"/sys/api/bkapps/applications/{app_code}/modules/{module_name}/service_bindings/{service_name}/"


def _credentials_url(app_code: str, module_name: str, service_name: str, environment: str = "prod") -> str:
    return (
        f"/sys/api/bkapps/applications/{app_code}/modules/{module_name}"
        f"/envs/{environment}/service_bindings/{service_name}/"
    )


@pytest.fixture()
def app_spark_app(bk_app: Application, bk_module: Module) -> Application:
    """默认模块来源为 AppSpark 的应用，即归 AppSpark 管理的应用。"""
    bk_module.source_origin = SourceOrigin.APP_SPARK
    bk_module.save(update_fields=["source_origin"])
    return bk_app


@pytest.fixture()
def local_service(bk_app: Application) -> ServiceObj:
    """A local add-on service with a plan allowed for all modules."""
    service = G(Service, name=generate_random_string(), category=G(ServiceCategory), logo_b64="dummy")
    G(Plan, name="plan-1", service=service)
    svc = mixed_service_mgr.get(service.uuid)
    SvcBindingPolicyManager(svc, bk_app.tenant_id).set_uniform(plans=[svc.get_plans()[0].uuid])
    return svc


class TestBindManagedModuleService:
    def test_bind(self, sys_app_spark_api_client, app_spark_app, bk_module: Module, local_service):
        resp = sys_app_spark_api_client.post(_url(app_spark_app.code, bk_module.name, local_service.name))

        assert resp.status_code == status.HTTP_200_OK
        assert mixed_service_mgr.module_is_bound_with(local_service, bk_module)

    def test_idempotent(self, sys_app_spark_api_client, app_spark_app, bk_module: Module, local_service):
        """每次发布都会调用，已绑定时直接成功。"""
        for _ in range(2):
            resp = sys_app_spark_api_client.post(_url(app_spark_app.code, bk_module.name, local_service.name))
            assert resp.status_code == status.HTTP_200_OK

        assert mixed_service_mgr.module_is_bound_with(local_service, bk_module)

    def test_not_app_spark_app_denied(self, sys_app_spark_api_client, bk_app, bk_module: Module, local_service):
        """默认模块来源不是 AppSpark 时，应用不归 AppSpark 管理。"""
        resp = sys_app_spark_api_client.post(_url(bk_app.code, bk_module.name, local_service.name))

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "APP_SPARK_APP_REQUIRED"
        assert not mixed_service_mgr.module_is_bound_with(local_service, bk_module)

    def test_non_default_module_denied(self, sys_app_spark_api_client, app_spark_app, local_service):
        extra_module = G(
            Module,
            application=app_spark_app,
            name="extra",
            is_default=False,
            source_origin=SourceOrigin.AUTHORIZED_VCS.value,
            region=app_spark_app.region,
            tenant_id=app_spark_app.tenant_id,
        )

        resp = sys_app_spark_api_client.post(_url(app_spark_app.code, extra_module.name, local_service.name))

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "APP_SPARK_MODULE_REQUIRED"

    @pytest.mark.parametrize("client_fixture", ["sys_lesscode_api_client", "sys_aidev_api_client"])
    def test_other_roles_denied(self, request, client_fixture, app_spark_app, bk_module: Module, local_service):
        """LessCode 虽然有 BIND_DB_SERVICE，也不能调这个接口。"""
        client = request.getfixturevalue(client_fixture)

        resp = client.post(_url(app_spark_app.code, bk_module.name, local_service.name))

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "SYSAPI_CLIENT_PERM_DENIED"

    def test_unknown_service(self, sys_app_spark_api_client, app_spark_app, bk_module: Module):
        resp = sys_app_spark_api_client.post(_url(app_spark_app.code, bk_module.name, "not-registered"))

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.json()["code"] == "CANNOT_BIND_SERVICE"

    def test_uuid_shaped_service_name_reaches_bind(self, sys_app_spark_api_client, app_spark_app, bk_module: Module):
        """服务名即使是 UUID 形态，也走 /service_bindings/，不会撞上 AIDEV 的 /services/{service_id}/。"""
        uuid_shaped_name = "deadbeefdeadbeefdeadbeefdeadbeefdead"
        service = G(Service, name=uuid_shaped_name, category=G(ServiceCategory), logo_b64="dummy")
        G(Plan, name="plan-1", service=service)
        svc = mixed_service_mgr.get(service.uuid)
        SvcBindingPolicyManager(svc, app_spark_app.tenant_id).set_uniform(plans=[svc.get_plans()[0].uuid])

        resp = sys_app_spark_api_client.post(_url(app_spark_app.code, bk_module.name, uuid_shaped_name))

        assert resp.status_code == status.HTTP_200_OK
        assert mixed_service_mgr.module_is_bound_with(svc, bk_module)

    @pytest.mark.parametrize(
        "error",
        [ServiceObjNotFound("not found"), ServiceDisallowedError("disallowed"), BindServicePlanError("no plan")],
    )
    def test_cannot_bind(self, sys_app_spark_api_client, app_spark_app, bk_module: Module, error):
        with mock.patch("paasng.accessories.servicehub.views.sys_api.ensure_service_bound_by_name", side_effect=error):
            resp = sys_app_spark_api_client.post(_url(app_spark_app.code, bk_module.name, "mysql"))

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.json()["code"] == "CANNOT_BIND_SERVICE"


class TestRetrieveManagedModuleServiceCredentials:
    @staticmethod
    def _make_rel(credentials: dict, config: dict | None = None):
        rel = mock.MagicMock()
        rel.get_instance.return_value = ServiceInstanceObj(
            uuid="inst-1",
            credentials=credentials,
            config=config or {},
            tenant_id="default",
        )
        return rel

    def test_retrieve(self, sys_app_spark_api_client, app_spark_app, bk_module: Module, local_service):
        mixed_service_mgr.bind_service_use_first_plan(service=local_service, module=bk_module)
        credentials = {
            "MYSQL_HOST": "10.0.0.1",
            "MYSQL_PORT": "3306",
            "MYSQL_NAME": "db-demo",
            "MYSQL_USER": "user-demo",
            "MYSQL_PASSWORD": "s3cret",
        }
        config = {"admin_url": "https://mysql-svc.example.com/authenticate?token=abc"}
        rel = self._make_rel(credentials, config=config)

        with mock.patch.object(mixed_service_mgr, "list_provisioned_rels", return_value=[rel]) as list_rels:
            resp = sys_app_spark_api_client.get(
                _credentials_url(app_spark_app.code, bk_module.name, local_service.name)
            )

        assert resp.status_code == status.HTTP_200_OK
        assert resp.json() == {"credentials": credentials, "config": config}
        list_rels.assert_called_once()

    def test_retrieve_without_config(self, sys_app_spark_api_client, app_spark_app, bk_module: Module, local_service):
        mixed_service_mgr.bind_service_use_first_plan(service=local_service, module=bk_module)
        credentials = {"MYSQL_HOST": "10.0.0.1"}
        rel = self._make_rel(credentials)

        with mock.patch.object(mixed_service_mgr, "list_provisioned_rels", return_value=[rel]):
            resp = sys_app_spark_api_client.get(
                _credentials_url(app_spark_app.code, bk_module.name, local_service.name)
            )

        assert resp.status_code == status.HTTP_200_OK
        assert resp.json() == {"credentials": credentials, "config": {}}

    def test_unbound_returns_404(self, sys_app_spark_api_client, app_spark_app, bk_module: Module, local_service):
        resp = sys_app_spark_api_client.get(_credentials_url(app_spark_app.code, bk_module.name, local_service.name))

        assert resp.status_code == status.HTTP_404_NOT_FOUND

    def test_empty_credentials(self, sys_app_spark_api_client, app_spark_app, bk_module: Module, local_service):
        mixed_service_mgr.bind_service_use_first_plan(service=local_service, module=bk_module)

        with mock.patch.object(mixed_service_mgr, "list_provisioned_rels", return_value=[]):
            resp = sys_app_spark_api_client.get(
                _credentials_url(app_spark_app.code, bk_module.name, local_service.name)
            )

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.json()["code"] == "CANNOT_READ_INSTANCE_INFO"

    def test_not_app_spark_app_denied(self, sys_app_spark_api_client, bk_app, bk_module: Module, local_service):
        resp = sys_app_spark_api_client.get(_credentials_url(bk_app.code, bk_module.name, local_service.name))

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "APP_SPARK_APP_REQUIRED"

    @pytest.mark.parametrize("client_fixture", ["sys_lesscode_api_client", "sys_aidev_api_client"])
    def test_other_roles_denied(self, request, client_fixture, app_spark_app, bk_module: Module, local_service):
        client = request.getfixturevalue(client_fixture)

        resp = client.get(_credentials_url(app_spark_app.code, bk_module.name, local_service.name))

        assert resp.status_code == status.HTTP_403_FORBIDDEN
        assert resp.json()["code"] == "SYSAPI_CLIENT_PERM_DENIED"
