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

"""平台增强服务实例系统接口的测试，业务逻辑见 servicehub 下的单元测试。"""

from typing import Iterator
from unittest import mock

import pytest
from rest_framework import status

from paasng.accessories.servicehub.exceptions import (
    PlatformServicePlanNotConfigured,
    ProvisionInstanceError,
    SvcInstanceDeleteError,
    SvcInstanceNotAvailableError,
)
from paasng.accessories.servicehub.platform_services import PlatformServiceInstanceInfo

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])

INSTANCE_ID = "6f1c2d3e-4a5b-4c6d-8e7f-9a0b1c2d3e4f"
CREDENTIALS = {
    "MYSQL_HOST": "10.0.0.1",
    "MYSQL_PORT": "3306",
    "MYSQL_NAME": "spark-demo-1",
    "MYSQL_USER": "spark",
    "MYSQL_PASSWORD": "s3cret",
}
INFO = PlatformServiceInstanceInfo(instance_id=INSTANCE_ID, credentials=CREDENTIALS)
ENSURE_URL = "/sys/api/platform_services/services/mysql/instances/"
DETAIL_URL = f"/sys/api/platform_services/instances/{INSTANCE_ID}/"
ENSURE_DATA = {"idempotency_key": "spark-demo", "tenant_id": "default"}


@pytest.fixture()
def mgr_cls() -> Iterator[mock.MagicMock]:
    """Stub out the platform service instance manager class."""
    with mock.patch("paasng.accessories.servicehub.views.sys_api.PlatformServiceInstanceManager") as mgr_cls:
        mgr_cls.return_value.ensure.return_value = INFO
        mgr_cls.return_value.get.return_value = INFO
        yield mgr_cls


@pytest.fixture()
def mgr(mgr_cls) -> mock.MagicMock:
    """The stubbed manager instance."""
    return mgr_cls.return_value


@pytest.mark.parametrize(("method", "url"), [("post", ENSURE_URL), ("get", DETAIL_URL), ("delete", DETAIL_URL)])
def test_platform_from_client_role(sys_app_spark_api_client, mgr_cls, method, url):
    """平台由调用方角色决定。"""
    getattr(sys_app_spark_api_client, method)(url, data=ENSURE_DATA)

    mgr_cls.assert_called_once_with("app_spark")


class TestEnsure:
    def test_ensure(self, sys_app_spark_api_client, mgr):
        resp = sys_app_spark_api_client.post(
            "/sys/api/platform_services/services/redis/instances/", data={**ENSURE_DATA, "operator": "admin"}
        )

        assert resp.status_code == status.HTTP_200_OK, resp.json()
        assert resp.json() == {"instance_id": INSTANCE_ID, "credentials": CREDENTIALS}
        mgr.ensure.assert_called_once_with("redis", "spark-demo", "default", "admin")

    def test_operator_optional(self, sys_app_spark_api_client, mgr):
        resp = sys_app_spark_api_client.post(ENSURE_URL, data=ENSURE_DATA)

        assert resp.status_code == status.HTTP_200_OK, resp.json()
        mgr.ensure.assert_called_once_with("mysql", "spark-demo", "default", "")

    @pytest.mark.parametrize(
        "data",
        [
            {"tenant_id": "default"},
            {"idempotency_key": "spark-demo"},
            {"idempotency_key": "", "tenant_id": "default"},
            {"idempotency_key": "spark/demo", "tenant_id": "default"},
            {"idempotency_key": "Spark-Demo", "tenant_id": "default"},
            {"idempotency_key": "项目", "tenant_id": "default"},
            {"idempotency_key": "a" * 65, "tenant_id": "default"},
        ],
    )
    def test_invalid_input(self, sys_app_spark_api_client, mgr, data):
        resp = sys_app_spark_api_client.post(ENSURE_URL, data=data)

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        mgr.ensure.assert_not_called()

    @pytest.mark.parametrize(
        ("error", "status_code", "code"),
        [
            (PlatformServicePlanNotConfigured("missing"), 400, "PLATFORM_SERVICE_NOT_CONFIGURED"),
            (ProvisionInstanceError("boom"), 400, "CANNOT_PROVISION_INSTANCE"),
            (SvcInstanceNotAvailableError("boom"), 400, "CANNOT_READ_INSTANCE_INFO"),
        ],
    )
    def test_errors(self, sys_app_spark_api_client, mgr, error, status_code, code):
        mgr.ensure.side_effect = error

        resp = sys_app_spark_api_client.post(ENSURE_URL, data=ENSURE_DATA)

        assert resp.status_code == status_code
        assert resp.json()["code"] == code


class TestRetrieve:
    def test_retrieve(self, sys_app_spark_api_client, mgr):
        resp = sys_app_spark_api_client.get(DETAIL_URL)

        assert resp.status_code == status.HTTP_200_OK, resp.json()
        assert resp.json() == {"instance_id": INSTANCE_ID, "credentials": CREDENTIALS}
        mgr.get.assert_called_once_with(INSTANCE_ID)

    def test_not_found(self, sys_app_spark_api_client, mgr):
        mgr.get.return_value = None

        resp = sys_app_spark_api_client.get(DETAIL_URL)

        assert resp.status_code == status.HTTP_404_NOT_FOUND
        assert resp.json()["code"] == "PLATFORM_SERVICE_INSTANCE_NOT_FOUND"

    def test_error(self, sys_app_spark_api_client, mgr):
        mgr.get.side_effect = SvcInstanceNotAvailableError("boom")

        resp = sys_app_spark_api_client.get(DETAIL_URL)

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.json()["code"] == "CANNOT_READ_INSTANCE_INFO"


class TestRelease:
    def test_release(self, sys_app_spark_api_client, mgr):
        resp = sys_app_spark_api_client.delete(DETAIL_URL)

        assert resp.status_code == status.HTTP_204_NO_CONTENT
        mgr.release.assert_called_once_with(INSTANCE_ID)

    def test_failed(self, sys_app_spark_api_client, mgr):
        mgr.release.side_effect = SvcInstanceDeleteError("boom")

        resp = sys_app_spark_api_client.delete(DETAIL_URL)

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.json()["code"] == "CANNOT_DESTROY_SERVICE"


@pytest.mark.parametrize(("method", "url"), [("post", ENSURE_URL), ("get", DETAIL_URL), ("delete", DETAIL_URL)])
def test_other_roles_denied(sys_aidev_api_client, mgr_cls, method, url):
    """没有权限的系统角色返回 403，各角色的权限见 test_roles。"""
    resp = getattr(sys_aidev_api_client, method)(url, data=ENSURE_DATA)

    assert resp.status_code == status.HTTP_403_FORBIDDEN
    assert resp.json()["code"] == "SYSAPI_CLIENT_PERM_DENIED"
    mgr_cls.assert_not_called()
