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

"""Creating, listing, renaming and deleting the Projects the caller owns."""

from __future__ import annotations

import asyncio
import re
from datetime import UTC, datetime, timedelta
from http import HTTPStatus

import httpx2
import pytest
from django.utils import timezone

from app_spark_api.addons.constants import AddonKind, PreviewStatus
from app_spark_api.addons.exceptions import AddonUnavailableError
from app_spark_api.addons.models import ProjectAddon
from app_spark_api.addons.services import aensure_addon
from app_spark_api.agent.conversations.delivery import deliverer as delivery
from app_spark_api.agent.conversations.entities import MAX_RUN_CONTENT_LENGTH
from app_spark_api.agent.conversations.models import (
    Conversation,
    ConversationNumber,
    ConversationUserMessage,
)
from app_spark_api.agent.runtime.exceptions import AgentResourceDeletionError
from app_spark_api.core.projects import constants, creation, services, tasks
from app_spark_api.core.projects.creation import creators as project_creators
from app_spark_api.core.projects.models import Project, ProjIntRenaming
from app_spark_api.core.tenant.user import get_tenant
from app_spark_api.publication.models import PublicationTask
from app_spark_api.publication.steps import MSG_PROJECT_DELETED
from app_spark_api.repository.git.models import ProjectSourcePackage
from tests.api.support import configure_local_provider
from tests.helpers import create_user
from tests.repository.storage.fake_bkrepo import SOURCE_PACKAGES_BUCKET

pytestmark = pytest.mark.django_db(transaction=True)

PROJECTS_URL = "/api/projects/"


async def make_project(*, project_id: str, name: str, owner, tenant_id: str, is_deleted: bool = False) -> Project:
    """Store a Project directly, bypassing the API under test.

    Async because these tests are: the sync ORM refuses to run inside a running event loop, and
    ``acreate`` hands the insert (signals included) to a worker thread where it is allowed.

    ``tenant_id`` is spelled out at every call site rather than defaulted: the API scopes by
    ``get_tenant()``, which is ``default`` while multi-tenant mode is off, whereas the shared
    ``bk_user`` fixture carries a random tenant of its own. Getting that wrong makes a Project
    the API simply cannot see, which reads as a bug in the API rather than in the fixture.
    """
    return await Project.objects.acreate(
        id=project_id,
        name=name,
        creator=owner,
        owner=owner,
        tenant_id=tenant_id,
        is_deleted=is_deleted,
    )


async def create_via_api(client, *, project_id: str, name: str):
    return await client.post(
        PROJECTS_URL,
        data={"id": project_id, "name": name},
        content_type="application/json",
    )


async def rename_via_api(client, project_id: str, *, name: str):
    return await client.post(
        f"{PROJECTS_URL}{project_id}/rename/",
        data={"name": name},
        content_type="application/json",
    )


async def delete_via_api(client, project_id: str):
    return await client.delete(f"{PROJECTS_URL}{project_id}/")


class RecordingDeletionProvider:
    """Record Project cleanup calls and optionally fail with a public deletion category."""

    def __init__(self):
        self.calls: list[tuple[str, list[str]]] = []
        self.live_counts: list[int] = []
        self.failure_category: str | None = None

    async def delete_project_resources(self, project_id: str, conversation_ids: list[str]) -> None:
        self.calls.append((project_id, conversation_ids))
        # Runtime 被停时会话必须已经结束，否则停完之后还能被新的一轮重新拉起来。
        self.live_counts.append(
            await Conversation.objects.get_queryset().filter(project_id=project_id).live().acount()
        )
        if self.failure_category is not None:
            raise AgentResourceDeletionError(self.failure_category)


@pytest.fixture()
def deletion_provider(monkeypatch):
    provider = RecordingDeletionProvider()

    def get_provider():
        return provider

    monkeypatch.setattr(services, "get_agent_runtime_provider", get_provider)
    return provider


# --- creating ---------------------------------------------------------------------------


async def test_creating_a_project_tries_to_register_the_user(aapi_client, monkeypatch):
    """注册失败也不能挡住建项目，所以这里只确认创建请求会去调一次。"""
    seen = []

    async def register(request):
        seen.append(request)

    monkeypatch.setattr("app_spark_api.core.projects.api.aregister_user_profile", register)

    response = await create_via_api(aapi_client, project_id="spark-reg", name="Spark")

    assert response.status_code == HTTPStatus.CREATED
    assert len(seen) == 1


async def test_creating_a_project_records_the_caller_as_its_owner(aapi_client, bk_user):
    response = await create_via_api(aapi_client, project_id="spark-demo", name="Spark Demo")

    assert response.status_code == HTTPStatus.CREATED
    body = response.json()
    assert body["id"] == "spark-demo"
    assert body["name"] == "Spark Demo"

    project = await Project.objects.aget(pk="spark-demo")
    assert project.owner == bk_user.pk
    assert project.creator == bk_user.pk
    assert project.tenant_id == get_tenant(bk_user).id


async def test_a_project_created_through_the_api_can_open_a_conversation_at_once(aapi_client):
    """The counter row is derived by a signal, so creating must not be able to skip it."""
    await create_via_api(aapi_client, project_id="spark-demo", name="Spark Demo")

    assert await ConversationNumber.objects.filter(project_id="spark-demo").aexists()


async def test_a_taken_project_id_is_refused_even_from_another_tenant(aapi_client, bk_user):
    """Project ids are global, unlike names: they are the primary key and a directory name."""
    await make_project(project_id="spark-demo", name="Elsewhere", owner=bk_user, tenant_id="some-other-tenant")

    response = await create_via_api(aapi_client, project_id="spark-demo", name="Spark Demo")

    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "PROJECT_ID_TAKEN"
    assert "spark-demo" in response.json()["detail"]


async def test_two_projects_may_share_a_name(aapi_client, bk_user):
    await make_project(
        project_id="taken-name",
        name="Spark Demo",
        owner=bk_user,
        tenant_id=get_tenant(bk_user).id,
    )

    response = await create_via_api(aapi_client, project_id="spark-demo", name="Spark Demo")

    assert response.status_code == HTTPStatus.CREATED
    assert (await Project.objects.aget(pk="spark-demo")).name == "Spark Demo"


async def test_a_soft_deleted_project_still_holds_on_to_its_id(aapi_client, bk_user):
    """Why the check runs through ``default_objects``.

    A soft-deleted row still occupies the primary key, so the database will refuse the insert.
    Checking through ``objects``, which hides it, would report no conflict at all and leave the
    raw IntegrityError as the only thing the caller ever sees.
    """
    await make_project(
        project_id="spark-demo",
        name="Deleted Demo",
        owner=bk_user,
        tenant_id=get_tenant(bk_user).id,
        is_deleted=True,
    )

    response = await create_via_api(aapi_client, project_id="spark-demo", name="Spark Demo")

    assert response.status_code == HTTPStatus.CONFLICT


async def test_soft_deleted_projects_keep_their_names(bk_user):
    tenant_id = get_tenant(bk_user).id

    await make_project(project_id="deleted-one", name="One", owner=bk_user, tenant_id=tenant_id, is_deleted=True)
    await make_project(project_id="deleted-two", name="Two", owner=bk_user, tenant_id=tenant_id, is_deleted=True)

    names = {
        project.id: project.name
        async for project in Project.default_objects.filter(tenant_id=tenant_id, is_deleted=True)
    }
    assert names == {"deleted-one": "One", "deleted-two": "Two"}


async def test_soft_delete_releases_nothing_and_reports_the_second_call(bk_user):
    tenant_id = get_tenant(bk_user).id
    await make_project(project_id="spark-demo", name="Spark Demo", owner=bk_user, tenant_id=tenant_id)

    assert await Project.objects.asoft_delete("spark-demo") is True
    assert await Project.objects.asoft_delete("spark-demo") is False

    deleted = await Project.default_objects.aget(pk="spark-demo")
    assert deleted.is_deleted is True
    assert deleted.name == "Spark Demo"


@pytest.mark.parametrize(
    "project_id",
    [
        # The reason the pattern is this strict: the id is used as a path component, so
        # anything that can name a parent directory has to be unrepresentable.
        "../etc",
        "a/b",
        "a.b",
        "Spark",  # uppercase
        "9lives",  # must not start with a digit
        "-spark",  # nor with a hyphen
        "a",  # too short
        "a" * 21,  # longer than Project.id can hold
        "spark demo",
        "spark_demo",
        "",
    ],
)
async def test_an_id_that_is_not_safe_as_a_path_component_is_refused(aapi_client, project_id):
    response = await create_via_api(aapi_client, project_id=project_id, name="Spark Demo")

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert not await Project.default_objects.aexists()


async def test_a_name_longer_than_the_column_is_refused_rather_than_truncated(aapi_client):
    response = await create_via_api(aapi_client, project_id="spark-demo", name="x" * 21)

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["code"] == "VALIDATION_ERROR"


# --- creating from a prompt -------------------------------------------------------------

FROM_PROMPT_URL = f"{PROJECTS_URL}-/create-from-prompt/"
SAMPLE_PROMPT = "做一个番茄钟小工具"


@pytest.fixture(autouse=True)
def stub_message_delivery(monkeypatch) -> list[int]:
    """Prevent prompt-creation CRUD tests from spawning real local uvicorn agent processes."""
    scheduled: list[int] = []
    monkeypatch.setattr(
        delivery.delivery_scheduler,
        "schedule",
        lambda message_id, **_kwargs: scheduled.append(message_id),
    )
    return scheduled


@pytest.fixture()
def local_direct_model(settings, tmp_path) -> None:
    """Configure a deterministic local direct fake model for prompt-creation tests."""
    configure_local_provider(settings, tmp_path)
    settings.AGENT_DIRECT_MODEL_CONFIG = {"model": "fake:write-file"}


async def create_from_prompt_via_api(client, content: str = SAMPLE_PROMPT, *, model_id: str | None = None):
    payload: dict[str, object] = {"content": content}
    if model_id is not None:
        payload["model_id"] = model_id
    return await client.post(FROM_PROMPT_URL, data=payload, content_type="application/json")


def conversation_url(project_id: str, number: int, suffix: str = "") -> str:
    return f"{PROJECTS_URL}{project_id}/conversations/{number}/{suffix}"


async def get_only_user_message(project_id: str | None = None) -> ConversationUserMessage:
    qs = Conversation.objects.filter(project_id=project_id) if project_id is not None else Conversation.objects.all()
    conversation = await qs.aget()
    return await ConversationUserMessage.objects.aget(conversation=conversation)


async def test_creating_from_a_prompt_tries_to_register_the_user(aapi_client, monkeypatch):
    """和手动建项目一样，创建前会去注册一次。"""
    seen = []

    async def register(request):
        seen.append(request)

    monkeypatch.setattr("app_spark_api.core.projects.api.aregister_user_profile", register)

    response = await create_from_prompt_via_api(aapi_client)

    assert response.status_code == HTTPStatus.CREATED
    assert len(seen) == 1


async def test_creating_from_a_prompt_names_the_project_after_its_generated_id(aapi_client, bk_user):
    response = await create_from_prompt_via_api(aapi_client)

    assert response.status_code == HTTPStatus.CREATED
    body = response.json()
    project_id = body["project"]["id"]
    assert re.fullmatch(constants.PROJECT_ID_PATTERN, project_id)
    assert project_id.startswith(constants.GENERATED_PROJECT_ID_PREFIX)
    assert body["project"]["name"] == project_id

    project = await Project.objects.aget(pk=project_id)
    assert project.initial_prompt == SAMPLE_PROMPT
    assert (project.owner, project.creator, project.tenant_id) == (bk_user.pk, bk_user.pk, get_tenant(bk_user).id)


async def test_creating_from_a_prompt_opens_the_first_conversation_and_schedules_delivery(
    aapi_client, local_direct_model, stub_message_delivery
):
    """Creating from a prompt persists the first user message as pending and schedules delivery."""
    body = (await create_from_prompt_via_api(aapi_client)).json()
    project_id = body["project"]["id"]
    number = body["conversation"]["number"]

    assert number == 1
    assert body["conversation"]["is_live"] is True
    conversation = await Conversation.objects.aget(project_id=project_id)
    assert str(conversation.id) == body["conversation"]["conversation_id"]

    message = await ConversationUserMessage.objects.aget(conversation=conversation)
    assert message.content == SAMPLE_PROMPT
    assert message.run_id is not None
    assert message.pending_delivery is True
    assert message.delivery_error == ""
    assert stub_message_delivery == [message.id]

    state_resp = await aapi_client.get(conversation_url(project_id, number))
    assert state_resp.status_code == HTTPStatus.OK
    assert state_resp.json()["delivery_hint"] == "sending"
    assert "runtime_unreachable" not in state_resp.json()

    history_resp = await aapi_client.get(conversation_url(project_id, number, "history/"))
    assert history_resp.status_code == HTTPStatus.OK
    records = history_resp.json()["records"]
    assert len(records) == 1
    assert records[0]["user_message"]["content"] == SAMPLE_PROMPT
    assert records[0]["user_message"]["delivery_error"] == ""


async def test_concurrent_turn_is_rejected_while_delivery_is_pending(aapi_client, local_direct_model):
    """External POST /runs/ must get 409 AGENT_BUSY while background delivery is within sending window."""
    body = (await create_from_prompt_via_api(aapi_client)).json()
    project_id = body["project"]["id"]
    number = body["conversation"]["number"]

    response = await aapi_client.post(
        conversation_url(project_id, number, "runs/"),
        data={"content": "second message"},
        content_type="application/json",
    )

    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "AGENT_BUSY"


async def test_creating_from_a_prompt_rejects_an_unavailable_model_before_creating_the_project(
    aapi_client, local_direct_model
):
    response = await create_from_prompt_via_api(aapi_client, model_id="non-existent-model")

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["code"] == "MODEL_NOT_AVAILABLE"
    assert not await Project.default_objects.aexists()


async def test_a_delivery_scheduling_failure_does_not_fail_creating_the_project(
    aapi_client, local_direct_model, monkeypatch
):
    """A scheduling outage must leave the project intact and record delivery_error on the user message."""

    def boom(*args, **kwargs):
        raise RuntimeError("scheduler down")

    monkeypatch.setattr(delivery.delivery_scheduler, "schedule", boom)

    response = await create_from_prompt_via_api(aapi_client)

    assert response.status_code == HTTPStatus.CREATED
    message = await get_only_user_message(response.json()["project"]["id"])
    assert message.pending_delivery is False
    assert message.delivery_error != ""


async def test_disconnect_during_model_validation_does_not_create_project(aapi_client, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def validate(model_id, credential):
        entered.set()
        await release.wait()
        return model_id

    monkeypatch.setattr("app_spark_api.core.projects.api.resolve_run_model_id", validate)
    request = asyncio.create_task(create_from_prompt_via_api(aapi_client))
    await entered.wait()
    request.cancel()
    await asyncio.sleep(0)
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await request
    assert not await Project.default_objects.aexists()


async def test_cancelling_create_from_prompt_still_finishes_provisioning_and_schedules_background_tasks(
    aapi_client, local_direct_model, monkeypatch, stub_message_delivery
):
    """Client disconnect mid-view must still finish repo provisioning and schedule both background tasks."""
    entered = asyncio.Event()
    release = asyncio.Event()
    renaming_started: list[str] = []
    original_provision = project_creators.aprovision_project_repository

    async def slow_provision(project):
        entered.set()
        await release.wait()
        return await original_provision(project)

    async def record_renaming(project, *, credential):
        renaming_started.append(project.pk)

    monkeypatch.setattr(project_creators, "aprovision_project_repository", slow_provision)
    monkeypatch.setattr(tasks, "start_int_renaming", record_renaming)

    request_task = asyncio.create_task(create_from_prompt_via_api(aapi_client))
    await entered.wait()
    request_task.cancel()
    # 让请求先收到取消，再放行建仓。
    await asyncio.sleep(0)
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await request_task

    project = await Project.objects.aget()
    message = await get_only_user_message(project.pk)
    assert message.pending_delivery is True
    assert message.content == SAMPLE_PROMPT
    assert stub_message_delivery == [message.id]
    assert renaming_started == [project.pk]


async def test_creating_from_a_prompt_retries_with_another_id_when_the_generated_one_is_taken(
    aapi_client, bk_user, monkeypatch
):
    await make_project(project_id="p-taken", name="Taken", owner=bk_user, tenant_id="some-other-tenant")
    generated = iter(["p-taken", "p-free"])
    monkeypatch.setattr(project_creators, "generate_project_id", lambda: next(generated))

    response = await create_from_prompt_via_api(aapi_client)

    assert response.status_code == HTTPStatus.CREATED
    assert response.json()["project"]["id"] == "p-free"


@pytest.mark.parametrize("content", ["", " \n\t ", "x" * (MAX_RUN_CONTENT_LENGTH + 1)])
async def test_an_unusable_prompt_creates_nothing(aapi_client, content):
    response = await create_from_prompt_via_api(aapi_client, content)

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert not await Project.default_objects.aexists()


async def test_a_refused_prompt_says_which_field_failed_and_why(aapi_client):
    response = await aapi_client.post(FROM_PROMPT_URL, data={}, content_type="application/json")

    body = response.json()
    assert body["detail"] == "Request validation failed: body.content: Field required"
    # `content` sits at the top of the body; the view's parameter name is not part of the location.
    assert body["data"] == [{"loc": ["body", "content"], "msg": "Field required", "type": "missing"}]


async def test_every_refused_field_is_reported(aapi_client):
    response = await aapi_client.post(PROJECTS_URL, data={"id": "Bad Id"}, content_type="application/json")

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert [error["loc"] for error in response.json()["data"]] == [["body", "id"], ["body", "name"]]
    assert "body.id: String should match pattern" in response.json()["detail"]
    assert response.json()["detail"].endswith("; body.name: Field required")


async def test_a_refused_pagination_parameter_is_located_in_the_query(aapi_client):
    """Pagination arrives as one flattened Schema; the location is the query key the caller sent."""
    response = await aapi_client.get(PROJECTS_URL, {"page": "first"})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert [error["loc"] for error in response.json()["data"]] == [["query", "page"]]
    assert response.json()["detail"].startswith("Request validation failed: query.page: ")


async def test_a_refused_path_parameter_is_located_in_the_path(aapi_client):
    response = await aapi_client.get(f"{PROJECTS_URL}Bad-Id/int-renaming/")

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert [error["loc"] for error in response.json()["data"]] == [["path", "project_id"]]


def test_generated_ids_and_the_collection_actions_segment_respect_the_id_pattern():
    """Generated ids must be valid ids; the actions segment must never be one, so it needs no reserving."""
    assert re.fullmatch(constants.PROJECT_ID_PATTERN, creation.generate_project_id())
    assert not re.fullmatch(constants.PROJECT_ID_PATTERN, constants.COLLECTION_ACTIONS_SEGMENT)


async def test_manual_project_creator_auto_generates_id_when_omitted(bk_user, monkeypatch):
    """Base ProjectCreator handles ID auto-generation and collision retry for any subclass."""
    await make_project(project_id="p-taken", name="Taken", owner=bk_user, tenant_id="some-other-tenant")
    generated = iter(["p-taken", "p-auto"])
    monkeypatch.setattr(project_creators, "generate_project_id", lambda: next(generated))

    project = await creation.ManualProjectCreator(
        name="Auto ID Project",
        owner=bk_user.pk,
        tenant_id=get_tenant(bk_user).id,
    ).create()

    assert project.id == "p-auto"
    assert project.name == "Auto ID Project"


async def test_prompt_creator_marks_delivery_failed_when_repo_provisioning_raises(bk_user, monkeypatch):
    """An unexpected exception during post-commit repo provisioning must not leave the message stuck pending."""

    async def fail_provision(project):
        raise RuntimeError("repo config broken")

    monkeypatch.setattr(project_creators, "aprovision_project_repository", fail_provision)

    with pytest.raises(RuntimeError, match="repo config broken"):
        await creation.PromptProjectCreator(
            content=SAMPLE_PROMPT,
            owner=bk_user.pk,
            tenant_id=get_tenant(bk_user).id,
        ).create()

    message = await get_only_user_message()
    assert message.pending_delivery is False
    assert message.delivery_error != ""


async def test_an_anonymous_caller_cannot_create_from_a_prompt(aanonymous_api_client):
    response = await create_from_prompt_via_api(aanonymous_api_client)

    assert response.status_code == HTTPStatus.UNAUTHORIZED
    assert not await Project.default_objects.aexists()


# --- automatic naming ------------------------------------------------------------------


def int_renaming_url(project_id: str) -> str:
    return f"{PROJECTS_URL}{project_id}/int-renaming/"


async def test_creating_from_a_prompt_enqueues_the_automatic_naming(aapi_client, settings, monkeypatch):
    settings.LLM_SOURCE = "fake"
    enqueued = []
    monkeypatch.setattr(
        tasks.rename_project_from_prompt,
        "apply_async",
        lambda *, args, kwargs: enqueued.append((args, kwargs)),
    )

    body = (await create_from_prompt_via_api(aapi_client, "做一个番茄钟小工具")).json()

    assert enqueued == [((body["project"]["id"], None), {"tenant_id": None})]
    record = await ProjIntRenaming.objects.aget(project_id=body["project"]["id"])
    assert record.status == constants.IntRenamingStatus.PENDING


async def test_a_naming_failure_does_not_fail_creating_the_project(aapi_client, settings):
    """Naming is a bonus; the project must survive a deployment that cannot reach a model."""
    settings.LLM_SOURCE = "bkaidev"

    response = await create_from_prompt_via_api(aapi_client, "做一个番茄钟小工具")

    assert response.status_code == HTTPStatus.CREATED
    record = await ProjIntRenaming.objects.aget(project_id=response.json()["project"]["id"])
    assert record.status == constants.IntRenamingStatus.FAILED


async def test_polling_reports_a_pending_renaming(aapi_client, bk_user):
    project = await make_project(
        project_id="spark-demo", name="Spark Demo", owner=bk_user, tenant_id=get_tenant(bk_user).id
    )
    await ProjIntRenaming.objects.acreate(project=project)

    response = await aapi_client.get(int_renaming_url("spark-demo"))

    assert response.status_code == HTTPStatus.OK
    assert response.json() == {
        "status": "pending",
        "name": None,
        "completed_at": None,
        "error_at": None,
        "error_msg": "",
    }


async def test_polling_fails_a_renaming_that_is_overdue(aapi_client, bk_user):
    """A task lost by its worker never finishes by itself; polling must still come to an end."""
    project = await make_project(
        project_id="spark-demo", name="Spark Demo", owner=bk_user, tenant_id=get_tenant(bk_user).id
    )
    await ProjIntRenaming.objects.acreate(project=project)
    overdue = timezone.now() - constants.INT_RENAMING_TIMEOUT - timedelta(seconds=1)
    await ProjIntRenaming.objects.filter(project=project).aupdate(created_at=overdue)

    body = (await aapi_client.get(int_renaming_url("spark-demo"))).json()

    assert (body["status"], body["error_msg"]) == ("failed", ProjIntRenaming.TIMED_OUT_MESSAGE)
    assert body["error_at"] is not None


async def test_polling_reports_the_generated_name(aapi_client, bk_user):
    project = await make_project(
        project_id="spark-demo", name="Spark Demo", owner=bk_user, tenant_id=get_tenant(bk_user).id
    )
    await ProjIntRenaming.objects.acreate(project=project, name="番茄专注钟", completed_at=timezone.now())

    body = (await aapi_client.get(int_renaming_url("spark-demo"))).json()

    assert (body["status"], body["name"], body["error_at"]) == ("completed", "番茄专注钟", None)
    assert body["completed_at"] is not None


async def test_polling_reports_a_failure(aapi_client, bk_user):
    project = await make_project(
        project_id="spark-demo", name="Spark Demo", owner=bk_user, tenant_id=get_tenant(bk_user).id
    )
    await ProjIntRenaming.objects.acreate(
        project=project, error_at=timezone.now(), error_msg="model refused the request"
    )

    body = (await aapi_client.get(int_renaming_url("spark-demo"))).json()

    assert (body["status"], body["name"], body["error_msg"]) == ("failed", None, "model refused the request")
    assert body["error_at"] is not None


async def test_polling_a_project_without_a_naming_task_is_not_found(aapi_client, bk_user):
    """Manually created projects never get a naming task."""
    await make_project(project_id="spark-demo", name="Spark Demo", owner=bk_user, tenant_id=get_tenant(bk_user).id)

    response = await aapi_client.get(int_renaming_url("spark-demo"))

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.json()["code"] == "PROJECT_INT_RENAMING_NOT_FOUND"


async def test_polling_an_invisible_project_is_not_found(aapi_client, bk_user):
    tenant_id = get_tenant(bk_user).id
    deleted = await make_project(
        project_id="deleted-demo", name="Deleted Demo", owner=bk_user, tenant_id=tenant_id, is_deleted=True
    )
    await ProjIntRenaming.objects.acreate(project=deleted)
    await make_project(project_id="other-owner", name="Other", owner=create_user(), tenant_id=tenant_id)

    responses = [
        await aapi_client.get(int_renaming_url(project_id))
        for project_id in ("missing-demo", "deleted-demo", "other-owner")
    ]

    assert {response.status_code for response in responses} == {HTTPStatus.NOT_FOUND}
    assert {response.json()["code"] for response in responses} == {"RESOURCE_NOT_FOUND"}


async def test_an_anonymous_caller_cannot_poll_a_renaming(aanonymous_api_client):
    response = await aanonymous_api_client.get(int_renaming_url("spark-demo"))

    assert response.status_code == HTTPStatus.UNAUTHORIZED


# --- listing ----------------------------------------------------------------------------


async def test_the_list_shows_only_the_projects_the_caller_owns(aapi_client, bk_user):
    """There is no permission model yet, so "available" can only mean "mine"."""
    tenant_id = get_tenant(bk_user).id
    await make_project(project_id="mine", name="Mine", owner=bk_user, tenant_id=tenant_id)
    await make_project(project_id="theirs", name="Theirs", owner=create_user(), tenant_id=tenant_id)

    body = (await aapi_client.get(PROJECTS_URL)).json()

    assert [item["id"] for item in body["items"]] == ["mine"]
    assert body["count"] == 1


async def test_the_list_hides_soft_deleted_projects(aapi_client, bk_user):
    tenant_id = get_tenant(bk_user).id
    await make_project(project_id="alive", name="Alive", owner=bk_user, tenant_id=tenant_id)
    await make_project(project_id="gone", name="Gone", owner=bk_user, tenant_id=tenant_id, is_deleted=True)

    body = (await aapi_client.get(PROJECTS_URL)).json()

    assert [item["id"] for item in body["items"]] == ["alive"]


async def test_the_list_hides_projects_of_another_tenant(aapi_client, bk_user):
    await make_project(project_id="here", name="Here", owner=bk_user, tenant_id=get_tenant(bk_user).id)
    await make_project(project_id="over-there", name="Over There", owner=bk_user, tenant_id="some-other-tenant")

    body = (await aapi_client.get(PROJECTS_URL)).json()

    assert [item["id"] for item in body["items"]] == ["here"]


async def test_the_list_is_newest_first(aapi_client, bk_user):
    tenant_id = get_tenant(bk_user).id
    for index, project_id in enumerate(["oldest", "middle", "newest"]):
        await make_project(project_id=project_id, name=project_id.title(), owner=bk_user, tenant_id=tenant_id)
        # `created_at` is auto_now_add, so three rows built back to back can share a timestamp.
        # Written explicitly here because this test is about the order, not about how fast the
        # loop ran.
        await Project.objects.filter(pk=project_id).aupdate(created_at=datetime(2026, 1, index + 1, tzinfo=UTC))

    body = (await aapi_client.get(PROJECTS_URL)).json()

    assert [item["id"] for item in body["items"]] == ["newest", "middle", "oldest"]


async def test_the_list_is_paginated_by_page_number(aapi_client, bk_user):
    tenant_id = get_tenant(bk_user).id
    for index in range(3):
        await make_project(project_id=f"project-{index}", name=f"Project {index}", owner=bk_user, tenant_id=tenant_id)

    body = (await aapi_client.get(f"{PROJECTS_URL}?page=2&page_size=2")).json()

    assert len(body["items"]) == 1
    # The total, not the size of this page -- that is what lets a client know there is a page 2.
    assert body["count"] == 3


@pytest.mark.parametrize("query", ["page=0", "page=-1", "page_size=0"])
async def test_nonsense_paging_parameters_are_refused(aapi_client, query):
    response = await aapi_client.get(f"{PROJECTS_URL}?{query}")

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["code"] == "VALIDATION_ERROR"


async def test_the_list_of_a_user_without_projects_is_empty_rather_than_missing(aapi_client):
    body = (await aapi_client.get(PROJECTS_URL)).json()

    assert body == {"items": [], "count": 0}


# --- renaming ---------------------------------------------------------------------------
# 规则本身（同名、并发删除）在 tests/core/projects/test_services.py 里测，这里只覆盖 HTTP 映射。


async def test_renaming_a_project_returns_it_with_the_new_name(aapi_client, bk_user):
    await make_project(project_id="spark-demo", name="Spark Demo", owner=bk_user, tenant_id=get_tenant(bk_user).id)

    response = await rename_via_api(aapi_client, "spark-demo", name="Spark Renamed")

    assert response.status_code == HTTPStatus.OK
    assert (response.json()["id"], response.json()["name"]) == ("spark-demo", "Spark Renamed")


async def test_renaming_to_a_name_another_project_uses_works(aapi_client, bk_user):
    tenant_id = get_tenant(bk_user).id
    await make_project(project_id="other-demo", name="Taken", owner=bk_user, tenant_id=tenant_id)
    await make_project(project_id="spark-demo", name="Spark Demo", owner=bk_user, tenant_id=tenant_id)

    response = await rename_via_api(aapi_client, "spark-demo", name="Taken")

    assert response.status_code == HTTPStatus.OK
    assert (await Project.objects.aget(pk="spark-demo")).name == "Taken"


async def test_invisible_projects_cannot_be_renamed(aapi_client, bk_user):
    tenant_id = get_tenant(bk_user).id
    await make_project(
        project_id="deleted-demo", name="Deleted Demo", owner=bk_user, tenant_id=tenant_id, is_deleted=True
    )
    await make_project(project_id="other-owner", name="Other Owner", owner=create_user(), tenant_id=tenant_id)
    await make_project(project_id="other-tenant", name="Other Tenant", owner=bk_user, tenant_id="some-other-tenant")

    responses = [
        await rename_via_api(aapi_client, project_id, name="Hijacked")
        for project_id in ("missing-demo", "deleted-demo", "other-owner", "other-tenant")
    ]

    assert {response.status_code for response in responses} == {HTTPStatus.NOT_FOUND}
    assert {response.json()["code"] for response in responses} == {"RESOURCE_NOT_FOUND"}
    assert not await Project.default_objects.filter(name="Hijacked").aexists()


async def test_a_project_deleted_during_the_rename_is_not_found(aapi_client, bk_user, monkeypatch):
    """A concurrent delete must look like any other invisible project, not a 500."""
    await make_project(project_id="spark-demo", name="Spark Demo", owner=bk_user, tenant_id=get_tenant(bk_user).id)
    real_arename = Project.objects.arename

    async def arename_then_lose_to_a_delete(project_id, name):
        changed = await real_arename(project_id, name)
        await Project.objects.asoft_delete(project_id)
        return changed

    monkeypatch.setattr(Project.objects, "arename", arename_then_lose_to_a_delete)

    response = await rename_via_api(aapi_client, "spark-demo", name="Spark Renamed")

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.json() == {"code": "RESOURCE_NOT_FOUND", "detail": "Resource not found."}


@pytest.mark.parametrize("name", ["", "x" * 21])
async def test_a_new_name_outside_the_column_limits_is_refused(aapi_client, bk_user, name):
    await make_project(project_id="spark-demo", name="Spark Demo", owner=bk_user, tenant_id=get_tenant(bk_user).id)

    response = await rename_via_api(aapi_client, "spark-demo", name=name)

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["code"] == "VALIDATION_ERROR"


async def test_an_anonymous_caller_cannot_rename_a_project(aanonymous_api_client):
    response = await rename_via_api(aanonymous_api_client, "spark-demo", name="Spark Renamed")

    assert response.status_code == HTTPStatus.UNAUTHORIZED
    assert response.json()["code"] == "AUTHENTICATION_REQUIRED"


# --- deleting ---------------------------------------------------------------------------


async def test_deleting_a_project_finishes_cleanup_before_hiding_it(aapi_client, bk_user, deletion_provider):
    tenant_id = get_tenant(bk_user).id
    await make_project(project_id="spark-demo", name="Spark Demo", owner=bk_user, tenant_id=tenant_id)
    counter = await ConversationNumber.objects.aget(project_id="spark-demo")
    original_number = counter.last_number

    response = await delete_via_api(aapi_client, "spark-demo")

    assert response.status_code == HTTPStatus.NO_CONTENT
    assert response.content == b""
    assert deletion_provider.calls == [("spark-demo", [])]
    deleted = await Project.default_objects.aget(pk="spark-demo")
    assert (deleted.is_deleted, deleted.name) == (True, "Spark Demo")
    counter = await ConversationNumber.objects.aget(project_id="spark-demo")
    assert counter.last_number == original_number

    reused = await create_via_api(aapi_client, project_id="new-demo", name="Spark Demo")
    blocked = await create_via_api(aapi_client, project_id="spark-demo", name="Another Demo")
    assert reused.status_code == HTTPStatus.CREATED
    assert (blocked.status_code, blocked.json()["code"]) == (HTTPStatus.CONFLICT, "PROJECT_ID_TAKEN")


async def test_deleting_a_project_ends_its_running_publication(aapi_client, bk_user, deletion_provider):
    project = await make_project(
        project_id="spark-demo", name="Spark Demo", owner=bk_user, tenant_id=get_tenant(bk_user).id
    )
    task = await PublicationTask.objects.acreate(
        project=project, kind="publish", version_id="v1", operator="alice", stage="packaging"
    )

    response = await delete_via_api(aapi_client, "spark-demo")

    # 任务结束后，准备任务不会再把已删除的项目部署上去。
    assert response.status_code == HTTPStatus.NO_CONTENT
    await task.arefresh_from_db()
    assert (task.status, task.error) == ("failed", MSG_PROJECT_DELETED)


async def test_deleting_a_project_deletes_its_source_packages(aapi_client, bk_user, deletion_provider, fake_bkrepo):
    """The Project row is only soft-deleted, so its packages would otherwise outlive it."""
    await make_project(project_id="spark-demo", name="Spark Demo", owner=bk_user, tenant_id=get_tenant(bk_user).id)
    key = "appspark-src-packages/spark-demo/abc/upload.tar.gz"
    fake_bkrepo.objects[(SOURCE_PACKAGES_BUCKET, key)] = b"package"
    await ProjectSourcePackage.objects.acreate(
        project_id="spark-demo",
        repo_full_name="app-spark/spark-demo",
        commit_sha="abc",
        bucket=SOURCE_PACKAGES_BUCKET,
        key=key,
        size=len(b"package"),
    )

    response = await delete_via_api(aapi_client, "spark-demo")

    assert response.status_code == HTTPStatus.NO_CONTENT
    assert not await ProjectSourcePackage.objects.filter(project_id="spark-demo").aexists()
    assert fake_bkrepo.objects == {}


async def test_deleting_a_project_releases_its_addons(
    aapi_client, bk_user, deletion_provider, fake_standalone_services
):
    project = await make_project(
        project_id="spark-demo", name="Spark Demo", owner=bk_user, tenant_id=get_tenant(bk_user).id
    )
    await aensure_addon(project, AddonKind.MYSQL)

    response = await delete_via_api(aapi_client, "spark-demo")

    assert response.status_code == HTTPStatus.NO_CONTENT
    assert fake_standalone_services.instances == {}
    record = await ProjectAddon.objects.aget(project_id="spark-demo")
    assert (record.preview_status, record.preview_instance_id) == (PreviewStatus.RELEASED, "")
    assert not await Project.objects.filter(pk="spark-demo").aexists()


async def test_deleting_a_project_releases_an_instance_whose_provisioning_answer_was_lost(
    aapi_client, bk_user, deletion_provider, fake_standalone_services
):
    project = await make_project(
        project_id="spark-demo", name="Spark Demo", owner=bk_user, tenant_id=get_tenant(bk_user).id
    )
    fake_standalone_services.failure_after_provision = httpx2.Response(
        400, json={"code": "CANNOT_READ_INSTANCE_INFO", "detail": "读取失败"}
    )
    with pytest.raises(AddonUnavailableError):
        await aensure_addon(project, AddonKind.MYSQL)
    fake_standalone_services.failure_after_provision = None

    response = await delete_via_api(aapi_client, "spark-demo")

    assert response.status_code == HTTPStatus.NO_CONTENT
    assert fake_standalone_services.instances == {}
    assert not await Project.objects.filter(pk="spark-demo").aexists()


async def test_a_failed_addon_release_keeps_the_project_and_can_be_retried(
    aapi_client, bk_user, deletion_provider, fake_standalone_services
):
    project = await make_project(
        project_id="spark-demo", name="Spark Demo", owner=bk_user, tenant_id=get_tenant(bk_user).id
    )
    await aensure_addon(project, AddonKind.MYSQL)
    fake_standalone_services.failure = httpx2.Response(
        400, json={"code": "CANNOT_DESTROY_SERVICE", "detail": "mysql-01 is down"}
    )

    failed = await delete_via_api(aapi_client, "spark-demo")

    assert failed.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert "add-on service" in failed.json()["detail"]
    assert "mysql-01" not in failed.json()["detail"]
    assert await Project.objects.filter(pk="spark-demo").aexists()
    assert (await ProjectAddon.objects.aget(project_id="spark-demo")).preview_status == PreviewStatus.ACTIVE

    fake_standalone_services.failure = None
    succeeded = await delete_via_api(aapi_client, "spark-demo")

    assert succeeded.status_code == HTTPStatus.NO_CONTENT
    assert fake_standalone_services.instances == {}
    assert not await Project.objects.filter(pk="spark-demo").aexists()


async def test_deleting_a_project_closes_live_conversations_before_stopping_runtimes(
    aapi_client, bk_user, deletion_provider
):
    tenant_id = get_tenant(bk_user).id
    project = await make_project(
        project_id="spark-demo",
        name="Spark Demo",
        owner=bk_user,
        tenant_id=tenant_id,
    )
    conversation_ids = set()
    for number, closed_at in ((2, None), (3, timezone.now()), (5, None)):
        conversation = await Conversation.objects.acreate(
            project=project,
            number=number,
            owner=bk_user,
            tenant_id=tenant_id,
            closed_at=closed_at,
        )
        conversation_ids.add(str(conversation.id))

    response = await delete_via_api(aapi_client, "spark-demo")

    assert response.status_code == HTTPStatus.NO_CONTENT
    [(project_id, cleaned_ids)] = deletion_provider.calls
    assert (project_id, set(cleaned_ids)) == ("spark-demo", conversation_ids)
    assert deletion_provider.live_counts == [0]
    assert not await Conversation.objects.filter(project=project).aexists()
    assert not await Project.objects.filter(pk="spark-demo").aexists()


async def test_invisible_projects_have_identical_delete_responses(aapi_client, bk_user, deletion_provider):
    tenant_id = get_tenant(bk_user).id
    await make_project(
        project_id="deleted-demo",
        name="Deleted Demo",
        owner=bk_user,
        tenant_id=tenant_id,
        is_deleted=True,
    )
    await make_project(
        project_id="other-owner",
        name="Other Owner Secret",
        owner=create_user(),
        tenant_id=tenant_id,
    )
    await make_project(
        project_id="other-tenant",
        name="Other Tenant Secret",
        owner=bk_user,
        tenant_id="some-other-tenant",
    )

    responses = [
        await delete_via_api(aapi_client, project_id)
        for project_id in ("missing-demo", "deleted-demo", "other-owner", "other-tenant")
    ]

    bodies = [response.json() for response in responses]
    assert {response.status_code for response in responses} == {HTTPStatus.NOT_FOUND}
    assert bodies == [bodies[0]] * 4
    assert bodies[0] == {"code": "RESOURCE_NOT_FOUND", "detail": "Resource not found."}
    assert deletion_provider.calls == []


async def test_an_invalid_project_id_is_rejected_before_deletion(aapi_client, deletion_provider):
    response = await delete_via_api(aapi_client, "Spark")

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert deletion_provider.calls == []


@pytest.mark.parametrize(
    "failure",
    [
        ("close", "conversation"),
        ("runtime", "sandbox"),
        ("runtime", "local process"),
        ("runtime", "local directory"),
        ("conversation", "context file"),
        ("repository", "repository"),
        ("package", "source package"),
        ("addon", "add-on service"),
        ("project", "project record"),
    ],
)
async def test_a_deletion_failure_keeps_the_project_visible(
    aapi_client, bk_user, deletion_provider, monkeypatch, failure
):
    stage, category = failure
    await make_project(
        project_id="spark-demo",
        name="Spark Demo",
        owner=bk_user,
        tenant_id=get_tenant(bk_user).id,
    )

    async def fail_cleanup(*_args, **_kwargs):
        raise OSError("sensitive infrastructure detail")

    if stage == "close":
        monkeypatch.setattr(services, "aclose_project_conversations", fail_cleanup)
    elif stage == "runtime":
        deletion_provider.failure_category = category
    elif stage == "conversation":
        monkeypatch.setattr(services, "adelete_project_conversations", fail_cleanup)
    elif stage == "repository":
        monkeypatch.setattr(services, "adelete_project_repository", fail_cleanup)
    elif stage == "package":
        monkeypatch.setattr(services, "adelete_project_source_packages", fail_cleanup)
    elif stage == "addon":
        monkeypatch.setattr(services, "arelease_project_addons", fail_cleanup)
    else:
        monkeypatch.setattr(Project.objects, "asoft_delete", fail_cleanup)

    response = await delete_via_api(aapi_client, "spark-demo")

    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert response.json()["code"] == "PROJECT_DELETE_FAILED"
    assert category in response.json()["detail"]
    assert "retry" in response.json()["detail"]
    assert "sensitive infrastructure detail" not in response.json()["detail"]
    project = await Project.objects.aget(pk="spark-demo")
    assert (project.is_deleted, project.name) == (False, "Spark Demo")


async def test_a_timed_out_repository_cleanup_is_retryable(aapi_client, bk_user, deletion_provider, monkeypatch):
    await make_project(
        project_id="spark-demo",
        name="Spark Demo",
        owner=bk_user,
        tenant_id=get_tenant(bk_user).id,
    )

    async def wait_for_repository(_project):
        await asyncio.sleep(60)

    monkeypatch.setattr(services, "adelete_project_repository", wait_for_repository)
    # 超时罩住整个删除流程。仓库之前还有通知后台任务、关会话、清会话数据这几步，要给它们留够时间，
    # 否则超时落在前面那几步上，测的就不是仓库了。
    monkeypatch.setattr(constants, "DELETE_PROJECT_TIMEOUT_SECONDS", 1)
    started_at = asyncio.get_running_loop().time()

    response = await delete_via_api(aapi_client, "spark-demo")

    assert asyncio.get_running_loop().time() - started_at < 5
    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert "repository" in response.json()["detail"]
    project = await Project.objects.aget(pk="spark-demo")
    assert (project.is_deleted, project.name) == (False, "Spark Demo")


async def test_a_failed_deletion_can_be_retried(aapi_client, bk_user, deletion_provider):
    await make_project(
        project_id="spark-demo",
        name="Spark Demo",
        owner=bk_user,
        tenant_id=get_tenant(bk_user).id,
    )
    deletion_provider.failure_category = "sandbox"

    failed = await delete_via_api(aapi_client, "spark-demo")
    deletion_provider.failure_category = None
    succeeded = await delete_via_api(aapi_client, "spark-demo")

    assert failed.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert succeeded.status_code == HTTPStatus.NO_CONTENT
    assert not await Project.objects.filter(pk="spark-demo").aexists()


async def test_concurrent_deletes_do_not_report_a_busy_conflict(aapi_client, bk_user, deletion_provider, monkeypatch):
    await make_project(
        project_id="spark-demo",
        name="Spark Demo",
        owner=bk_user,
        tenant_id=get_tenant(bk_user).id,
    )

    async def complete_cleanup(*_args, **_kwargs):
        await asyncio.sleep(0)

    monkeypatch.setattr(services, "adelete_project_conversations", complete_cleanup)
    monkeypatch.setattr(services, "adelete_project_repository", complete_cleanup)

    responses = await asyncio.gather(
        delete_via_api(aapi_client, "spark-demo"),
        delete_via_api(aapi_client, "spark-demo"),
    )

    assert HTTPStatus.CONFLICT not in {response.status_code for response in responses}
    assert {response.status_code for response in responses}.issubset({HTTPStatus.NO_CONTENT, HTTPStatus.NOT_FOUND})
    assert not await Project.objects.filter(pk="spark-demo").aexists()


async def test_nested_resources_are_hidden_after_project_deletion(aapi_client, bk_user, deletion_provider):
    await make_project(
        project_id="spark-demo",
        name="Spark Demo",
        owner=bk_user,
        tenant_id=get_tenant(bk_user).id,
    )
    assert (await delete_via_api(aapi_client, "spark-demo")).status_code == HTTPStatus.NO_CONTENT

    conversations = await aapi_client.get("/api/projects/spark-demo/conversations/")
    repository = await aapi_client.get("/api/projects/spark-demo/git-repository/")

    assert conversations.status_code == HTTPStatus.NOT_FOUND
    assert repository.status_code == HTTPStatus.NOT_FOUND


# --- authentication ---------------------------------------------------------------------


@pytest.mark.parametrize("method", ["get", "post"])
async def test_an_anonymous_caller_reaches_no_project_endpoint(aanonymous_api_client, method):
    response = await getattr(aanonymous_api_client, method)(PROJECTS_URL)

    assert response.status_code == HTTPStatus.UNAUTHORIZED
    assert response.json()["code"] == "AUTHENTICATION_REQUIRED"


async def test_an_anonymous_caller_cannot_delete_a_project(aanonymous_api_client):
    response = await delete_via_api(aanonymous_api_client, "spark-demo")

    assert response.status_code == HTTPStatus.UNAUTHORIZED
    assert response.json()["code"] == "AUTHENTICATION_REQUIRED"
