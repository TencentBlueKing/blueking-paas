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
"""Test doubles for services/addons module."""

import copy
import json
import uuid
from contextlib import contextmanager
from typing import Dict, Iterator, List, Optional, Tuple
from unittest import mock

from django_dynamic_fixture import G

from paasng.accessories.servicehub.binding_policy.manager import SvcBindingPolicyManager
from paasng.accessories.servicehub.manager import mixed_service_mgr
from paasng.accessories.servicehub.remote import collector
from paasng.accessories.servicehub.remote import store as store_module
from paasng.accessories.servicehub.remote.exceptions import RClientResponseError
from paasng.accessories.servicehub.remote.store import MemoryStore
from paasng.accessories.servicehub.services import ServiceObj
from paasng.accessories.services.models import Plan, Service, ServiceCategory, ServiceInstance
from paasng.core.tenant.user import DEFAULT_TENANT_ID
from paasng.platform.modules.models.module import Module
from tests.utils.api import mock_json_response
from tests.utils.helpers import generate_random_string


def create_local_mysql_service() -> ServiceObj:
    """Create a local MySQL service with 2 random plans."""
    service = G(Service, name="MySQL", display_name_zh_cn="MySQL", category=G(ServiceCategory), logo_b64="dummy")
    # Create some plans
    G(Plan, name=generate_random_string(), service=service)
    G(Plan, name=generate_random_string(), service=service)
    return mixed_service_mgr.get(service.uuid)


def create_local_rabbitmq_service() -> ServiceObj:
    """Create a local RabbitMQ service with 2 random plans."""
    service = G(Service, name="rabbitmq", display_name_zh_cn="RabbitMQ", category=G(ServiceCategory), logo_b64="dummy")
    # Create some plans
    G(Plan, name=generate_random_string(), service=service)
    G(Plan, name=generate_random_string(), service=service)
    return mixed_service_mgr.get(service.uuid)


def provision_with_credentials(module: Module, service_obj: ServiceObj, credentials: dict[str, str]):
    """Bind a module with a given service and provision instances with credentials.

    **This function only supports local services.**

    :param credentials: A dictionary containing credentials for the service instance.
    """

    def _create_instance():
        """mocked function which creates a faked service instance"""
        svc = Service.objects.get(uuid=service_obj.uuid)
        return G(
            ServiceInstance,
            service=svc,
            plan=Plan.objects.filter(service=svc)[0],
            config="{}",
            credentials=json.dumps(credentials),
        )

    SvcBindingPolicyManager(service_obj, DEFAULT_TENANT_ID).set_uniform(plans=[service_obj.get_plans()[0].uuid])
    mixed_service_mgr.bind_service(service_obj, module)

    # provision service instances
    with mock.patch("paasng.accessories.services.models.Service.create_service_instance_by_plan") as mocker:
        mocker.side_effect = [_create_instance(), _create_instance()]
        for env in module.envs.all():
            for rel in mixed_service_mgr.list_unprovisioned_rels(env.engine_app):
                rel.provision()


def make_remote_service_data(service_id: str, name: str, plan_ids: List[str]) -> Dict:
    """Make the data of a remote service, which is returned by the remote service's index API."""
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


@contextmanager
def store_remote_services(services: List[Dict], version: Optional[str] = "2.0.4") -> Iterator[None]:
    """Store the remote services into an in-memory store, which replaces the global remote store until exit.

    The global remote store is backed by redis and shared by all xdist workers, services stored in it
    are visible to other tests, e.g. a service named "mysql" will be bound by the module creation tests,
    because the templates preset the "mysql" service. Only code which calls `get_remote_store()` at runtime
    sees the replaced store, `mixed_service_mgr` still uses the global one.

    :param services: The data of services, see `make_remote_service_data`.
    :param version: The version of the remote services, idempotent provision requires 2.0.4 or above.
    """
    store = MemoryStore()
    config = collector.RemoteSvcConfig.from_json(
        {
            "name": "faked_remote_services",
            "endpoint_url": "http://faked-host",
            "provision_params_tmpl": {"engine_app_name": "{engine_app.name}"},
            "jwt_auth_conf": {"iss": "foo", "key": "s1"},
        }
    )
    with mock.patch("requests.get") as mocked_get:
        mocked_get.return_value = mock_json_response(copy.deepcopy(services))
        fetched = collector.RemoteSvcFetcher(config).fetch()
    store.bulk_upsert(fetched, meta_info={"version": version}, source_config=config)
    with mock.patch.object(store_module, "_g_services_store", store):
        yield


class StubRemoteServiceClient:
    """In-memory replacement of `RemoteServiceClient`, behaves like remote services built with paas-service SDK:

    - `idempotent_provision_instance` uses `params["engine_app_name"]` as the provision key, the same key
      returns the same instance, and a different plan with the same key is rejected.
    - Deleting an instance releases its provision key, so the key provisions a new instance afterwards.

    Each service is treated as a separate remote service deployment, so the provision keys of different
    services never conflict.
    """

    def __init__(self):
        self.instances: Dict[str, Dict] = {}
        self.provision_calls: List[Dict] = []
        self._provision_keys: Dict[Tuple[str, str], str] = {}
        self._created_count = 0

    def provision_instance(self, service_id: str, plan_id: str, instance_id: str, params: Dict) -> Dict:
        self.provision_calls.append({"service_id": service_id, "plan_id": plan_id, "params": params})
        return copy.deepcopy(self._create(instance_id, service_id, plan_id))

    def idempotent_provision_instance(self, service_id: str, plan_id: str, params: Dict) -> Dict:
        self.provision_calls.append({"service_id": service_id, "plan_id": plan_id, "params": params})
        provision_key = params.get("engine_app_name")
        if not provision_key:
            raise RClientResponseError("engine_app_name is required", status_code=400, response_text="")

        if instance_id := self._provision_keys.get((service_id, provision_key)):
            instance = self.instances[instance_id]
            if instance["plan_id"] != plan_id:
                raise RClientResponseError("provision key conflicts with plan", status_code=400, response_text="")
        else:
            instance = self._create(str(uuid.uuid4()), service_id, plan_id)
            self._provision_keys[(service_id, provision_key)] = instance["uuid"]
        return copy.deepcopy(instance)

    def retrieve_instance(self, instance_id: str) -> Dict:
        if instance_id not in self.instances:
            raise RClientResponseError("instance not found", status_code=404, response_text="")
        return copy.deepcopy(self.instances[instance_id])

    def delete_instance(self, instance_id: str):
        self.delete_instance_synchronously(instance_id)

    def delete_instance_synchronously(self, instance_id: str):
        if instance_id not in self.instances:
            raise RClientResponseError("instance not found", status_code=404, response_text="")
        del self.instances[instance_id]
        self._provision_keys = {k: v for k, v in self._provision_keys.items() if v != instance_id}

    def _create(self, instance_id: str, service_id: str, plan_id: str) -> Dict:
        self._created_count += 1
        self.instances[instance_id] = {
            "uuid": instance_id,
            "service_id": service_id,
            "plan_id": plan_id,
            "credentials": {
                "host": "127.0.0.1",
                "port": 3306,
                "name": f"instance-{self._created_count}",
                "user": "user",
                "password": "password",
            },
            "config": {},
            "created": "2026-01-01T00:00:00+00:00",
        }
        return self.instances[instance_id]
