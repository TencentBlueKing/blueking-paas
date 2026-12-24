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

"""An in-memory developer center answering the standalone service endpoints over HTTP.

Tests go through the real BkPaaSClient, so the wire contract (paths, bodies, the 204 on release)
is exercised as well as the behaviour on top of it.
"""

import json
import re
import uuid
from typing import Any

import httpx2

from app_spark_api.infras.bk_paas import BkPaaSClient

BASE_URL = "https://bkapi.example.com/api/bkpaas3/prod"

_ENSURE_PATH = re.compile(r"^/api/bkpaas3/prod/system/standalone_services/services/(?P<service>[^/]+)/instances/$")
_INSTANCE_PATH = re.compile(r"^/api/bkpaas3/prod/system/standalone_services/instances/(?P<instance_id>[^/]+)/$")
_CREDENTIALS_PATH = re.compile(
    r"^/api/bkpaas3/prod/system/bkapps/applications/(?P<code>[^/]+)/modules/(?P<module>[^/]+)"
    r"/envs/(?P<environment>[^/]+)/service_bindings/(?P<service>[^/]+)/$"
)


class FakeStandaloneServices:
    """Hands out one MySQL instance per idempotency key, as the developer center does.

    Set ``failure`` to answer every request with that response instead, ``failure_after_provision``
    to provision the instance but answer the ensure with that response (the outcome the caller
    cannot tell apart from a failure), and ``service_name`` / ``plan`` to register MySQL under
    another name or plan, as some deployments do.

    Production credentials are keyed by ``(app_code, module, environment, service_name)``. Leave a
    key unset to answer 404 (unbound); set it to ``{}`` for CANNOT_READ_INSTANCE_INFO.
    """

    def __init__(self) -> None:
        self.service_name = "mysql"
        self.plan = "default"
        self.requests: list[httpx2.Request] = []
        # instance ID -> idempotency key
        self.instances: dict[str, str] = {}
        self.provisioned = 0
        self.failure: httpx2.Response | None = None
        self.failure_after_provision: httpx2.Response | None = None
        self.prod_credentials: dict[tuple[str, str, str, str], tuple[dict[str, str], dict[str, Any]]] = {}

    def client(self) -> BkPaaSClient:
        return BkPaaSClient(BASE_URL, "bk-app-spark", "secret", transport=httpx2.MockTransport(self._handle))

    def instance_for(self, key: str) -> str | None:
        return next((iid for iid, held_key in self.instances.items() if held_key == key), None)

    def set_prod_credentials(
        self,
        code: str,
        module: str,
        service_name: str,
        credentials: dict[str, str],
        *,
        config: dict[str, Any] | None = None,
        environment: str = "prod",
    ) -> None:
        self.prod_credentials[(code, module, environment, service_name)] = (credentials, config or {})

    @staticmethod
    def admin_url(instance_id: str) -> str:
        return f"https://mysql-svc.example.com/authenticate?token=preview-{instance_id[:8]}"

    @staticmethod
    def credentials(instance_id: str) -> dict[str, str]:
        return {
            "MYSQL_HOST": "10.0.0.1",
            "MYSQL_PORT": "3306",
            "MYSQL_NAME": f"db-{instance_id[:8]}",
            "MYSQL_USER": f"user-{instance_id[:8]}",
            "MYSQL_PASSWORD": " s3cret ",
        }

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.failure is not None:
            return self.failure

        if (match := _ENSURE_PATH.match(request.url.path)) and request.method == "POST":
            return self._ensure(match["service"], json.loads(request.content))
        if match := _INSTANCE_PATH.match(request.url.path):
            if request.method == "GET":
                return self._get(match["instance_id"])
            if request.method == "DELETE":
                self.instances.pop(match["instance_id"], None)
                return httpx2.Response(204)
        if (match := _CREDENTIALS_PATH.match(request.url.path)) and request.method == "GET":
            return self._get_prod_credentials(match["code"], match["module"], match["environment"], match["service"])
        return httpx2.Response(404, json={"code": 40400, "message": "resource not found"})

    def _get_prod_credentials(self, code: str, module: str, environment: str, service: str) -> httpx2.Response:
        key = (code, module, environment, service)
        if key not in self.prod_credentials:
            return httpx2.Response(404, json={"detail": "Not found."})
        credentials, config = self.prod_credentials[key]
        if not credentials:
            return httpx2.Response(400, json={"code": "CANNOT_READ_INSTANCE_INFO", "detail": "未分配实例"})
        return httpx2.Response(200, json={"credentials": credentials, "config": config})

    def _ensure(self, service: str, body: dict) -> httpx2.Response:
        if (service, body.get("plan")) != (self.service_name, self.plan):
            return httpx2.Response(400, json={"code": "STANDALONE_SERVICE_NOT_CONFIGURED", "detail": "not configured"})

        instance_id = self.instance_for(body["key"])
        if instance_id is None:
            instance_id = str(uuid.uuid4())
            self.instances[instance_id] = body["key"]
            self.provisioned += 1
        if self.failure_after_provision is not None:
            return self.failure_after_provision
        return httpx2.Response(
            200,
            json={
                "instance_id": instance_id,
                "credentials": self.credentials(instance_id),
                "config": {"admin_url": self.admin_url(instance_id)},
            },
        )

    def _get(self, instance_id: str) -> httpx2.Response:
        if instance_id not in self.instances:
            return httpx2.Response(
                404, json={"code": "STANDALONE_SERVICE_INSTANCE_NOT_FOUND", "detail": "instance not found"}
            )
        return httpx2.Response(
            200,
            json={
                "instance_id": instance_id,
                "credentials": self.credentials(instance_id),
                "config": {"admin_url": self.admin_url(instance_id)},
            },
        )
