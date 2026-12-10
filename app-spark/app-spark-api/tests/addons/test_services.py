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

"""Enabling and releasing a project's add-on services against an in-memory developer center."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx2
import pytest

from app_spark_api.addons.constants import ADDON_SPECS, AddonKind
from app_spark_api.addons.exceptions import AddonNotConfiguredError, AddonUnavailableError
from app_spark_api.addons.models import ProjectAddon
from app_spark_api.addons.services import aensure_addon, arelease_project_addons
from app_spark_api.core.projects.models import Project
from app_spark_api.infras.bk_paas import BkPaaSApiError, BkPaaSClient, BkPaaSConfigurationError

pytestmark = pytest.mark.django_db(transaction=True)

TENANT = "t1"
MYSQL = AddonKind.MYSQL


@pytest.fixture
async def spark_project() -> Project:
    return await Project.objects.acreate(
        id="spark-demo", name="Spark Demo", creator="spark-owner", owner="spark-owner", tenant_id=TENANT
    )


def test_every_kind_says_how_to_request_it():
    assert set(ADDON_SPECS) == set(AddonKind)


async def test_a_deployment_registering_the_service_under_another_name_is_configured_by_name(
    spark_project, fake_standalone_services, settings
):
    fake_standalone_services.service_name = "gcs_mysql"
    with pytest.raises(AddonNotConfiguredError):
        await aensure_addon(spark_project, MYSQL)

    settings.BKPAAS_ADDON_SERVICE_NAMES = {"mysql": "gcs_mysql"}
    await aensure_addon(spark_project, MYSQL)

    assert fake_standalone_services.requests[-1].url.path.endswith(
        "/standalone_services/services/gcs_mysql/instances/"
    )
    assert fake_standalone_services.provisioned == 1


async def test_the_first_ensure_enables_and_records_the_addon(spark_project, fake_standalone_services):
    env = await aensure_addon(spark_project, MYSQL, operator="alice")

    instance_id = fake_standalone_services.instance_for("preview-spark-demo")
    assert instance_id is not None
    assert env == fake_standalone_services.credentials(instance_id)
    record = await ProjectAddon.objects.aget(project=spark_project, kind=MYSQL)
    assert (record.preview_instance_id, record.preview_plan, record.tenant_id, record.preview_released_at) == (
        instance_id,
        "default",
        TENANT,
        None,
    )


async def test_ensuring_again_returns_the_same_instance_and_only_touches_the_last_use(
    spark_project, fake_standalone_services
):
    first = await aensure_addon(spark_project, MYSQL)
    past = datetime(2026, 1, 1, tzinfo=UTC)
    await ProjectAddon.objects.filter(project=spark_project).aupdate(enabled_at=past, last_used_at=past)

    second = await aensure_addon(spark_project, MYSQL)

    assert second == first
    assert fake_standalone_services.provisioned == 1
    record = await ProjectAddon.objects.aget(project=spark_project, kind=MYSQL)
    assert record.enabled_at == past
    assert record.last_used_at > past


async def test_ensuring_records_the_plan_the_instance_was_requested_on(spark_project, fake_standalone_services):
    await aensure_addon(spark_project, MYSQL)
    await ProjectAddon.objects.filter(project=spark_project).aupdate(preview_plan="")

    await aensure_addon(spark_project, MYSQL)

    assert (await ProjectAddon.objects.aget(project=spark_project, kind=MYSQL)).preview_plan == "default"


async def test_concurrent_ensures_leave_one_instance_and_one_record(spark_project, fake_standalone_services):
    results = await asyncio.gather(*(aensure_addon(spark_project, MYSQL) for _ in range(5)))

    assert all(env == results[0] for env in results)
    assert fake_standalone_services.provisioned == 1
    assert await ProjectAddon.objects.filter(project=spark_project).acount() == 1


async def test_a_lost_record_is_restored_without_creating_another_instance(spark_project, fake_standalone_services):
    first = await aensure_addon(spark_project, MYSQL)
    await ProjectAddon.objects.filter(project=spark_project).adelete()

    second = await aensure_addon(spark_project, MYSQL)

    assert second == first
    assert fake_standalone_services.provisioned == 1
    record = await ProjectAddon.objects.aget(project=spark_project, kind=MYSQL)
    assert record.preview_instance_id == fake_standalone_services.instance_for("preview-spark-demo")


async def test_ensuring_after_a_release_records_the_new_instance_and_keeps_the_enabled_time(
    spark_project, fake_standalone_services
):
    await aensure_addon(spark_project, MYSQL)
    enabled_at = (await ProjectAddon.objects.aget(project=spark_project, kind=MYSQL)).enabled_at
    await arelease_project_addons(spark_project)

    await aensure_addon(spark_project, MYSQL)

    record = await ProjectAddon.objects.aget(project=spark_project, kind=MYSQL)
    assert record.preview_instance_id == fake_standalone_services.instance_for("preview-spark-demo")
    assert record.preview_released_at is None
    assert record.enabled_at == enabled_at
    assert fake_standalone_services.provisioned == 2


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(400, json={"code": "STANDALONE_SERVICE_NOT_CONFIGURED", "detail": "未配置"}),
        httpx2.Response(403, json={"code": "SYSAPI_CLIENT_PERM_DENIED", "detail": "无权限"}),
    ],
)
async def test_a_deployment_without_a_plan_records_nothing(spark_project, fake_standalone_services, answer):
    fake_standalone_services.failure = answer

    with pytest.raises(AddonNotConfiguredError):
        await aensure_addon(spark_project, MYSQL)

    assert not await ProjectAddon.objects.aexists()


async def test_an_unconfigured_client_counts_as_not_configured(spark_project, monkeypatch):
    def unconfigured() -> BkPaaSClient:
        raise BkPaaSConfigurationError("BK_API_URL_TMPL is required")

    monkeypatch.setattr(BkPaaSClient, "from_settings", unconfigured)

    with pytest.raises(AddonNotConfiguredError):
        await aensure_addon(spark_project, MYSQL)


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(400, json={"code": "CANNOT_PROVISION_INSTANCE", "detail": "建库失败"}),
        httpx2.Response(400, json={"code": "CANNOT_READ_INSTANCE_INFO", "detail": "读取失败"}),
        httpx2.Response(502, json={"code": 1650201, "message": "upstream unavailable"}),
        httpx2.Response(200, text="not json"),
    ],
)
async def test_a_failed_provision_is_retryable_and_records_nothing(spark_project, fake_standalone_services, answer):
    fake_standalone_services.failure = answer

    with pytest.raises(AddonUnavailableError):
        await aensure_addon(spark_project, MYSQL)

    assert not await ProjectAddon.objects.aexists()


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(409, json={"code": "STANDALONE_SERVICE_KEY_CONFLICT", "detail": "幂等键已用于其他方案"}),
        httpx2.Response(400, json={"code": "VALIDATION_ERROR", "detail": "key 不合法"}),
    ],
)
async def test_an_unexpected_refusal_is_raised_as_is(spark_project, fake_standalone_services, answer):
    """Retrying cannot fix these: this service and the developer center disagree, which is an internal error."""
    fake_standalone_services.failure = answer

    with pytest.raises(BkPaaSApiError):
        await aensure_addon(spark_project, MYSQL)

    assert not await ProjectAddon.objects.aexists()


async def test_releasing_deletes_the_instance_and_keeps_the_record(spark_project, fake_standalone_services):
    await aensure_addon(spark_project, MYSQL)

    await arelease_project_addons(spark_project)

    assert fake_standalone_services.instances == {}
    record = await ProjectAddon.objects.aget(project=spark_project, kind=MYSQL)
    assert record.preview_instance_id == ""
    assert record.preview_released_at is not None
    assert record.preview_plan == "default"


async def test_releasing_a_project_without_addons_does_not_call_the_developer_center(
    spark_project, fake_standalone_services
):
    await arelease_project_addons(spark_project)

    assert fake_standalone_services.requests == []


async def test_a_failed_release_keeps_the_record_for_a_retry(spark_project, fake_standalone_services):
    await aensure_addon(spark_project, MYSQL)
    instance_id = fake_standalone_services.instance_for("preview-spark-demo")
    fake_standalone_services.failure = httpx2.Response(
        400, json={"code": "CANNOT_DESTROY_SERVICE", "detail": "删除失败"}
    )

    with pytest.raises(BkPaaSApiError):
        await arelease_project_addons(spark_project)

    record = await ProjectAddon.objects.aget(project=spark_project, kind=MYSQL)
    assert (record.preview_instance_id, record.preview_released_at) == (instance_id, None)

    fake_standalone_services.failure = None
    await arelease_project_addons(spark_project)
    assert (await ProjectAddon.objects.aget(project=spark_project, kind=MYSQL)).preview_instance_id == ""
