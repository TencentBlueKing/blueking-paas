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

import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Dict, Iterator, List
from unittest import mock

import pytest
from django.db import connections

from paasng.accessories.servicehub.exceptions import (
    ProvisionInstanceError,
    StandaloneServiceKeyConflict,
    StandaloneServicePlanNotConfigured,
    SvcInstanceDeleteError,
    SvcInstanceNotAvailableError,
)
from paasng.accessories.servicehub.models import (
    RemoteServiceEngineAppAttachment,
    RemoteServiceModuleAttachment,
    StandaloneServiceInstance,
)
from paasng.accessories.servicehub.remote.exceptions import RClientResponseError, RemoteClientError
from paasng.accessories.servicehub.remote.store import get_remote_store
from paasng.accessories.servicehub.standalone_services import (
    StandaloneServiceInstanceManager,
    get_owner_by_client_role,
)
from paasng.infras.sysapi_client.constants import ClientRole
from paasng.platform.applications.models import Application
from tests.utils.mocks.services import StubRemoteServiceClient, make_remote_service_data, store_remote_services

pytestmark = [
    pytest.mark.django_db(databases=["default", "workloads"]),
    pytest.mark.xdist_group(name="remote-services"),
]

MYSQL_SERVICE_ID = "2b8f1ed2-91ba-4d41-8a0c-0a6c4c9f3a11"
MYSQL_PLAN_ID = "5f9c1a4e-3c7d-4b2a-9e51-6d2f0b8a7c33"
MYSQL_PROD_PLAN_ID = "7a1e2d3c-4b5a-4f69-8e7d-0c1b2a394857"
REDIS_SERVICE_ID = "8c6d5e4f-3a2b-4c1d-9e8f-7a6b5c4d3e2f"
REDIS_PLAN_ID = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
OWNER = "app_spark"
PLAN = "default"
KEY = "spark-demo"
TENANT_ID = "default"


def make_plan_conf(plan_id: str, owners: List[str], name: str = PLAN) -> Dict:
    """Make a plan config of `settings.STANDALONE_SERVICE_PLANS`."""
    return {"name": name, "plan_id": plan_id, "owners": owners}


@pytest.fixture(autouse=True)
def _setup_remote_services(settings) -> Iterator[None]:
    """Store the remote mysql and redis services, and configure their plans for AppSpark."""
    services = [
        make_remote_service_data(MYSQL_SERVICE_ID, "mysql", [MYSQL_PLAN_ID, MYSQL_PROD_PLAN_ID]),
        make_remote_service_data(REDIS_SERVICE_ID, "redis", [REDIS_PLAN_ID]),
    ]
    settings.STANDALONE_SERVICE_PLANS = {
        "mysql": [make_plan_conf(MYSQL_PLAN_ID, [OWNER])],
        "redis": [make_plan_conf(REDIS_PLAN_ID, [OWNER])],
    }
    with store_remote_services(services):
        yield


@pytest.fixture(autouse=True)
def stub_remote_client() -> Iterator[StubRemoteServiceClient]:
    """Replace the remote service client with an in-memory stub."""
    client = StubRemoteServiceClient()
    # 每次构造客户端都返回同一个 stub，多次申请、查询、释放才能共享远程实例的状态
    with mock.patch("paasng.accessories.servicehub.standalone_services.RemoteServiceClient", return_value=client):
        yield client


@pytest.fixture()
def mgr() -> StandaloneServiceInstanceManager:
    """The manager of the instances of AppSpark."""
    return StandaloneServiceInstanceManager(OWNER)


def test_get_owner_by_client_role():
    assert get_owner_by_client_role(ClientRole.APP_SPARK) == "app_spark"
    assert get_owner_by_client_role(ClientRole.AIDEV) is None


class TestEnsure:
    def test_extra_params(self, stub_remote_client, mgr, settings):
        """额外参数按模板渲染，但不能覆盖远程服务的幂等键。"""
        settings.STANDALONE_SERVICE_PLANS["mysql"][0]["params"] = {
            "tenant_id": "{tenant_id}",
            "app_developers": '["{operator}"]',
            "remark": "{owner}/{key}",
            "engine_app_name": "overridden",
        }

        mgr.ensure("mysql", PLAN, KEY, TENANT_ID, operator="admin")

        assert stub_remote_client.provision_calls[0]["params"] == {
            "tenant_id": TENANT_ID,
            "app_developers": '["admin"]',
            "remark": f"{OWNER}/{KEY}",
            "operator": "admin",
            "engine_app_name": f"{OWNER}-{KEY}",
        }

    def test_repeated(self, stub_remote_client, mgr):
        """相同幂等键重复申请返回同一实例，不再调用远程建实例。"""
        first = mgr.ensure("mysql", PLAN, KEY, TENANT_ID)
        second = mgr.ensure("mysql", PLAN, KEY, TENANT_ID)

        assert first == second
        assert len(stub_remote_client.provision_calls) == 1
        assert StandaloneServiceInstance.objects.count() == 1

    def test_different_keys(self, stub_remote_client, mgr):
        """不同幂等键得到不同实例，归属方可以按需为同一对象申请多个实例。"""
        first = mgr.ensure("mysql", PLAN, KEY, TENANT_ID)
        second = mgr.ensure("mysql", PLAN, f"{KEY}-test", TENANT_ID)

        assert first.instance_id != second.instance_id
        assert len(stub_remote_client.instances) == 2

    def test_registered_by_concurrent_request(self, stub_remote_client, mgr):
        """并发申请时，另一个请求已先写入登记，本请求复用该记录，不新增登记。"""
        other = mgr.ensure("mysql", PLAN, KEY, TENANT_ID)

        with mock.patch.object(StandaloneServiceInstance.objects, "filter") as mocked_filter:
            mocked_filter.return_value.first.return_value = None
            info = mgr.ensure("mysql", PLAN, KEY, TENANT_ID)

        assert info == other
        assert len(stub_remote_client.instances) == 1
        assert StandaloneServiceInstance.objects.count() == 1

    def test_multiple_services(self, stub_remote_client, mgr):
        """相同幂等键在不同服务下各有一个实例，凭证前缀按服务名区分。"""
        mysql = mgr.ensure("mysql", PLAN, KEY, TENANT_ID)
        redis = mgr.ensure("redis", PLAN, KEY, TENANT_ID)

        assert "MYSQL_HOST" in mysql.credentials
        assert "REDIS_HOST" in redis.credentials
        assert len(stub_remote_client.instances) == 2

    def test_owners_isolated(self, stub_remote_client, mgr, settings):
        """共用同一方案的不同归属方使用相同的幂等键互不影响。"""
        settings.STANDALONE_SERVICE_PLANS["mysql"][0]["owners"].append("other")
        info = mgr.ensure("mysql", PLAN, KEY, TENANT_ID)

        other = StandaloneServiceInstanceManager("other").ensure("mysql", PLAN, KEY, TENANT_ID)

        assert other.instance_id != info.instance_id
        assert stub_remote_client.provision_calls[1]["params"]["engine_app_name"] == f"other-{KEY}"

    def test_plan_by_owner(self, stub_remote_client, mgr, settings):
        """同一服务下不同归属方可以使用不同的方案。"""
        settings.STANDALONE_SERVICE_PLANS["mysql"].append(make_plan_conf(MYSQL_PROD_PLAN_ID, ["other"]))

        mgr.ensure("mysql", PLAN, KEY, TENANT_ID)
        StandaloneServiceInstanceManager("other").ensure("mysql", PLAN, KEY, TENANT_ID)

        assert [call["plan_id"] for call in stub_remote_client.provision_calls] == [MYSQL_PLAN_ID, MYSQL_PROD_PLAN_ID]

    def test_plan_by_name(self, stub_remote_client, mgr, settings):
        """一个归属方可以使用同一服务下的多个方案，按方案名选择。"""
        settings.STANDALONE_SERVICE_PLANS["mysql"].append(make_plan_conf(MYSQL_PROD_PLAN_ID, [OWNER], name="prod"))

        mgr.ensure("mysql", PLAN, KEY, TENANT_ID)
        mgr.ensure("mysql", "prod", f"{KEY}-prod", TENANT_ID)

        assert [call["plan_id"] for call in stub_remote_client.provision_calls] == [MYSQL_PLAN_ID, MYSQL_PROD_PLAN_ID]

    def test_key_used_by_other_plan(self, stub_remote_client, mgr, settings):
        """同一个幂等键不能用于其他方案"""
        settings.STANDALONE_SERVICE_PLANS["mysql"].append(make_plan_conf(MYSQL_PROD_PLAN_ID, [OWNER], name="prod"))
        mgr.ensure("mysql", PLAN, KEY, TENANT_ID)

        with pytest.raises(StandaloneServiceKeyConflict):
            mgr.ensure("mysql", "prod", KEY, TENANT_ID)
        assert len(stub_remote_client.provision_calls) == 1

    def test_service_renamed(self, stub_remote_client, mgr, settings):
        """登记按服务 ID 记录，远程服务改名后用新名称和同一幂等键仍得到原实例。"""
        info = mgr.ensure("mysql", PLAN, KEY, TENANT_ID)
        store = get_remote_store()
        service = store.get(MYSQL_SERVICE_ID)
        service["name"] = "gcs_mysql"
        store.bulk_upsert(
            [service], meta_info={"version": "2.0.4"}, source_config=store.get_source_config(MYSQL_SERVICE_ID)
        )
        settings.STANDALONE_SERVICE_PLANS["gcs_mysql"] = [make_plan_conf(MYSQL_PLAN_ID, [OWNER])]

        renamed = mgr.ensure("gcs_mysql", PLAN, KEY, TENANT_ID)

        assert renamed.instance_id == info.instance_id
        assert renamed.credentials["GCS_MYSQL_NAME"] == "instance-1"
        assert len(stub_remote_client.provision_calls) == 1

    @pytest.mark.parametrize(
        ("owner", "service_name", "plan_confs"),
        [
            # 归属方不在任何方案的 owners 中
            ("other", "mysql", None),
            # 归属方没有该名称的方案
            (OWNER, "mysql", [make_plan_conf(MYSQL_PLAN_ID, [OWNER], name="prod")]),
            # 配置的方案在远程服务中不存在
            (OWNER, "mysql", [make_plan_conf(str(uuid.uuid4()), [OWNER])]),
            (OWNER, "mysql", [make_plan_conf("invalid-uuid", [OWNER])]),
            # 归属方可用的方案中有重名
            (OWNER, "mysql", [make_plan_conf(MYSQL_PLAN_ID, [OWNER]), make_plan_conf(MYSQL_PROD_PLAN_ID, [OWNER])]),
            # 配置了但远程服务不存在
            (OWNER, "not-exists", [make_plan_conf(MYSQL_PLAN_ID, [OWNER])]),
        ],
    )
    def test_not_configured(self, stub_remote_client, settings, owner, service_name, plan_confs):
        """未配置方案时不调用远程服务建实例。"""
        if plan_confs is not None:
            settings.STANDALONE_SERVICE_PLANS[service_name] = plan_confs

        with pytest.raises(StandaloneServicePlanNotConfigured):
            StandaloneServiceInstanceManager(owner).ensure(service_name, PLAN, KEY, TENANT_ID)
        assert not stub_remote_client.provision_calls

    @pytest.mark.parametrize("version", ["2.0.3", "1.0.0", None])
    def test_legacy_provision(self, stub_remote_client, version):
        """不支持幂等创建的服务均使用普通接口，重复申请复用同一实例。"""
        service = make_remote_service_data(REDIS_SERVICE_ID, "redis", [REDIS_PLAN_ID])
        with (
            store_remote_services([service], version=version),
            mock.patch.object(stub_remote_client, "idempotent_provision_instance") as idem,
        ):
            mgr = StandaloneServiceInstanceManager(OWNER)
            first = mgr.ensure("redis", PLAN, KEY, TENANT_ID)
            assert mgr.ensure("redis", PLAN, KEY, TENANT_ID) == first
            idem.assert_not_called()
            assert len(stub_remote_client.provision_calls) == 1

    def test_instance_missing(self, stub_remote_client, mgr):
        """登记的实例在远程服务中已被删除时，丢弃登记并用同一幂等键重新建实例。"""
        first = mgr.ensure("mysql", PLAN, KEY, TENANT_ID)
        stub_remote_client.delete_instance_synchronously(first.instance_id)

        second = mgr.ensure("mysql", PLAN, KEY, TENANT_ID)

        assert second.instance_id != first.instance_id
        assert list(StandaloneServiceInstance.objects.values_list("instance_id", flat=True)) == [
            uuid.UUID(second.instance_id)
        ]

    def test_instance_missing_but_returned_again(self, stub_remote_client, mgr):
        """远程服务仍按幂等键返回已删除的实例时报错。"""
        first = mgr.ensure("mysql", PLAN, KEY, TENANT_ID)
        stub_remote_client.delete_instance_synchronously(first.instance_id)

        with (
            mock.patch.object(
                stub_remote_client, "idempotent_provision_instance", return_value={"uuid": first.instance_id}
            ),
            pytest.raises(SvcInstanceNotAvailableError),
        ):
            mgr.ensure("mysql", PLAN, KEY, TENANT_ID)

    def test_no_app_or_attachment_created(self, mgr):
        """独立实例不创建应用，也不产生应用的增强服务绑定关系。"""
        app_count = Application.objects.count()

        mgr.ensure("mysql", PLAN, KEY, TENANT_ID)

        assert Application.objects.count() == app_count
        assert not RemoteServiceModuleAttachment.objects.filter(service_id=MYSQL_SERVICE_ID).exists()
        assert not RemoteServiceEngineAppAttachment.objects.filter(service_id=MYSQL_SERVICE_ID).exists()


class TestLegacyGCSMySQL:
    @pytest.fixture(autouse=True)
    def _setup_gcs_mysql(self, settings) -> Iterator[None]:
        """模拟内部仍在运行的 paas-service 2.0.0。"""
        settings.STANDALONE_SERVICE_PLANS["gcs_mysql"] = [
            make_plan_conf(MYSQL_PLAN_ID, [OWNER]),
            make_plan_conf(MYSQL_PROD_PLAN_ID, [OWNER], name="prod"),
        ]
        service = make_remote_service_data(MYSQL_SERVICE_ID, "gcs_mysql", [MYSQL_PLAN_ID, MYSQL_PROD_PLAN_ID])
        with store_remote_services([service], version="2.0.0"):
            yield

    def test_reuse_and_release(self, mgr, stub_remote_client):
        with mock.patch.object(stub_remote_client, "idempotent_provision_instance") as idem:
            first = mgr.ensure("gcs_mysql", PLAN, KEY, TENANT_ID, operator="admin")
            assert mgr.ensure("gcs_mysql", PLAN, KEY, TENANT_ID) == first
            assert mgr.get(first.instance_id) == first
            idem.assert_not_called()

        assert first.credentials["GCS_MYSQL_NAME"] == "instance-1"
        assert not StandaloneServiceInstance.objects.get(instance_id=first.instance_id).provisioning
        assert stub_remote_client.provision_calls[0]["params"] == {
            "engine_app_name": f"{OWNER}-{KEY}",
            "operator": "admin",
        }
        with pytest.raises(StandaloneServiceKeyConflict):
            mgr.ensure("gcs_mysql", "prod", KEY, TENANT_ID)
        assert len(stub_remote_client.provision_calls) == 1

        mgr.release(first.instance_id)
        assert first.instance_id not in stub_remote_client.instances
        assert mgr.ensure("gcs_mysql", PLAN, KEY, TENANT_ID).instance_id != first.instance_id

    @pytest.mark.django_db(transaction=True, databases=["default", "workloads"])
    def test_concurrent_requests(self, mgr, stub_remote_client):
        """多个连接同时抢同一个键，未读到实例的请求可稍后重试，只有一个请求能创建。"""
        start = Barrier(10)

        def ensure():
            try:
                start.wait(timeout=10)
                return mgr.ensure("gcs_mysql", PLAN, KEY, TENANT_ID).instance_id
            except SvcInstanceNotAvailableError:
                return None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=10) as pool:
            requests = [pool.submit(ensure) for _ in range(10)]
            results = {request.result() for request in requests}
        instance_id = mgr.ensure("gcs_mysql", PLAN, KEY, TENANT_ID).instance_id
        assert results - {None} == {instance_id}
        assert len(stub_remote_client.provision_calls) == 1
        assert StandaloneServiceInstance.objects.count() == 1

    def test_timeout_and_late_success(self, mgr, stub_remote_client):
        """POST 超时后，暂时查不到实例不能删登记或重复 POST；远端完成后仍可找回。"""
        with mock.patch.object(
            stub_remote_client, "provision_instance", side_effect=RemoteClientError("timeout")
        ) as post:
            with pytest.raises(ProvisionInstanceError):
                mgr.ensure("gcs_mysql", PLAN, KEY, TENANT_ID)
            record = StandaloneServiceInstance.objects.get()
            instance_id = str(record.instance_id)
            assert record.provisioning
            assert post.call_args.args[2] == instance_id
            with pytest.raises(SvcInstanceNotAvailableError):
                mgr.ensure("gcs_mysql", PLAN, KEY, TENANT_ID)
            with pytest.raises(SvcInstanceNotAvailableError):
                mgr.get(instance_id)
            with pytest.raises(SvcInstanceDeleteError):
                mgr.release(instance_id)
            post.assert_called_once()
            assert StandaloneServiceInstance.objects.filter(pk=record.pk, provisioning=True).exists()

        stub_remote_client.provision_instance(MYSQL_SERVICE_ID, MYSQL_PLAN_ID, instance_id, params={})
        assert mgr.ensure("gcs_mysql", PLAN, KEY, TENANT_ID).instance_id == instance_id
        record.refresh_from_db()
        assert not record.provisioning
        stub_remote_client.delete_instance_synchronously(instance_id)
        assert mgr.ensure("gcs_mysql", PLAN, KEY, TENANT_ID).instance_id != instance_id

    def test_rejected_before_create(self, mgr, stub_remote_client):
        """远程明确拒绝请求时，解除预留，修复配置后可以重新申请。"""
        error = RClientResponseError("forbidden", status_code=403, response_text="")
        with (
            mock.patch.object(stub_remote_client, "provision_instance", side_effect=error),
            pytest.raises(ProvisionInstanceError),
        ):
            mgr.ensure("gcs_mysql", PLAN, KEY, TENANT_ID)
        assert not StandaloneServiceInstance.objects.exists()
        assert mgr.ensure("gcs_mysql", PLAN, KEY, TENANT_ID).instance_id in stub_remote_client.instances


class TestGet:
    def test_invalid_instance_id(self, mgr):
        assert mgr.get("invalid-uuid") is None

    def test_other_owner(self, mgr, settings):
        """其他归属方的实例视为不存在。"""
        settings.STANDALONE_SERVICE_PLANS["mysql"][0]["owners"].append("other")
        other = StandaloneServiceInstanceManager("other").ensure("mysql", PLAN, KEY, TENANT_ID)

        assert mgr.get(other.instance_id) is None

    def test_instance_missing(self, stub_remote_client, mgr):
        """登记的实例在远程服务中已被删除时，丢弃登记并视为不存在。"""
        info = mgr.ensure("mysql", PLAN, KEY, TENANT_ID)
        stub_remote_client.delete_instance_synchronously(info.instance_id)

        assert mgr.get(info.instance_id) is None
        assert not StandaloneServiceInstance.objects.exists()

    def test_uuid_mismatch(self, stub_remote_client, mgr):
        info = mgr.ensure("mysql", PLAN, KEY, TENANT_ID)
        stub_remote_client.instances[info.instance_id]["uuid"] = str(uuid.uuid4())

        with pytest.raises(SvcInstanceNotAvailableError):
            mgr.get(info.instance_id)
        assert StandaloneServiceInstance.objects.filter(instance_id=info.instance_id).exists()


class TestRelease:
    def test_release(self, stub_remote_client, mgr):
        """释放只删除指定实例的远程实例和登记，再次释放仍然成功。"""
        mysql = mgr.ensure("mysql", PLAN, KEY, TENANT_ID)
        redis = mgr.ensure("redis", PLAN, KEY, TENANT_ID)

        mgr.release(mysql.instance_id)
        assert list(StandaloneServiceInstance.objects.values_list("instance_id", flat=True)) == [
            uuid.UUID(redis.instance_id)
        ]
        assert list(stub_remote_client.instances) == [redis.instance_id]

        mgr.release(mysql.instance_id)

    def test_other_owner(self, stub_remote_client, mgr, settings):
        """不能释放其他归属方的实例。"""
        settings.STANDALONE_SERVICE_PLANS["mysql"][0]["owners"].append("other")
        other = StandaloneServiceInstanceManager("other").ensure("mysql", PLAN, KEY, TENANT_ID)

        mgr.release(other.instance_id)

        assert other.instance_id in stub_remote_client.instances
        assert StandaloneServiceInstance.objects.filter(instance_id=other.instance_id).exists()

    def test_instance_already_deleted(self, stub_remote_client, mgr):
        """远程实例已不存在时，直接删除登记。"""
        info = mgr.ensure("mysql", PLAN, KEY, TENANT_ID)
        stub_remote_client.delete_instance_synchronously(info.instance_id)

        mgr.release(info.instance_id)

        assert not StandaloneServiceInstance.objects.exists()
