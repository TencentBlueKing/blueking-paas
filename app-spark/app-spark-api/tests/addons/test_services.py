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
from django.core.exceptions import ImproperlyConfigured

from app_spark_api.addons import specs
from app_spark_api.addons.constants import AddonKind, AddonSpec, PreviewStatus
from app_spark_api.addons.exceptions import AddonNotConfiguredError, AddonUnavailableError
from app_spark_api.addons.models import ProjectAddon, ProjectAddonManager
from app_spark_api.addons.services import aensure_addon, arelease_project_addons, parse_mysql_connection
from app_spark_api.core.projects.models import Project
from app_spark_api.infras.bk_paas import BkPaaSApiError, BkPaaSClient, BkPaaSConfigurationError
from tests.conftest import DEFAULT_ADDONS

pytestmark = pytest.mark.django_db(transaction=True)

TENANT = "t1"
MYSQL = AddonKind.MYSQL
KEY = "preview-spark-demo"

NOT_CONFIGURED = httpx2.Response(400, json={"code": "STANDALONE_SERVICE_NOT_CONFIGURED", "detail": "未配置"})
CANNOT_READ = httpx2.Response(400, json={"code": "CANNOT_READ_INSTANCE_INFO", "detail": "读取失败"})


@pytest.fixture
async def spark_project() -> Project:
    return await Project.objects.acreate(
        id="spark-demo", name="Spark Demo", creator="spark-owner", owner="spark-owner", tenant_id=TENANT
    )


async def get_record(project: Project) -> ProjectAddon:
    return await ProjectAddon.objects.aget(project=project, kind=MYSQL)


async def test_an_unconfigured_addon_is_refused_without_calling_the_developer_center(
    spark_project, fake_standalone_services, settings
):
    settings.BKPAAS_ADDONS = {}

    with pytest.raises(AddonNotConfiguredError):
        await aensure_addon(spark_project, MYSQL)

    assert fake_standalone_services.requests == []
    assert not await ProjectAddon.objects.filter(project=spark_project, kind=MYSQL).aexists()


async def test_a_deployment_registering_the_service_under_another_name_is_configured_by_name(
    spark_project, fake_standalone_services, settings
):
    fake_standalone_services.service_name = "gcs_mysql"
    settings.BKPAAS_ADDONS = {"mysql": {"service_name": "mysql", "plan": "default"}}
    with pytest.raises(AddonNotConfiguredError):
        await aensure_addon(spark_project, MYSQL)

    settings.BKPAAS_ADDONS = {"mysql": {"service_name": "gcs_mysql", "plan": "default"}}
    await aensure_addon(spark_project, MYSQL)

    assert fake_standalone_services.requests[-1].url.path.endswith(
        "/standalone_services/services/gcs_mysql/instances/"
    )
    assert fake_standalone_services.provisioned == 1


async def test_a_deployment_can_request_instances_on_another_plan(spark_project, fake_standalone_services, settings):
    fake_standalone_services.plan = "large"
    settings.BKPAAS_ADDONS = {"mysql": {"service_name": "mysql", "plan": "large"}}

    await aensure_addon(spark_project, MYSQL)

    assert (await get_record(spark_project)).preview_plan == "large"
    assert fake_standalone_services.provisioned == 1


@pytest.mark.parametrize(
    "addons",
    [
        {"mysql": "gcs_mysql"},
        {"mysql": {"servicename": "gcs_mysql", "plan": "default"}},
        {"mysql": {"service_name": "mysql"}},
        {"mysql": {"plan": "default"}},
        {"mysql": {"service_name": "mysql", "plan": ""}},
        {"mysql": {"service_name": "mysql", "plan": 1}},
    ],
)
def test_a_misconfigured_deployment_refuses_to_start(settings, addons):
    settings.BKPAAS_ADDONS = addons
    with pytest.raises(ImproperlyConfigured):
        specs.check_addon_settings()


def test_an_empty_deployment_starts_and_treats_addons_as_unconfigured(settings):
    settings.BKPAAS_ADDONS = {}
    specs.check_addon_settings()

    with pytest.raises(AddonNotConfiguredError):
        specs.get_addon_spec(MYSQL)


def test_extra_kinds_in_settings_are_ignored_at_startup(settings):
    settings.BKPAAS_ADDONS = {**DEFAULT_ADDONS, "redis": {"service_name": "redis", "plan": "default"}}
    specs.check_addon_settings()

    assert specs.get_addon_spec(MYSQL) == AddonSpec(service_name="mysql", plan="default")


async def test_the_first_ensure_enables_and_records_the_addon(spark_project, fake_standalone_services):
    env = await aensure_addon(spark_project, MYSQL, operator="alice")

    instance_id = fake_standalone_services.instance_for(KEY)
    assert instance_id is not None
    assert env == fake_standalone_services.credentials(instance_id)
    record = await get_record(spark_project)
    assert (record.preview_status, record.preview_instance_id, record.preview_plan, record.tenant_id) == (
        PreviewStatus.ACTIVE,
        instance_id,
        "default",
        TENANT,
    )
    assert record.enabled_at is not None


async def test_ensuring_again_returns_the_same_instance_and_keeps_the_enabled_time(
    spark_project, fake_standalone_services
):
    first = await aensure_addon(spark_project, MYSQL)
    past = datetime(2026, 1, 1, tzinfo=UTC)
    await ProjectAddon.objects.filter(project=spark_project).aupdate(enabled_at=past)

    second = await aensure_addon(spark_project, MYSQL)

    assert second == first
    assert fake_standalone_services.provisioned == 1
    assert (await get_record(spark_project)).enabled_at == past


async def test_ensuring_records_the_plan_the_instance_was_requested_on(spark_project, fake_standalone_services):
    await aensure_addon(spark_project, MYSQL)
    await ProjectAddon.objects.filter(project=spark_project).aupdate(preview_plan="")

    await aensure_addon(spark_project, MYSQL)

    assert (await get_record(spark_project)).preview_plan == "default"


async def test_concurrent_ensures_leave_one_instance_and_one_record(spark_project, fake_standalone_services):
    results = await asyncio.gather(*(aensure_addon(spark_project, MYSQL) for _ in range(5)))

    assert all(env == results[0] for env in results)
    assert fake_standalone_services.provisioned == 1
    assert await ProjectAddon.objects.filter(project=spark_project).acount() == 1
    assert (await get_record(spark_project)).preview_status == PreviewStatus.ACTIVE


async def test_a_lost_record_is_restored_without_creating_another_instance(spark_project, fake_standalone_services):
    first = await aensure_addon(spark_project, MYSQL)
    await ProjectAddon.objects.filter(project=spark_project).adelete()

    second = await aensure_addon(spark_project, MYSQL)

    assert second == first
    assert fake_standalone_services.provisioned == 1
    assert (await get_record(spark_project)).preview_instance_id == fake_standalone_services.instance_for(KEY)


async def test_ensuring_after_a_release_records_the_new_instance_and_keeps_the_enabled_time(
    spark_project, fake_standalone_services
):
    await aensure_addon(spark_project, MYSQL)
    enabled_at = (await get_record(spark_project)).enabled_at
    await arelease_project_addons(spark_project)

    await aensure_addon(spark_project, MYSQL)

    record = await get_record(spark_project)
    assert (record.preview_status, record.preview_instance_id) == (
        PreviewStatus.ACTIVE,
        fake_standalone_services.instance_for(KEY),
    )
    assert record.enabled_at == enabled_at
    assert fake_standalone_services.provisioned == 2


@pytest.mark.parametrize(
    "answer",
    [NOT_CONFIGURED, httpx2.Response(403, json={"code": "SYSAPI_CLIENT_PERM_DENIED", "detail": "无权限"})],
)
async def test_a_deployment_without_a_plan_leaves_a_record_without_an_instance(
    spark_project, fake_standalone_services, answer
):
    fake_standalone_services.failure = answer

    with pytest.raises(AddonNotConfiguredError):
        await aensure_addon(spark_project, MYSQL)

    record = await get_record(spark_project)
    assert (record.preview_status, record.enabled_at) == (PreviewStatus.RELEASED, None)
    assert "BkPaaSApiError" in record.last_error
    assert record.last_failed_at is not None


async def test_an_unconfigured_client_counts_as_not_configured(spark_project, monkeypatch):
    def unconfigured() -> BkPaaSClient:
        raise BkPaaSConfigurationError("BK_API_URL_TMPL is required")

    monkeypatch.setattr(BkPaaSClient, "from_settings", unconfigured)

    with pytest.raises(AddonNotConfiguredError):
        await aensure_addon(spark_project, MYSQL)

    record = await get_record(spark_project)
    assert record.preview_status == PreviewStatus.RELEASED
    assert record.last_error.startswith("BkPaaSConfigurationError")


async def test_losing_the_configuration_keeps_the_instance_the_project_holds(spark_project, fake_standalone_services):
    await aensure_addon(spark_project, MYSQL)
    instance_id = fake_standalone_services.instance_for(KEY)
    fake_standalone_services.failure = NOT_CONFIGURED

    with pytest.raises(AddonNotConfiguredError):
        await aensure_addon(spark_project, MYSQL)

    record = await get_record(spark_project)
    assert (record.preview_status, record.preview_instance_id) == (PreviewStatus.ACTIVE, instance_id)
    assert record.last_error


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(400, json={"code": "CANNOT_PROVISION_INSTANCE", "detail": "建库失败"}),
        CANNOT_READ,
        httpx2.Response(502, json={"code": 1650201, "message": "upstream unavailable"}),
        httpx2.Response(200, text="not json"),
    ],
)
async def test_a_failed_provision_is_retryable_and_leaves_the_outcome_unknown(
    spark_project, fake_standalone_services, answer
):
    fake_standalone_services.failure = answer

    with pytest.raises(AddonUnavailableError):
        await aensure_addon(spark_project, MYSQL)

    record = await get_record(spark_project)
    assert (record.preview_status, record.enabled_at) == (PreviewStatus.REQUESTING, None)
    assert record.last_error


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

    assert (await get_record(spark_project)).preview_status == PreviewStatus.REQUESTING


async def test_a_success_clears_the_last_failure(spark_project, fake_standalone_services):
    fake_standalone_services.failure = CANNOT_READ
    with pytest.raises(AddonUnavailableError):
        await aensure_addon(spark_project, MYSQL)

    fake_standalone_services.failure = None
    await aensure_addon(spark_project, MYSQL)

    record = await get_record(spark_project)
    assert (record.preview_status, record.last_error, record.last_failed_at) == (PreviewStatus.ACTIVE, "", None)


async def test_a_failure_on_a_held_instance_makes_its_outcome_unknown(spark_project, fake_standalone_services):
    """The developer center may have replaced a vanished instance under the same key before failing."""
    await aensure_addon(spark_project, MYSQL)
    fake_standalone_services.failure = CANNOT_READ

    with pytest.raises(AddonUnavailableError):
        await aensure_addon(spark_project, MYSQL)

    assert (await get_record(spark_project)).preview_status == PreviewStatus.REQUESTING


async def test_releasing_deletes_the_instance_and_keeps_the_record(spark_project, fake_standalone_services):
    await aensure_addon(spark_project, MYSQL)

    await arelease_project_addons(spark_project)

    assert fake_standalone_services.instances == {}
    record = await get_record(spark_project)
    assert (record.preview_status, record.preview_instance_id) == (PreviewStatus.RELEASED, "")
    assert record.enabled_at is not None


async def test_releasing_a_project_without_instances_does_not_call_the_developer_center(
    spark_project, fake_standalone_services
):
    await arelease_project_addons(spark_project)
    fake_standalone_services.failure = NOT_CONFIGURED
    with pytest.raises(AddonNotConfiguredError):
        await aensure_addon(spark_project, MYSQL)
    fake_standalone_services.requests.clear()

    await arelease_project_addons(spark_project)

    assert fake_standalone_services.requests == []


async def test_an_instance_provisioned_without_an_answer_is_found_and_released(
    spark_project, fake_standalone_services
):
    fake_standalone_services.failure_after_provision = CANNOT_READ
    with pytest.raises(AddonUnavailableError):
        await aensure_addon(spark_project, MYSQL)
    assert fake_standalone_services.instance_for(KEY) is not None

    fake_standalone_services.failure_after_provision = None
    await arelease_project_addons(spark_project)

    assert fake_standalone_services.instances == {}
    assert (await get_record(spark_project)).preview_status == PreviewStatus.RELEASED


async def test_an_instance_whose_record_could_not_be_written_is_found_and_released(
    spark_project, fake_standalone_services, monkeypatch
):
    def broken_record(*_args, **_kwargs):
        raise RuntimeError("database is gone")

    mark_active = ProjectAddonManager.mark_active
    monkeypatch.setattr(ProjectAddonManager, "mark_active", broken_record)
    with pytest.raises(RuntimeError):
        await aensure_addon(spark_project, MYSQL)
    assert (await get_record(spark_project)).preview_status == PreviewStatus.REQUESTING
    monkeypatch.setattr(ProjectAddonManager, "mark_active", mark_active)

    await arelease_project_addons(spark_project)

    assert fake_standalone_services.instances == {}
    assert (await get_record(spark_project)).preview_status == PreviewStatus.RELEASED


async def test_an_unknown_outcome_without_an_instance_is_released_after_finding_none(
    spark_project, fake_standalone_services
):
    """The request may never have reached the developer center; finding it out provisions one to release."""
    fake_standalone_services.failure = httpx2.Response(502, json={"code": 1650201, "message": "upstream down"})
    with pytest.raises(AddonUnavailableError):
        await aensure_addon(spark_project, MYSQL)

    fake_standalone_services.failure = None
    await arelease_project_addons(spark_project)

    assert fake_standalone_services.instances == {}
    assert (await get_record(spark_project)).preview_status == PreviewStatus.RELEASED


async def test_an_unknown_outcome_in_a_deployment_without_a_plan_counts_as_released(
    spark_project, fake_standalone_services
):
    fake_standalone_services.failure = CANNOT_READ
    with pytest.raises(AddonUnavailableError):
        await aensure_addon(spark_project, MYSQL)

    fake_standalone_services.failure = NOT_CONFIGURED
    await arelease_project_addons(spark_project)

    assert (await get_record(spark_project)).preview_status == PreviewStatus.RELEASED


async def test_an_unknown_outcome_is_not_counted_as_released_when_access_is_denied(
    spark_project, fake_standalone_services
):
    """Unlike an unconfigured service, a denied request says nothing about whether the instance exists."""
    fake_standalone_services.failure_after_provision = CANNOT_READ
    with pytest.raises(AddonUnavailableError):
        await aensure_addon(spark_project, MYSQL)

    fake_standalone_services.failure = httpx2.Response(
        403, json={"code": "SYSAPI_CLIENT_PERM_DENIED", "detail": "无权限"}
    )
    with pytest.raises(BkPaaSApiError):
        await arelease_project_addons(spark_project)

    assert (await get_record(spark_project)).preview_status == PreviewStatus.REQUESTING


async def test_a_failed_release_keeps_the_record_for_a_retry(spark_project, fake_standalone_services):
    await aensure_addon(spark_project, MYSQL)
    instance_id = fake_standalone_services.instance_for(KEY)
    fake_standalone_services.failure = httpx2.Response(
        400, json={"code": "CANNOT_DESTROY_SERVICE", "detail": "删除失败"}
    )

    with pytest.raises(BkPaaSApiError):
        await arelease_project_addons(spark_project)

    record = await get_record(spark_project)
    assert (record.preview_status, record.preview_instance_id) == (PreviewStatus.ACTIVE, instance_id)

    fake_standalone_services.failure = None
    await arelease_project_addons(spark_project)
    assert (await get_record(spark_project)).preview_status == PreviewStatus.RELEASED


@pytest.mark.parametrize(
    "env",
    [
        {
            "MYSQL_HOST": " 10.0.0.1 ",
            "MYSQL_PORT": "3306",
            "MYSQL_NAME": " db ",
            "MYSQL_USER": " u ",
            "MYSQL_PASSWORD": " p ",
        },
        {
            "GCS_MYSQL_HOST": " 10.0.0.2 ",
            "GCS_MYSQL_PORT": "3307",
            "GCS_MYSQL_NAME": " gdb ",
            "GCS_MYSQL_USER": " gu ",
            "GCS_MYSQL_PASSWORD": "   ",
        },
    ],
)
def test_parse_mysql_connection_accepts_either_prefix(env):
    connection = parse_mysql_connection(env)
    prefix = "MYSQL" if "MYSQL_HOST" in env else "GCS_MYSQL"

    assert connection is not None
    assert connection.host == env[f"{prefix}_HOST"]
    assert connection.port == int(env[f"{prefix}_PORT"])
    assert connection.name == env[f"{prefix}_NAME"]
    assert connection.username == env[f"{prefix}_USER"]
    assert connection.password == env[f"{prefix}_PASSWORD"]
    assert "password" not in repr(connection).lower()


def test_parse_mysql_connection_rejects_incomplete_groups():
    assert (
        parse_mysql_connection({"MYSQL_HOST": "10.0.0.1", "MYSQL_PORT": "3306", "MYSQL_NAME": "db", "MYSQL_USER": "u"})
        is None
    )
    assert parse_mysql_connection({}) is None
