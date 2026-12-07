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

import copy
import uuid
from typing import Dict, Iterator, List, Tuple
from unittest import mock

import pytest

from paasng.accessories.servicehub.exceptions import (
    PlatformServicePlanNotConfigured,
    ProvisionInstanceError,
    SvcInstanceDeleteError,
    SvcInstanceNotAvailableError,
)
from paasng.accessories.servicehub.models import (
    PlatformServiceInstance,
    RemoteServiceEngineAppAttachment,
    RemoteServiceModuleAttachment,
)
from paasng.accessories.servicehub.platform_services import (
    PlatformServiceInstanceManager,
    get_platform_by_client_role,
    get_platform_service_plan,
)
from paasng.accessories.servicehub.remote import collector
from paasng.accessories.servicehub.remote.exceptions import RClientResponseError
from paasng.accessories.servicehub.remote.store import get_remote_store
from paasng.infras.sysapi_client.constants import ClientRole
from paasng.platform.applications.models import Application
from tests.utils.api import mock_json_response

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])

MYSQL_SERVICE_ID = "2b8f1ed2-91ba-4d41-8a0c-0a6c4c9f3a11"
MYSQL_PLAN_ID = "5f9c1a4e-3c7d-4b2a-9e51-6d2f0b8a7c33"
MYSQL_PROD_PLAN_ID = "7a1e2d3c-4b5a-4f69-8e7d-0c1b2a394857"
REDIS_SERVICE_ID = "8c6d5e4f-3a2b-4c1d-9e8f-7a6b5c4d3e2f"
REDIS_PLAN_ID = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
PLATFORM = "app_spark"
KEY = "spark-demo"
TENANT_ID = "default"


def _service_json(service_id: str, name: str, plan_ids: List[str]) -> Dict:
    return {
        "uuid": service_id,
        "name": name,
        "category": 1,
        "display_name_zh_cn": name,
        "display_name_en": name,
        "logo": "",
        "description_zh_cn": name,
        "description_en": name,
        "available_languages": "python",
        "is_visible": True,
        "plans": [
            {
                "uuid": plan_id,
                "name": f"plan-{i}",
                "description": f"plan-{i}",
                "is_active": True,
                "service": service_id,
            }
            for i, plan_id in enumerate(plan_ids)
        ],
    }


REMOTE_SERVICES_JSON: List[Dict] = [
    _service_json(MYSQL_SERVICE_ID, "mysql", [MYSQL_PLAN_ID, MYSQL_PROD_PLAN_ID]),
    _service_json(REDIS_SERVICE_ID, "redis", [REDIS_PLAN_ID]),
]


class FakeRemoteServices:
    """In-memory remote services, instances are provisioned idempotently by `engine_app_name` in each service."""

    def __init__(self):
        self.instances: Dict[str, Dict] = {}
        self.key_to_instance: Dict[Tuple[str, str], str] = {}
        self.provision_calls: List[Dict] = []
        self._created_count = 0

    def idempotent_provision_instance(self, service_id: str, plan_id: str, params: Dict) -> Dict:
        self.provision_calls.append({"service_id": service_id, "plan_id": plan_id, "params": params})
        key = (service_id, params["engine_app_name"])
        if key not in self.key_to_instance:
            self._created_count += 1
            instance_id = str(uuid.uuid4())
            self.key_to_instance[key] = instance_id
            self.instances[instance_id] = {
                "uuid": instance_id,
                "credentials": {
                    "host": "10.0.0.1",
                    "port": 3306,
                    "name": f"db-{self._created_count}",
                    "user": "spark",
                    "password": "s3cret",
                },
                "config": {},
                "created": "2026-12-05T08:00:00+00:00",
            }
        return {"uuid": self.key_to_instance[key]}

    def retrieve_instance(self, instance_id: str) -> Dict:
        if instance_id not in self.instances:
            raise RClientResponseError("not found", status_code=404, response_text="")
        return copy.deepcopy(self.instances[instance_id])

    def delete_instance_synchronously(self, instance_id: str):
        if instance_id not in self.instances:
            raise RClientResponseError("not found", status_code=404, response_text="")
        del self.instances[instance_id]
        self.key_to_instance = {k: v for k, v in self.key_to_instance.items() if v != instance_id}


@pytest.fixture()
def _remote_services(settings) -> Iterator[None]:
    """Store remote mysql and redis services which support idempotent provision, and configure their plans."""
    store = get_remote_store()
    config = collector.RemoteSvcConfig.from_json(
        {
            "name": "remote_services",
            "endpoint_url": "http://faked-host",
            "provision_params_tmpl": {"engine_app_name": "{engine_app.name}"},
            "jwt_auth_conf": {"iss": "foo", "key": "s1"},
        }
    )
    with mock.patch("requests.get") as mocked_get:
        mocked_get.return_value = mock_json_response(copy.deepcopy(REMOTE_SERVICES_JSON))
        services = collector.RemoteSvcFetcher(config).fetch()
    store.bulk_upsert(services, meta_info={"version": "2.0.4"}, source_config=config)
    settings.PLATFORM_SERVICE_PLANS = {
        PLATFORM: {"mysql": {"plan_id": MYSQL_PLAN_ID}, "redis": {"plan_id": REDIS_PLAN_ID}},
    }
    yield
    store.empty()


@pytest.fixture()
def fake_remote(_remote_services) -> Iterator[FakeRemoteServices]:
    """Replace the remote service client with in-memory remote services."""
    remote = FakeRemoteServices()
    with mock.patch("paasng.accessories.servicehub.platform_services.RemoteServiceClient", return_value=remote):
        yield remote


@pytest.fixture()
def mgr() -> PlatformServiceInstanceManager:
    """The manager of the instances of AppSpark."""
    return PlatformServiceInstanceManager(PLATFORM)


def test_get_platform_by_client_role():
    assert get_platform_by_client_role(ClientRole.APP_SPARK) == "app_spark"
    assert get_platform_by_client_role(ClientRole.AIDEV) is None


@pytest.mark.usefixtures("_remote_services")
class TestGetPlatformServicePlan:
    def test_configured(self, settings):
        settings.PLATFORM_SERVICE_PLANS[PLATFORM]["mysql"]["params"] = {"tenant_id": "{tenant_id}"}

        plan = get_platform_service_plan(PLATFORM, "mysql")

        assert plan.service.name == "mysql"
        assert plan.plan_id == MYSQL_PLAN_ID
        assert plan.params_tmpl == {"tenant_id": "{tenant_id}"}

    @pytest.mark.parametrize(
        ("platform", "service_name", "conf"),
        [
            # 其他平台没有配置
            ("other", "mysql", None),
            # 平台下没有配置该服务
            (PLATFORM, "rabbitmq", None),
            (PLATFORM, "mysql", {}),
            (PLATFORM, "mysql", {"plan_id": str(uuid.uuid4())}),
            (PLATFORM, "mysql", {"plan_id": "invalid-uuid"}),
            # 配置了但远程服务不存在
            (PLATFORM, "not-exists", {"plan_id": MYSQL_PLAN_ID}),
        ],
    )
    def test_not_configured(self, settings, platform, service_name, conf):
        if conf is not None:
            settings.PLATFORM_SERVICE_PLANS[PLATFORM][service_name] = conf

        with pytest.raises(PlatformServicePlanNotConfigured):
            get_platform_service_plan(platform, service_name)

    def test_idempotent_provision_unsupported(self):
        """并发申请只建一个实例依赖远程服务的幂等创建，不支持时视为未配置。"""
        store = get_remote_store()
        store.bulk_upsert(
            [store.get(MYSQL_SERVICE_ID)],
            meta_info={"version": "2.0.3"},
            source_config=store.get_source_config(MYSQL_SERVICE_ID),
        )

        with pytest.raises(PlatformServicePlanNotConfigured):
            get_platform_service_plan(PLATFORM, "mysql")


class TestEnsure:
    def test_provision(self, fake_remote, mgr):
        """首次申请：用平台方案和幂等键建实例，登记一条记录，返回实例 ID 和与应用环境变量同名的连接信息。"""
        info = mgr.ensure("mysql", KEY, TENANT_ID, operator="admin")

        assert fake_remote.provision_calls == [
            {
                "service_id": MYSQL_SERVICE_ID,
                "plan_id": MYSQL_PLAN_ID,
                "params": {"engine_app_name": f"{PLATFORM}-{KEY}", "operator": "admin"},
            }
        ]
        assert info.instance_id == fake_remote.key_to_instance[(MYSQL_SERVICE_ID, f"{PLATFORM}-{KEY}")]
        assert info.credentials == {
            "MYSQL_HOST": "10.0.0.1",
            "MYSQL_PORT": "3306",
            "MYSQL_NAME": "db-1",
            "MYSQL_USER": "spark",
            "MYSQL_PASSWORD": "s3cret",
        }
        record = PlatformServiceInstance.objects.get(instance_id=info.instance_id)
        assert record.platform == PLATFORM
        assert record.idempotency_key == KEY
        assert record.tenant_id == TENANT_ID
        assert str(record.service_id) == MYSQL_SERVICE_ID
        assert str(record.plan_id) == MYSQL_PLAN_ID

    def test_extra_params(self, fake_remote, mgr, settings):
        """额外参数按模板渲染，但不能覆盖远程服务的幂等键。"""
        settings.PLATFORM_SERVICE_PLANS[PLATFORM]["mysql"]["params"] = {
            "tenant_id": "{tenant_id}",
            "app_developers": '["{operator}"]',
            "remark": "{platform}/{idempotency_key}",
            "engine_app_name": "overridden",
        }

        mgr.ensure("mysql", KEY, TENANT_ID, operator="admin")

        assert fake_remote.provision_calls[0]["params"] == {
            "tenant_id": TENANT_ID,
            "app_developers": '["admin"]',
            "remark": f"{PLATFORM}/{KEY}",
            "operator": "admin",
            "engine_app_name": f"{PLATFORM}-{KEY}",
        }

    def test_repeated(self, fake_remote, mgr):
        """相同幂等键重复申请返回同一实例，不再调用远程建实例。"""
        first = mgr.ensure("mysql", KEY, TENANT_ID)
        second = mgr.ensure("mysql", KEY, TENANT_ID)

        assert first == second
        assert len(fake_remote.provision_calls) == 1
        assert PlatformServiceInstance.objects.count() == 1

    def test_different_keys(self, fake_remote, mgr):
        """不同幂等键得到不同实例，平台可以按需为同一对象申请多个实例。"""
        first = mgr.ensure("mysql", KEY, TENANT_ID)
        second = mgr.ensure("mysql", f"{KEY}-test", TENANT_ID)

        assert first.instance_id != second.instance_id
        assert len(fake_remote.instances) == 2

    def test_registered_by_concurrent_request(self, fake_remote, mgr):
        """并发申请时，另一个请求已先写入登记，本请求复用该记录，不新增登记。"""
        other = mgr.ensure("mysql", KEY, TENANT_ID)

        with mock.patch.object(PlatformServiceInstance.objects, "filter") as mocked_filter:
            mocked_filter.return_value.first.return_value = None
            info = mgr.ensure("mysql", KEY, TENANT_ID)

        assert info == other
        assert len(fake_remote.instances) == 1
        assert PlatformServiceInstance.objects.count() == 1

    def test_multiple_services(self, fake_remote, mgr):
        """相同幂等键在不同服务下各有一个实例，凭证前缀按服务名区分。"""
        mysql = mgr.ensure("mysql", KEY, TENANT_ID)
        redis = mgr.ensure("redis", KEY, TENANT_ID)

        assert "MYSQL_HOST" in mysql.credentials
        assert "REDIS_HOST" in redis.credentials
        assert len(fake_remote.instances) == 2

    def test_platforms_isolated(self, fake_remote, mgr, settings):
        """不同平台使用相同的幂等键互不影响。"""
        settings.PLATFORM_SERVICE_PLANS["other"] = {"mysql": {"plan_id": MYSQL_PLAN_ID}}
        info = mgr.ensure("mysql", KEY, TENANT_ID)

        other = PlatformServiceInstanceManager("other").ensure("mysql", KEY, TENANT_ID)

        assert other.instance_id != info.instance_id
        assert fake_remote.provision_calls[1]["params"]["engine_app_name"] == f"other-{KEY}"

    def test_service_renamed(self, fake_remote, mgr, settings):
        """登记按服务 ID 记录，远程服务改名后用新名称和同一幂等键仍得到原实例。"""
        info = mgr.ensure("mysql", KEY, TENANT_ID)
        store = get_remote_store()
        service = store.get(MYSQL_SERVICE_ID)
        service["name"] = "gcs_mysql"
        store.bulk_upsert(
            [service], meta_info={"version": "2.0.4"}, source_config=store.get_source_config(MYSQL_SERVICE_ID)
        )
        settings.PLATFORM_SERVICE_PLANS[PLATFORM]["gcs_mysql"] = {"plan_id": MYSQL_PLAN_ID}

        renamed = mgr.ensure("gcs_mysql", KEY, TENANT_ID)

        assert renamed.instance_id == info.instance_id
        assert renamed.credentials["GCS_MYSQL_NAME"] == "db-1"
        assert len(fake_remote.provision_calls) == 1

    def test_not_configured(self, fake_remote, mgr, settings):
        """未配置方案时不调用远程服务建实例，各种未配置的情况见 TestGetPlatformServicePlan。"""
        settings.PLATFORM_SERVICE_PLANS = {}

        with pytest.raises(PlatformServicePlanNotConfigured):
            mgr.ensure("mysql", KEY, TENANT_ID)
        assert not fake_remote.provision_calls

    def test_provision_failed(self, fake_remote, mgr):
        """建实例失败不写登记表。"""
        with (
            mock.patch.object(fake_remote, "idempotent_provision_instance", side_effect=RuntimeError("boom")),
            pytest.raises(ProvisionInstanceError),
        ):
            mgr.ensure("mysql", KEY, TENANT_ID)

        assert not PlatformServiceInstance.objects.exists()

    def test_instance_missing(self, fake_remote, mgr):
        """登记的实例在远程服务中已被删除时，丢弃登记并用同一幂等键重新建实例。"""
        first = mgr.ensure("mysql", KEY, TENANT_ID)
        fake_remote.delete_instance_synchronously(first.instance_id)

        second = mgr.ensure("mysql", KEY, TENANT_ID)

        assert second.instance_id != first.instance_id
        assert list(PlatformServiceInstance.objects.values_list("instance_id", flat=True)) == [
            uuid.UUID(second.instance_id)
        ]

    def test_instance_missing_but_returned_again(self, fake_remote, mgr):
        """远程服务仍按幂等键返回已删除的实例时报错。"""
        mgr.ensure("mysql", KEY, TENANT_ID)
        fake_remote.instances.clear()

        with pytest.raises(SvcInstanceNotAvailableError):
            mgr.ensure("mysql", KEY, TENANT_ID)

    def test_no_app_or_attachment_created(self, fake_remote, mgr):
        """平台实例不创建应用，也不产生应用的增强服务绑定关系。"""
        app_count = Application.objects.count()

        mgr.ensure("mysql", KEY, TENANT_ID)

        assert Application.objects.count() == app_count
        assert not RemoteServiceModuleAttachment.objects.filter(service_id=MYSQL_SERVICE_ID).exists()
        assert not RemoteServiceEngineAppAttachment.objects.filter(service_id=MYSQL_SERVICE_ID).exists()


class TestGet:
    def test_get(self, fake_remote, mgr):
        info = mgr.ensure("mysql", KEY, TENANT_ID)

        assert mgr.get(info.instance_id) == info

    @pytest.mark.parametrize("instance_id", [str(uuid.uuid4()), "invalid-uuid"])
    def test_not_registered(self, fake_remote, mgr, instance_id):
        assert mgr.get(instance_id) is None

    def test_other_platform(self, fake_remote, mgr, settings):
        """其他平台的实例视为不存在。"""
        settings.PLATFORM_SERVICE_PLANS["other"] = {"mysql": {"plan_id": MYSQL_PLAN_ID}}
        other = PlatformServiceInstanceManager("other").ensure("mysql", KEY, TENANT_ID)

        assert mgr.get(other.instance_id) is None

    def test_instance_missing(self, fake_remote, mgr):
        """登记的实例在远程服务中已被删除时，丢弃登记并视为不存在。"""
        info = mgr.ensure("mysql", KEY, TENANT_ID)
        fake_remote.instances.clear()

        assert mgr.get(info.instance_id) is None
        assert not PlatformServiceInstance.objects.exists()

    def test_remote_error(self, fake_remote, mgr):
        info = mgr.ensure("mysql", KEY, TENANT_ID)

        error = RClientResponseError("server error", status_code=500, response_text="")
        with (
            mock.patch.object(fake_remote, "retrieve_instance", side_effect=error),
            pytest.raises(SvcInstanceNotAvailableError),
        ):
            mgr.get(info.instance_id)

    def test_uuid_mismatch(self, fake_remote, mgr):
        info = mgr.ensure("mysql", KEY, TENANT_ID)
        fake_remote.instances[info.instance_id]["uuid"] = str(uuid.uuid4())

        with pytest.raises(SvcInstanceNotAvailableError):
            mgr.get(info.instance_id)
        assert PlatformServiceInstance.objects.filter(instance_id=info.instance_id).exists()


class TestRelease:
    def test_release(self, fake_remote, mgr):
        """释放只删除指定实例的远程实例和登记，再次释放仍然成功。"""
        mysql = mgr.ensure("mysql", KEY, TENANT_ID)
        redis = mgr.ensure("redis", KEY, TENANT_ID)

        mgr.release(mysql.instance_id)
        assert list(PlatformServiceInstance.objects.values_list("instance_id", flat=True)) == [
            uuid.UUID(redis.instance_id)
        ]
        assert list(fake_remote.instances) == [redis.instance_id]

        mgr.release(mysql.instance_id)

    def test_other_platform(self, fake_remote, mgr, settings):
        """不能释放其他平台的实例。"""
        settings.PLATFORM_SERVICE_PLANS["other"] = {"mysql": {"plan_id": MYSQL_PLAN_ID}}
        other = PlatformServiceInstanceManager("other").ensure("mysql", KEY, TENANT_ID)

        mgr.release(other.instance_id)

        assert other.instance_id in fake_remote.instances
        assert PlatformServiceInstance.objects.filter(instance_id=other.instance_id).exists()

    def test_instance_already_deleted(self, fake_remote, mgr):
        """远程实例已不存在时，直接删除登记。"""
        info = mgr.ensure("mysql", KEY, TENANT_ID)
        fake_remote.instances.clear()

        mgr.release(info.instance_id)

        assert not PlatformServiceInstance.objects.exists()

    def test_delete_failed(self, fake_remote, mgr):
        """远程删除失败时保留登记，调用方可以重试。"""
        info = mgr.ensure("mysql", KEY, TENANT_ID)

        error = RClientResponseError("server error", status_code=500, response_text="")
        with (
            mock.patch.object(fake_remote, "delete_instance_synchronously", side_effect=error),
            pytest.raises(SvcInstanceDeleteError),
        ):
            mgr.release(info.instance_id)

        assert PlatformServiceInstance.objects.exists()
