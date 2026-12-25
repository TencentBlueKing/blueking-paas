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

"""The owner reads MySQL add-on status; nobody else can, and reading never provisions."""

from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING

import pytest
from asgiref.sync import sync_to_async

from app_spark_api.addons.constants import AddonKind
from app_spark_api.addons.models import ProjectAddon
from app_spark_api.addons.services import aensure_addon
from app_spark_api.core.projects.models import Project
from app_spark_api.core.tenant.user import get_tenant
from app_spark_api.publication.models import BkPaaSAppBinding
from tests.helpers import create_user

if TYPE_CHECKING:
    from tests.infras.bk_paas.fake_standalone_services import FakeStandaloneServices

pytestmark = pytest.mark.django_db(transaction=True)

PROJECT_ID = "spark-demo"
URL = f"/api/projects/{PROJECT_ID}/addons/mysql/"
EMPTY_CONNECTION = {
    "status": "not_enabled",
    "host": None,
    "port": None,
    "name": None,
    "username": None,
    "password": None,
    "admin_url": None,
}


@pytest.fixture()
async def owned_project(bk_user) -> Project:
    return await Project.objects.acreate(
        id=PROJECT_ID, name="Spark Demo", creator=bk_user, owner=bk_user, tenant_id=get_tenant(bk_user).id
    )


def _connection(**overrides):
    return {**EMPTY_CONNECTION, **overrides}


async def test_an_unused_project_reports_mysql_as_disabled(aapi_client, owned_project):
    response = await aapi_client.get(URL)

    assert response.status_code == HTTPStatus.OK
    assert response.json() == {"enabled": False, "preview": EMPTY_CONNECTION, "prod": EMPTY_CONNECTION}


async def test_reading_never_provisions_a_preview_instance(
    aapi_client, owned_project, fake_standalone_services: FakeStandaloneServices
):
    response = await aapi_client.get(URL)

    assert response.status_code == HTTPStatus.OK
    assert fake_standalone_services.provisioned == 0
    assert fake_standalone_services.instances == {}


async def test_a_first_request_in_progress_is_reported_as_requesting(
    aapi_client, owned_project, fake_standalone_services: FakeStandaloneServices
):
    await sync_to_async(ProjectAddon.objects.mark_requesting)(owned_project, AddonKind.MYSQL)

    response = await aapi_client.get(URL)

    assert response.status_code == HTTPStatus.OK
    body = response.json()
    assert body["enabled"] is False
    assert body["preview"] == _connection(status="requesting")
    assert fake_standalone_services.provisioned == 0
    assert fake_standalone_services.requests == []


async def test_an_active_preview_returns_connection_fields(
    aapi_client, owned_project, fake_standalone_services: FakeStandaloneServices
):
    await aensure_addon(owned_project, AddonKind.MYSQL)
    instance_id = fake_standalone_services.instance_for(f"preview-{PROJECT_ID}")
    assert instance_id is not None
    credentials = fake_standalone_services.credentials(instance_id)

    response = await aapi_client.get(URL)

    assert response.status_code == HTTPStatus.OK
    body = response.json()
    assert body["enabled"] is True
    assert body["preview"] == _connection(
        status="active",
        host=credentials["MYSQL_HOST"],
        port=int(credentials["MYSQL_PORT"]),
        name=credentials["MYSQL_NAME"],
        username=credentials["MYSQL_USER"],
        password=credentials["MYSQL_PASSWORD"],
        admin_url=fake_standalone_services.admin_url(instance_id),
    )
    assert body["prod"] == _connection(status="not_published")


async def test_a_published_project_returns_production_credentials(
    aapi_client, owned_project, fake_standalone_services: FakeStandaloneServices
):
    await aensure_addon(owned_project, AddonKind.MYSQL)
    await BkPaaSAppBinding.objects.acreate(
        project=owned_project, app_code=PROJECT_ID, module_name="default", tenant_id=owned_project.tenant_id
    )
    prod_admin_url = "https://mysql-svc.example.com/authenticate?token=prod-jwt"
    fake_standalone_services.set_prod_credentials(
        PROJECT_ID,
        "default",
        "mysql",
        {
            "MYSQL_HOST": "prod.example.com",
            "MYSQL_PORT": "3306",
            "MYSQL_NAME": "prod-db",
            "MYSQL_USER": "prod-user",
            "MYSQL_PASSWORD": "prod-secret",
        },
        config={"admin_url": prod_admin_url},
    )

    response = await aapi_client.get(URL)

    assert response.status_code == HTTPStatus.OK
    body = response.json()
    assert body["prod"] == _connection(
        status="active",
        host="prod.example.com",
        port=3306,
        name="prod-db",
        username="prod-user",
        password="prod-secret",
        admin_url=prod_admin_url,
    )


async def test_gcs_mysql_credentials_are_accepted(
    aapi_client, owned_project, fake_standalone_services: FakeStandaloneServices
):
    await aensure_addon(owned_project, AddonKind.MYSQL)
    await BkPaaSAppBinding.objects.acreate(
        project=owned_project, app_code=PROJECT_ID, module_name="default", tenant_id=owned_project.tenant_id
    )
    fake_standalone_services.set_prod_credentials(
        PROJECT_ID,
        "default",
        "mysql",
        {
            "GCS_MYSQL_HOST": "gcs.example.com",
            "GCS_MYSQL_PORT": "3307",
            "GCS_MYSQL_NAME": "gcs-db",
            "GCS_MYSQL_USER": "gcs-user",
            "GCS_MYSQL_PASSWORD": "gcs-secret",
        },
    )

    response = await aapi_client.get(URL)

    assert response.json()["prod"] == _connection(
        status="active",
        host="gcs.example.com",
        port=3307,
        name="gcs-db",
        username="gcs-user",
        password="gcs-secret",
    )


async def test_an_unprovisioned_production_instance_is_reported(
    aapi_client, owned_project, fake_standalone_services: FakeStandaloneServices
):
    await aensure_addon(owned_project, AddonKind.MYSQL)
    await BkPaaSAppBinding.objects.acreate(
        project=owned_project, app_code=PROJECT_ID, module_name="default", tenant_id=owned_project.tenant_id
    )
    fake_standalone_services.set_prod_credentials(PROJECT_ID, "default", "mysql", {})

    response = await aapi_client.get(URL)

    assert response.json()["prod"] == _connection(status="not_provisioned")


async def test_another_user_cannot_see_the_addon(aapi_client, owned_project):
    other = create_user(username="intruder")
    aapi_client.force_login(other)

    response = await aapi_client.get(URL)

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.json()["code"] == "RESOURCE_NOT_FOUND"
