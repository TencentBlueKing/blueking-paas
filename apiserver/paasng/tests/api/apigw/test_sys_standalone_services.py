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

"""独立增强服务实例系统接口的测试，只替换远程增强服务的客户端，业务逻辑的各种情况见 servicehub 下的单元测试。"""

import uuid
from typing import Iterator
from unittest import mock

import pytest
from rest_framework import status

from paasng.accessories.servicehub.models import StandaloneServiceInstance
from paasng.accessories.servicehub.remote.exceptions import RClientResponseError
from paasng.accessories.servicehub.standalone_services import StandaloneServiceInstanceManager
from tests.utils.mocks.services import StubRemoteServiceClient, make_remote_service_data, store_remote_services

pytestmark = [
    pytest.mark.django_db(databases=["default", "workloads"]),
    pytest.mark.xdist_group(name="remote-services"),
]

MYSQL_SERVICE_ID = "2b8f1ed2-91ba-4d41-8a0c-0a6c4c9f3a11"
MYSQL_PLAN_ID = "5f9c1a4e-3c7d-4b2a-9e51-6d2f0b8a7c33"
ENSURE_URL = "/sys/api/standalone_services/services/mysql/instances/"
MYSQL_PROD_PLAN_ID = "8d3e6b2a-1f4c-4e7d-b9a0-2c5f7e1d4b66"
ENSURE_DATA = {"plan": "default", "key": "spark-demo", "tenant_id": "default"}
CREDENTIALS = {
    "MYSQL_HOST": "127.0.0.1",
    "MYSQL_PORT": "3306",
    "MYSQL_NAME": "instance-1",
    "MYSQL_USER": "user",
    "MYSQL_PASSWORD": "password",
}
SERVER_ERROR = RClientResponseError("server error", status_code=500, response_text="")


def detail_url(instance_id: str) -> str:
    return f"/sys/api/standalone_services/instances/{instance_id}/"


@pytest.fixture(autouse=True)
def _setup_mysql_service(settings) -> Iterator[None]:
    """Store the remote mysql service, and configure its plan for AppSpark."""
    settings.STANDALONE_SERVICE_PLANS = {
        "mysql": [
            {"name": "default", "plan_id": MYSQL_PLAN_ID, "owners": ["app_spark"]},
            {"name": "prod", "plan_id": MYSQL_PROD_PLAN_ID, "owners": ["app_spark"]},
        ],
    }
    remote_service = make_remote_service_data(MYSQL_SERVICE_ID, "mysql", [MYSQL_PLAN_ID, MYSQL_PROD_PLAN_ID])
    with store_remote_services([remote_service]):
        yield


@pytest.fixture(autouse=True)
def stub_remote_client() -> Iterator[StubRemoteServiceClient]:
    """Replace the remote service client with an in-memory stub."""
    client = StubRemoteServiceClient()
    # 每次构造客户端都返回同一个 stub，多次申请、查询、释放才能共享远程实例的状态
    with mock.patch("paasng.accessories.servicehub.standalone_services.RemoteServiceClient", return_value=client):
        yield client


@pytest.fixture()
def instance_id(sys_app_spark_api_client) -> str:
    """An instance provisioned by AppSpark."""
    return sys_app_spark_api_client.post(ENSURE_URL, data=ENSURE_DATA).json()["instance_id"]


class TestEnsure:
    @pytest.mark.parametrize("version", ["2.0.0", "2.0.3", "2.0.4"])
    def test_gcs_mysql_provision(self, sys_app_spark_api_client, settings, stub_remote_client, version):
        """旧版预分配 ID，新版仍走远端幂等接口；调用方用相同的请求找回实例。"""
        service = make_remote_service_data(MYSQL_SERVICE_ID, "gcs_mysql", [MYSQL_PLAN_ID])
        settings.STANDALONE_SERVICE_PLANS["gcs_mysql"] = settings.STANDALONE_SERVICE_PLANS["mysql"]
        url = "/sys/api/standalone_services/services/gcs_mysql/instances/"
        client = stub_remote_client
        with (
            store_remote_services([service], version=version),
            mock.patch.object(client, "provision_instance", wraps=client.provision_instance) as legacy,
            mock.patch.object(
                client, "idempotent_provision_instance", wraps=client.idempotent_provision_instance
            ) as idem,
        ):
            first = sys_app_spark_api_client.post(url, data=ENSURE_DATA)
            assert first.status_code == status.HTTP_200_OK, first.json()
            assert first.json()["credentials"]["GCS_MYSQL_NAME"] == "instance-1"
            assert sys_app_spark_api_client.post(url, data=ENSURE_DATA).json() == first.json()

        if version == "2.0.4":
            idem.assert_called_once()
            legacy.assert_not_called()
        else:
            legacy.assert_called_once()
            idem.assert_not_called()

    def test_ensure(self, sys_app_spark_api_client, stub_remote_client):
        resp = sys_app_spark_api_client.post(ENSURE_URL, data={**ENSURE_DATA, "operator": "admin"})

        assert resp.status_code == status.HTTP_200_OK, resp.json()
        data = resp.json()
        assert data["credentials"] == CREDENTIALS
        assert stub_remote_client.provision_calls == [
            {
                "service_id": MYSQL_SERVICE_ID,
                "plan_id": MYSQL_PLAN_ID,
                "params": {"engine_app_name": "app_spark-spark-demo", "operator": "admin"},
            }
        ]
        record = StandaloneServiceInstance.objects.get(instance_id=data["instance_id"])
        # 归属方由调用方角色决定
        assert record.owner == "app_spark"
        assert record.key == "spark-demo"
        assert record.tenant_id == "default"
        assert str(record.service_id) == MYSQL_SERVICE_ID
        assert str(record.plan_id) == MYSQL_PLAN_ID

    @pytest.mark.parametrize(
        "data",
        [
            {"key": "spark-demo", "tenant_id": "default"},
            {"plan": "default", "tenant_id": "default"},
            {"plan": "default", "key": "spark-demo"},
            {"plan": "default", "key": "", "tenant_id": "default"},
            {"plan": "default", "key": "spark/demo", "tenant_id": "default"},
            {"plan": "default", "key": "Spark-Demo", "tenant_id": "default"},
            {"plan": "default", "key": "项目", "tenant_id": "default"},
            {"plan": "default", "key": "a" * 65, "tenant_id": "default"},
        ],
    )
    def test_invalid_input(self, sys_app_spark_api_client, stub_remote_client, data):
        resp = sys_app_spark_api_client.post(ENSURE_URL, data=data)

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert not stub_remote_client.provision_calls

    def test_not_configured(self, sys_app_spark_api_client, settings):
        settings.STANDALONE_SERVICE_PLANS = {}

        resp = sys_app_spark_api_client.post(ENSURE_URL, data=ENSURE_DATA)

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.json()["code"] == "STANDALONE_SERVICE_NOT_CONFIGURED"

    def test_key_conflict(self, sys_app_spark_api_client, stub_remote_client, instance_id):
        resp = sys_app_spark_api_client.post(ENSURE_URL, data={**ENSURE_DATA, "plan": "prod"})

        assert resp.status_code == status.HTTP_409_CONFLICT
        assert resp.json()["code"] == "STANDALONE_SERVICE_KEY_CONFLICT"
        assert len(stub_remote_client.provision_calls) == 1

    @pytest.mark.parametrize(
        ("method", "code", "registered"),
        [
            # 建实例失败不写登记表
            ("idempotent_provision_instance", "CANNOT_PROVISION_INSTANCE", False),
            # 建实例成功但读取连接信息失败时保留登记，重试可找回同一实例
            ("retrieve_instance", "CANNOT_READ_INSTANCE_INFO", True),
        ],
    )
    def test_remote_error(self, sys_app_spark_api_client, stub_remote_client, method, code, registered):
        with mock.patch.object(stub_remote_client, method, side_effect=SERVER_ERROR):
            resp = sys_app_spark_api_client.post(ENSURE_URL, data=ENSURE_DATA)

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.json()["code"] == code
        assert StandaloneServiceInstance.objects.exists() is registered


class TestRetrieve:
    def test_retrieve(self, sys_app_spark_api_client, instance_id):
        resp = sys_app_spark_api_client.get(detail_url(instance_id))

        assert resp.status_code == status.HTTP_200_OK, resp.json()
        assert resp.json() == {"instance_id": instance_id, "credentials": CREDENTIALS}

    def test_not_found(self, sys_app_spark_api_client):
        resp = sys_app_spark_api_client.get(detail_url(str(uuid.uuid4())))

        assert resp.status_code == status.HTTP_404_NOT_FOUND
        assert resp.json()["code"] == "STANDALONE_SERVICE_INSTANCE_NOT_FOUND"

    def test_remote_error(self, sys_app_spark_api_client, stub_remote_client, instance_id):
        with mock.patch.object(stub_remote_client, "retrieve_instance", side_effect=SERVER_ERROR):
            resp = sys_app_spark_api_client.get(detail_url(instance_id))

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.json()["code"] == "CANNOT_READ_INSTANCE_INFO"


class TestRelease:
    def test_release(self, sys_app_spark_api_client, stub_remote_client, instance_id):
        resp = sys_app_spark_api_client.delete(detail_url(instance_id))

        assert resp.status_code == status.HTTP_204_NO_CONTENT
        assert not stub_remote_client.instances
        assert not StandaloneServiceInstance.objects.exists()

    def test_remote_error(self, sys_app_spark_api_client, stub_remote_client, instance_id):
        with mock.patch.object(stub_remote_client, "delete_instance_synchronously", side_effect=SERVER_ERROR):
            resp = sys_app_spark_api_client.delete(detail_url(instance_id))

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.json()["code"] == "CANNOT_DESTROY_SERVICE"
        # 保留登记，调用方可以重试
        assert StandaloneServiceInstance.objects.filter(instance_id=instance_id).exists()


@pytest.mark.parametrize("method", ["post", "get", "delete"])
def test_other_roles_denied(sys_aidev_api_client, stub_remote_client, method):
    """没有权限的系统角色返回 403，各角色的权限见 test_roles。"""
    instance_id = (
        StandaloneServiceInstanceManager("app_spark").ensure("mysql", "default", "spark-demo", "default").instance_id
    )
    url = ENSURE_URL if method == "post" else detail_url(instance_id)

    resp = getattr(sys_aidev_api_client, method)(url, data=ENSURE_DATA)

    assert resp.status_code == status.HTTP_403_FORBIDDEN
    assert resp.json()["code"] == "SYSAPI_CLIENT_PERM_DENIED"
    assert len(stub_remote_client.provision_calls) == 1
    assert instance_id in stub_remote_client.instances
