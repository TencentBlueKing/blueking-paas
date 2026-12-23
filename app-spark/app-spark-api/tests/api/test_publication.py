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

"""The owner reads the publication state, starts, interrupts or unpublishes and clears the result; nobody else can."""

from datetime import UTC, datetime
from http import HTTPStatus

import httpx2
import pytest
from django.db import IntegrityError
from django.utils import timezone

from app_spark_api.agent.conversations.models import Conversation
from app_spark_api.agent.conversations.state_models import ConversationCheckpoint
from app_spark_api.core.projects.models import Project
from app_spark_api.core.tenant.user import get_tenant
from app_spark_api.infras.bk_paas import (
    AppBasicInfoValidation,
    AppFieldError,
    BkPaaSApiError,
    BkPaaSClient,
)
from app_spark_api.publication import steps
from app_spark_api.publication.models import BkPaaSAppBinding, PublicationTask
from app_spark_api.publication.packaging import PackagedSource
from tests.helpers import create_user
from tests.publication.fake import FakeBkPaaSClient

pytestmark = pytest.mark.django_db(transaction=True)

PROJECT_ID = "spark-demo"
URL = f"/api/projects/{PROJECT_ID}/publication/"
VERSIONS_URL = f"/api/projects/{PROJECT_ID}/versions/"


@pytest.fixture(autouse=True)
def packager(monkeypatch, settings) -> None:
    """只替换外部打包调用，版本选择走真实的项目检查点。"""

    settings.BKPAAS_URL = "https://bkpaas.example.com"

    async def package_version(project, version_id):
        return PackagedSource(f"{version_id}-abc1234", f"https://bkrepo.example.com/{version_id}")

    monkeypatch.setattr("app_spark_api.publication.packaging.apackage_version", package_version)


@pytest.fixture(autouse=True)
def bkpaas(monkeypatch) -> FakeBkPaaSClient:
    """Answer the developer center calls made within the request, and keep polls off RabbitMQ."""
    fake = FakeBkPaaSClient()
    monkeypatch.setattr(BkPaaSClient, "from_settings", lambda: fake)
    monkeypatch.setattr("app_spark_api.publication.tasks.schedule_deployment_prepare", lambda *args: None)
    monkeypatch.setattr("app_spark_api.publication.tasks.schedule_unpublish_poll", lambda *args: None)
    return fake


async def make_checkpoint(conversation, tag, **fields):
    return await ConversationCheckpoint.objects.acreate(
        conversation=conversation,
        tag=tag,
        commit=tag,
        run_id=tag,
        context_version=1,
        log_seq=0,
        ui_event_seq=0,
        **fields,
    )


@pytest.fixture()
async def owned_project(bk_user) -> Project:
    """项目所有者可发布 v1 和 v2，默认发布较新的 v2。"""

    project = await Project.objects.acreate(
        id=PROJECT_ID, name="Spark Demo", creator=bk_user, owner=bk_user, tenant_id=get_tenant(bk_user).id
    )
    first = await Conversation.objects.acreate(project=project, number=1, owner=bk_user, tenant_id=project.tenant_id)
    await make_checkpoint(first, "v1")
    await make_checkpoint(first, "v2")
    return project


async def post_publish(client, version_id: str = "v2", **extra):
    return await client.post(
        f"{URL}publish/", data={"version_id": version_id, **extra}, content_type="application/json"
    )


async def test_an_unpublished_project_has_nothing_to_show(aapi_client, owned_project):
    response = await aapi_client.get(URL)

    assert response.status_code == HTTPStatus.OK
    assert response.json() == {
        "online": None,
        "task": None,
        "last_failure": None,
        "unseen_result": None,
        "app_code": None,
        # 预填项目名称，按开发者中心的规则去掉空格。
        "default_app_name": "SparkDemo",
        "bkpaas_links": None,
        "latest_version_id": "v2",
        "version_summaries": {"v2": {"summary": "", "status": "unavailable"}},
    }


async def test_project_versions_limit_before_filtering_and_publish_selected(aapi_client, owned_project, bk_user):
    first = await Conversation.objects.aget(project=owned_project)
    second = await Conversation.objects.acreate(
        project=owned_project, number=2, owner=bk_user, tenant_id=owned_project.tenant_id
    )
    # 第一个会话的 v1、v2 仍在库中。把后登记的旧标签时间调到最早，验证按时间而非主键截取。
    old = await make_checkpoint(second, "app-spark/checkpoint/old")
    await ConversationCheckpoint.objects.filter(pk=old.pk).aupdate(created_at=datetime(2020, 1, 1, tzinfo=UTC))
    for i in range(3, 9):
        await make_checkpoint(first if i % 2 else second, f"v{i}")

    # 带路径的旧标签也必须能从列表原样传给发布接口。
    legacy = "app-spark/checkpoint/run-9"
    await make_checkpoint(first, legacy)
    latest = "v20261125-123456-007"
    await make_checkpoint(second, latest, summary_status="ready", summary="调整按钮")
    await make_checkpoint(first, "interrupted", completed=False)
    await BkPaaSAppBinding.objects.acreate(project=owned_project, app_code="sparkdemo-a1b2", module_name="default")
    await make_finished_task(owned_project, "successful", version_id=latest)

    versions = (await aapi_client.get(VERSIONS_URL)).json()
    assert [item["version_id"] for item in versions] == [latest, legacy, *(f"v{i}" for i in range(8, 1, -1))]
    assert [item["version_id"] for item in versions if item["is_latest"]] == [latest]
    assert [item["version_id"] for item in versions if item["is_online"]] == [latest]
    assert (versions[0]["conversation_number"], versions[0]["summary"], versions[0]["summary_status"]) == (
        2,
        "调整按钮",
        "ready",
    )
    assert versions[-1]["conversation_number"] == 1

    # 超出范围和中断的版本不能通过显式传参发布，默认和显式选到线上版本也不能建任务。
    for tag in ("v1", "interrupted"):
        response = await post_publish(aapi_client, tag)
        assert response.json()["code"] == "PUBLICATION_VERSION_NOT_FOUND"

    for payload in ({}, {"version_id": latest}):
        response = await aapi_client.post(f"{URL}publish/", data=payload, content_type="application/json")
        assert response.status_code == HTTPStatus.CONFLICT
        assert response.json() == {
            "code": "PUBLICATION_VERSION_ALREADY_ONLINE",
            "detail": "This version is already online.",
        }

    assert await PublicationTask.objects.acount() == 1
    state = (await post_publish(aapi_client, versions[1]["version_id"])).json()
    assert (state["task"]["version_id"], state["latest_version_id"]) == (legacy, latest)
    assert state["version_summaries"][legacy] == {"summary": "", "status": "unavailable"}


async def test_deploying_without_a_version_publishes_the_latest(aapi_client, owned_project):
    response = await aapi_client.post(f"{URL}publish/", data={}, content_type="application/json")

    assert response.status_code == HTTPStatus.ACCEPTED
    assert response.json()["task"]["version_id"] == "v2"


async def test_a_project_without_versions_cannot_be_published(aapi_client, owned_project):
    first = await Conversation.objects.aget(project=owned_project)

    # 最近十个都中断时，不能继续往前找 v2。
    for i in range(10):
        await make_checkpoint(first, f"interrupted-{i}", completed=False)

    assert (await aapi_client.get(VERSIONS_URL)).json() == []
    state = (await aapi_client.get(URL)).json()
    response = await aapi_client.post(f"{URL}publish/", data={}, content_type="application/json")

    # 状态里能看出没有版本，前端据此禁用发布按钮；硬发也会被拒。
    assert state["latest_version_id"] is None
    assert state["version_summaries"] == {}
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json() == {
        "code": "PUBLICATION_NO_VERSION",
        "detail": "This project has no version to publish yet.",
    }
    assert not await PublicationTask.objects.filter(project=owned_project).aexists()


async def test_deploying_creates_the_app_and_leaves_packing_to_celery(aapi_client, owned_project, bk_user, bkpaas):
    response = await post_publish(aapi_client)

    # 返回时只建好了应用，打包、部署交给 Celery。没指定时应用 ID、名称取项目的。
    assert response.status_code == HTTPStatus.ACCEPTED
    assert response.json()["task"]["stage"] == "packaging"
    (create,) = bkpaas.called("create_app")
    assert (create["code"], create["name"], create["operator"]) == ("spark-demo", "SparkDemo", bk_user.username)


async def test_a_bound_project_ignores_the_app_code_and_name(aapi_client, owned_project):
    await BkPaaSAppBinding.objects.acreate(project=owned_project, app_code="sparkdemo-a1b2", module_name="default")

    response = await post_publish(aapi_client, app_name="!!!")

    assert response.status_code == HTTPStatus.ACCEPTED
    assert (response.json()["app_code"], response.json()["default_app_name"]) == ("sparkdemo-a1b2", None)


@pytest.mark.parametrize(
    ("version_id", "status", "code"),
    [
        ("v9", HTTPStatus.BAD_REQUEST, "PUBLICATION_VERSION_NOT_FOUND"),
        ("v1", HTTPStatus.CONFLICT, "PUBLICATION_TASK_IN_PROGRESS"),
    ],
)
async def test_a_deployment_that_cannot_start_leaves_the_first_task_alone(
    aapi_client, owned_project, version_id, status, code
):
    assert (await post_publish(aapi_client, "v2")).status_code == HTTPStatus.ACCEPTED

    response = await post_publish(aapi_client, version_id)

    assert (response.status_code, response.json()["code"]) == (status, code)
    assert [t.version_id async for t in PublicationTask.objects.filter(project=owned_project)] == ["v2"]


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        # 开发者中心按业务规则拒绝：用户看了原因自己能处理。
        (
            BkPaaSApiError(400, "应用 ID 已存在", fields_detail={"code": ["已存在"]}),
            (HTTPStatus.BAD_REQUEST, {"code": "PUBLICATION_SUBMIT_FAILED", "detail": "应用 ID 已存在"}),
        ),
        # 开发者中心不可用：不是用户的错，稍后重试。
        (
            httpx2.ConnectError("refused"),
            (
                HTTPStatus.BAD_GATEWAY,
                {"code": "PUBLICATION_BKPAAS_UNAVAILABLE", "detail": steps.MSG_BKPAAS_UNAVAILABLE},
            ),
        ),
        # 没获得开发者中心授权：要管理员处理。
        (
            BkPaaSApiError(403, "x", code="SYSAPI_CLIENT_PERM_DENIED"),
            (
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"code": "PUBLICATION_BKPAAS_MISCONFIGURED", "detail": steps.MSG_NOT_AUTHORIZED},
            ),
        ),
    ],
)
async def test_a_failed_submission_answers_with_the_reason(aapi_client, owned_project, bkpaas, error, expected):
    """expected is the status code and body of the answer."""
    bkpaas.queue("create_app", error)

    response = await post_publish(aapi_client)

    assert (response.status_code, response.json()) == expected
    assert (await aapi_client.get(URL)).json()["task"] is None


async def test_a_taken_app_name_answers_409_without_a_task(aapi_client, owned_project, bkpaas):
    bkpaas.queue(
        "validate_app_basic_info",
        AppBasicInfoValidation(None, AppFieldError("unique", "名称已存在")),
    )

    response = await post_publish(aapi_client, app_name="Spark")

    assert (response.status_code, response.json()["code"]) == (HTTPStatus.CONFLICT, "PUBLICATION_APP_NAME_CONFLICT")
    assert (await aapi_client.get(URL)).json()["last_failure"] is None


@pytest.mark.parametrize(
    ("name", "answer", "expected"),
    [
        (
            "Spa rk",
            AppBasicInfoValidation(None, None),
            {"name": "Spark", "is_available": True, "problem": None, "message": None},
        ),
        (
            "Spark",
            AppBasicInfoValidation(None, AppFieldError("unique", "名称已存在")),
            {"name": "Spark", "is_available": False, "problem": "unique", "message": "名称已存在"},
        ),
    ],
)
@pytest.mark.usefixtures("owned_project")
async def test_validating_an_app_name(aapi_client, bkpaas, name, answer, expected):
    bkpaas.queue("validate_app_basic_info", answer)

    response = await aapi_client.get(f"{URL}app-name-validate/", {"name": name})

    assert (response.status_code, response.json()) == (HTTPStatus.OK, expected)


async def test_validating_a_name_with_nothing_usable_is_answered_without_asking(aapi_client, owned_project, bkpaas):
    response = await aapi_client.get(f"{URL}app-name-validate/", {"name": "!!!"})

    body = response.json()
    assert (response.status_code, body["name"], body["is_available"], body["problem"]) == (
        HTTPStatus.OK,
        "",
        False,
        "invalid",
    )
    assert bkpaas.calls == []


async def test_validating_a_name_of_someone_elses_project_is_not_found(aapi_client, bkpaas):
    stranger = create_user()
    await Project.objects.acreate(
        id=PROJECT_ID, name="Spark Demo", creator=stranger, owner=stranger, tenant_id=get_tenant(stranger).id
    )

    response = await aapi_client.get(f"{URL}app-name-validate/", {"name": "Spark"})

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert (await aapi_client.get(VERSIONS_URL)).status_code == HTTPStatus.NOT_FOUND
    assert bkpaas.calls == []


async def test_validating_a_name_while_the_developer_center_is_down_answers_502(aapi_client, owned_project, bkpaas):
    bkpaas.queue("validate_app_basic_info", httpx2.ConnectError("refused"))

    response = await aapi_client.get(f"{URL}app-name-validate/", {"name": "Spark"})

    assert (response.status_code, response.json()["code"]) == (
        HTTPStatus.BAD_GATEWAY,
        "PUBLICATION_BKPAAS_UNAVAILABLE",
    )


async def test_an_internal_failure_while_submitting_answers_500(aapi_client, owned_project, monkeypatch):
    def fail_to_record(project, app):
        raise IntegrityError("Duplicate entry for key project_id")

    monkeypatch.setattr("app_spark_api.publication.steps.binding._record_app", fail_to_record)

    response = await post_publish(aapi_client)

    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert response.json()["code"] == "PUBLICATION_INTERNAL_ERROR"


async def make_finished_task(project, status: str, **fields) -> PublicationTask:
    return await PublicationTask.objects.acreate(
        project=project,
        kind="publish",
        operator="alice",
        stage="deploying",
        status=status,
        finished_at=timezone.now(),
        **fields,
    )


async def test_deleting_the_unseen_result_clears_it(aapi_client, owned_project):
    await make_finished_task(owned_project, "failed", version_id="v2", error="Procfile error")

    response = await aapi_client.delete(f"{URL}unseen-result/")

    assert response.status_code == HTTPStatus.NO_CONTENT
    assert (await aapi_client.get(URL)).json()["unseen_result"] is None


async def test_a_published_project_shows_its_url_failure_and_bkpaas_links(aapi_client, owned_project):
    await BkPaaSAppBinding.objects.acreate(project=owned_project, app_code="sparkdemo-a1b2", module_name="default")
    await make_finished_task(
        owned_project, "successful", version_id="v2", access_url="https://apps.example.com/sparkdemo-a1b2/"
    )
    await make_finished_task(owned_project, "failed", version_id="v3", is_update=True, error="Procfile error")

    body = (await aapi_client.get(URL)).json()

    assert (body["online"]["version_id"], body["online"]["url"]) == ("v2", "https://apps.example.com/sparkdemo-a1b2/")
    assert body["last_failure"]["error"] == "Procfile error"
    assert body["bkpaas_links"]["deployments"] == (
        "https://bkpaas.example.com/developer-center/apps/sparkdemo-a1b2/deployments/prod"
    )


async def make_published(project) -> None:
    """Bind the Project to an application with v1 online."""
    await BkPaaSAppBinding.objects.acreate(project=project, app_code="sparkdemo-a1b2", module_name="default")
    await make_finished_task(project, "successful", version_id="v1", result_seen=True)


async def make_deploying_task(project) -> PublicationTask:
    """A publish of v2 whose deployment the developer center is running."""
    now = timezone.now()
    return await PublicationTask.objects.acreate(
        project=project,
        kind="publish",
        version_id="v2",
        is_update=True,
        operator="alice",
        stage="deploying",
        deploy_requested_at=now,
        deployment_id="d-1",
        deploy_submitted_at=now,
    )


async def test_interrupting_a_running_deployment_asks_the_developer_center_once(
    aapi_client, owned_project, bkpaas, bk_user
):
    await make_published(owned_project)
    await make_deploying_task(owned_project)

    first = await aapi_client.post(f"{URL}interrupt/")
    second = await aapi_client.post(f"{URL}interrupt/")

    # 中断只是受理，task 还在，等部署结果。
    assert first.status_code == HTTPStatus.ACCEPTED
    assert first.json()["task"]["stage"] == "deploying"
    assert (second.status_code, second.json()) == (
        HTTPStatus.CONFLICT,
        {"code": "PUBLICATION_INTERRUPT_CONFLICT", "detail": steps.MSG_INTERRUPT_REQUESTED},
    )
    (request,) = bkpaas.called("interrupt_deployment")
    assert (request["code"], request["deployment_id"], request["operator"]) == (
        "sparkdemo-a1b2",
        "d-1",
        bk_user.username,
    )


async def test_unpublishing_starts_an_unpublish_task(aapi_client, owned_project, bkpaas, bk_user):
    await make_published(owned_project)

    response = await aapi_client.post(f"{URL}unpublish/")

    assert response.status_code == HTTPStatus.ACCEPTED
    task = response.json()["task"]
    assert (task["kind"], task["stage"], task["version_id"]) == ("unpublish", "archiving", "v1")
    (archive,) = bkpaas.called("archive")
    assert (archive["code"], archive["module"], archive["operator"]) == ("sparkdemo-a1b2", "default", bk_user.username)


@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("get", ""),
        ("post", "publish/"),
        ("delete", "unseen-result/"),
        ("post", "interrupt/"),
        ("post", "unpublish/"),
    ],
)
async def test_someone_elses_project_is_not_found(aapi_client, method, suffix):
    stranger = create_user()
    await Project.objects.acreate(
        id=PROJECT_ID, name="Spark Demo", creator=stranger, owner=stranger, tenant_id=get_tenant(stranger).id
    )

    response = await getattr(aapi_client, method)(
        f"{URL}{suffix}", data={"version_id": "v2"}, content_type="application/json"
    )

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert not await PublicationTask.objects.aexists()
