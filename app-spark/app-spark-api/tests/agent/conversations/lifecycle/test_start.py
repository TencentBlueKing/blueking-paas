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

"""Starting a turn: what is recorded before the Runtime gets it, and what the Runtime is told.

The Runtime is a stand-in here; the end-to-end versions, with a real agent, are in
``tests/api/test_conversations.py``.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import httpx2
import pytest
from django.utils import timezone

from app_spark_api.agent.conversations import services
from app_spark_api.agent.conversations.exceptions import ModelImageInputUnsupportedError
from app_spark_api.agent.conversations.lifecycle import start
from app_spark_api.agent.conversations.models import Conversation, ConversationAttachment, ConversationUserMessage
from app_spark_api.agent.model_catalog import services as model_catalog_services
from app_spark_api.agent.runtime import AskUserResponseInput
from app_spark_api.agent.runtime.exceptions import (
    AgentBusyError,
    AgentRunStartTimeout,
    AgentRunSubmissionUncertainError,
    AgentUnavailableError,
)
from app_spark_api.core.projects.models import Project
from app_spark_api.infras.bkaidev import GatewayModel, GatewayModelProperty
from tests.agent.conversations.support import HANDLE, FakeClient, FakeProvider, FakeRun, install_fake_provider

if TYPE_CHECKING:
    from app_spark_api.agent.runtime import RuntimeHealth

# start_run writes the user message through the async ORM, on a connection of its own: rows left
# uncommitted in the test's transaction would be invisible to it, or lock it out.
pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def provider(monkeypatch) -> FakeProvider:
    return install_fake_provider(monkeypatch)


@pytest.fixture
def conversation(bk_user) -> Conversation:
    project = Project.objects.create(
        id="lifecycle-start",
        name="Lifecycle Start",
        creator=bk_user,
        owner=bk_user,
        tenant_id=bk_user.tenant_id,
    )
    return Conversation.objects.create_for_project(project, owner=bk_user.pk)


async def test_a_turn_can_be_stopped_as_soon_as_its_runtime_has_it(provider, conversation, monkeypatch):
    """/health 报出 run_id 的那一刻前端就可能拿它来停，所以 Runtime 收到这一轮之前，归属就得已经落库。"""
    owned_when_started: list[bool] = []

    class StartingClient(FakeClient):
        async def start_run(
            self,
            *,
            content: str,
            context_version: int,
            run_id: str,
            model_id: str | None = None,
            attachments: Any = (),
            image_input: bool = True,
        ) -> FakeRun:
            owned = ConversationUserMessage.objects.filter(conversation=conversation, run_id=run_id)
            owned_when_started.append(await owned.aexists())
            run = FakeRun([])
            run.run_id = run_id
            return run

    async def open_client(_conversation: Conversation, **_kwargs: Any) -> StartingClient:
        return StartingClient(HANDLE)

    async def already_warm(_conversation: Conversation, _client: Any, health: RuntimeHealth) -> RuntimeHealth:
        return health

    monkeypatch.setattr(start, "open_client", open_client)
    monkeypatch.setattr(start, "resume_if_cold", already_warm)

    run = await start.start_run(conversation, content="hi")

    assert owned_when_started == [True]
    await services.stop_run(conversation, run.run_id)
    assert FakeClient.stopped == [run.run_id]


async def test_a_turn_that_names_a_model_reaches_the_runtime(provider, conversation, settings, monkeypatch):
    """用户选的模型要原样交给 Runtime。"""
    settings.AGENT_MODEL_SOURCE = "bkaidev"
    settings.BKAIDEV_MODEL_CONFIG = {"default_model_id": "hy3", "available_models": ["hy3"]}
    seen: list[str | None] = []

    async def fetch_gateway_models(*_args: Any, **_kwargs: Any) -> list[GatewayModel]:
        return [GatewayModel(id="hy3")]

    monkeypatch.setattr(model_catalog_services, "_fetch_gateway_models", fetch_gateway_models)

    class StartingClient(FakeClient):
        async def start_run(
            self,
            *,
            content: str,
            context_version: int,
            run_id: str,
            model_id: str | None = None,
            attachments: Any = (),
            image_input: bool = True,
        ) -> FakeRun:
            seen.append(model_id)
            run = FakeRun([])
            run.run_id = run_id
            return run

    async def open_client(_conversation: Conversation, **_kwargs: Any) -> StartingClient:
        return StartingClient(HANDLE)

    async def already_warm(_conversation: Conversation, _client: Any, health: RuntimeHealth) -> RuntimeHealth:
        return health

    monkeypatch.setattr(start, "open_client", open_client)
    monkeypatch.setattr(start, "resume_if_cold", already_warm)

    await start.start_run(conversation, content="hi", model_id="hy3")

    assert seen == ["hy3"]


@pytest.fixture
def one_vision_model(settings, monkeypatch) -> None:
    """Offer hy3, which cannot read images and is the default, and kimi-vl, which can."""
    settings.AGENT_MODEL_SOURCE = "bkaidev"
    settings.BKAIDEV_MODEL_CONFIG = {"default_model_id": "hy3", "available_models": ["hy3", "kimi-vl"]}

    async def fetch_gateway_models(*_args: Any, **_kwargs: Any) -> list[GatewayModel]:
        return [
            GatewayModel(id="hy3"),
            GatewayModel(id="kimi-vl", properties=GatewayModelProperty(support_vision=True)),
        ]

    monkeypatch.setattr(model_catalog_services, "_fetch_gateway_models", fetch_gateway_models)


@pytest.fixture
def started(monkeypatch) -> list[dict[str, Any]]:
    """Stand in for the Runtime and collect what each turn was started with."""
    seen: list[dict[str, Any]] = []

    class StartingClient(FakeClient):
        async def start_run(
            self,
            *,
            content: str = "",
            context_version: int,
            run_id: str,
            model_id: str | None = None,
            attachments: Any = (),
            image_input: bool = True,
            ask_user_responses: Any = (),
        ) -> FakeRun:
            seen.append(
                {
                    "attachments": list(attachments),
                    "image_input": image_input,
                    "ask_user_responses": list(ask_user_responses),
                }
            )
            run = FakeRun([])
            run.run_id = run_id
            return run

    async def open_client(_conversation: Conversation, **_kwargs: Any) -> StartingClient:
        return StartingClient(HANDLE)

    async def already_warm(_conversation: Conversation, _client: Any, health: RuntimeHealth) -> RuntimeHealth:
        return health

    monkeypatch.setattr(start, "open_client", open_client)
    monkeypatch.setattr(start, "resume_if_cold", already_warm)
    return seen


async def create_attachment(
    conversation: Conversation, mime_type: str, *, sent: bool = False, filename: str = "file"
) -> ConversationAttachment:
    earlier = None
    if sent:
        earlier = await ConversationUserMessage.objects.acreate(
            conversation=conversation, content="", run_id=f"earlier-{filename}", owner=conversation.owner
        )

    return await ConversationAttachment.objects.acreate(
        conversation=conversation,
        user_message=earlier,
        filename=filename,
        mime_type=mime_type,
        size=8,
        sha256="0" * 64,
        backend="host_tmp_path",
        config={"path": "/nonexistent"},
        owner=conversation.owner,
    )


@pytest.mark.usefixtures("provider", "one_vision_model")
@pytest.mark.parametrize(
    ("earlier_mime_type", "model_id", "image_input"),
    [
        pytest.param("image/png", "hy3", False, id="switched-to-a-text-only-model-after-an-image"),
        pytest.param("image/png", "kimi-vl", True, id="still-on-a-vision-model"),
        pytest.param("text/csv", "hy3", True, id="only-a-document-was-sent"),
        pytest.param(None, "hy3", True, id="nothing-ever-sent"),
    ],
)
async def test_a_text_turn_tells_the_runtime_whether_its_model_reads_earlier_images(
    conversation, started, earlier_mime_type, model_id, image_input
):
    """本轮只有文字，但 Runtime 会把最近几轮的图也发给模型，换成纯文本模型时得让它别发。"""
    if earlier_mime_type is not None:
        await create_attachment(conversation, earlier_mime_type, sent=True)

    await start.start_run(conversation, content="hi", model_id=model_id)

    assert [turn["image_input"] for turn in started] == [image_input]


@pytest.mark.usefixtures("provider", "one_vision_model")
async def test_text_model_skips_images_from_queued_prompts(conversation, started):
    # 运行中追加的图片即使已经进入模型历史，也没有绑定到轮首消息。
    await create_attachment(conversation, "image/png", sent=False)
    await start.start_run(conversation, content="继续", model_id="hy3")

    [turn] = started
    assert turn["image_input"] is False
    assert turn["attachments"] == []


@pytest.mark.usefixtures("provider", "one_vision_model")
async def test_a_document_turn_runs_on_a_model_that_cannot_read_images(conversation, started):
    """模型总能收附件：只有附件里有图片时，才轮到看模型能不能读图。"""
    document = await create_attachment(conversation, "text/csv", filename="data.csv")

    await start.start_run(conversation, content="", model_id="hy3", attachment_ids=[document.id])

    [turn] = started
    assert [(a.mime_type, a.is_image) for a in turn["attachments"]] == [("text/csv", False)]
    assert turn["image_input"] is True


@pytest.mark.usefixtures("provider", "one_vision_model")
async def test_an_image_turn_is_refused_on_a_model_that_cannot_read_images(conversation, started):
    image = await create_attachment(conversation, "image/png", filename="shot.png")

    with pytest.raises(ModelImageInputUnsupportedError):
        await start.start_run(conversation, content="", model_id="hy3", attachment_ids=[image.id])

    assert started == []


@pytest.mark.usefixtures("provider", "one_vision_model")
async def test_answering_questions_skips_user_message_but_keeps_vision_guard(conversation, started):
    await create_attachment(conversation, "image/png", sent=True)
    answer = AskUserResponseInput(tool_call_id="call-ask-1", cancelled=True)

    await start.start_run(conversation, model_id="hy3", ask_user_responses=[answer])

    [turn] = started
    assert turn["ask_user_responses"] == [answer]
    assert turn["image_input"] is False
    # Only the earlier fixture message exists; answering questions does not append an empty user message.
    assert await ConversationUserMessage.objects.filter(conversation=conversation).acount() == 1


@pytest.mark.parametrize(
    ("exc", "expected_preserved"),
    [
        (AgentRunStartTimeout("headers timed out"), True),
        (AgentRunSubmissionUncertainError("pre-header drop"), True),
        (AgentBusyError("busy"), False),
        (AgentUnavailableError("connect refused"), False),
        (AgentUnavailableError("mid-refusal read drop"), False),
    ],
)
async def test_start_run_preserves_user_message_only_on_uncertain_submit_errors(
    provider, conversation, monkeypatch, exc, expected_preserved
):
    """Interactive turns share uncertain-error classification with background delivery."""
    if isinstance(exc, AgentUnavailableError) and not isinstance(exc, AgentRunSubmissionUncertainError):
        if str(exc) == "mid-refusal read drop":
            exc.__cause__ = httpx2.ReadError("reset mid refusal body")
        else:
            exc.__cause__ = httpx2.ConnectError("refused")

    class FailingClient(FakeClient):
        async def start_run(self, **_kwargs: Any) -> FakeRun:
            raise exc

    async def open_client(_conversation: Conversation, **_kwargs: Any) -> FailingClient:
        return FailingClient(HANDLE)

    async def already_warm(_conversation: Conversation, _client: Any, health: RuntimeHealth) -> RuntimeHealth:
        return health

    monkeypatch.setattr(start, "open_client", open_client)
    monkeypatch.setattr(start, "resume_if_cold", already_warm)

    with pytest.raises(type(exc)):
        await start.start_run(conversation, content="hello")

    assert await ConversationUserMessage.objects.filter(conversation=conversation).aexists() is expected_preserved


async def test_start_run_rejects_concurrent_turn_while_background_delivery_is_pending(
    provider, conversation, monkeypatch
):
    """The pending-delivery guard lives in lifecycle.start.start_run, not only the HTTP view."""
    await ConversationUserMessage.objects.acreate(
        conversation=conversation,
        content="first prompt",
        run_id="run-bg",
        after_seq=0,
        pending_delivery=True,
        owner=conversation.owner,
        tenant_id=conversation.tenant_id,
    )
    provider.handle = None

    async def unexpected_open(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("open_client must not be called while background delivery is pending")

    monkeypatch.setattr(start, "open_client", unexpected_open)

    with pytest.raises(AgentBusyError):
        await start.start_run(conversation, content="second message")


async def test_submitter_open_rejects_already_expired_deadline_without_opening_runtime(conversation, monkeypatch):
    async def unexpected_open(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("open_resumed_client must not be called when submit_deadline has passed")

    monkeypatch.setattr(start, "open_resumed_client", unexpected_open)

    with pytest.raises(TimeoutError):
        await start.RuntimeTurnSubmitter.open(
            conversation,
            submit_deadline=timezone.now() - timedelta(seconds=1),
        )


async def test_submitter_open_times_out_when_provision_exceeds_deadline(conversation, monkeypatch):
    async def slow_open(*_args: Any, **_kwargs: Any) -> Any:
        await asyncio.sleep(5)
        raise AssertionError("unreachable")

    monkeypatch.setattr(start, "open_resumed_client", slow_open)

    with pytest.raises(TimeoutError):
        await start.RuntimeTurnSubmitter.open(
            conversation,
            submit_deadline=timezone.now() + timedelta(seconds=0.05),
        )


async def test_submitter_rejects_submit_once_deadline_passes(conversation):
    class UnexpectedClient(FakeClient):
        async def start_run(self, **_kwargs: Any) -> FakeRun:
            raise AssertionError("start_run must not be called past submit_deadline")

    client = UnexpectedClient(HANDLE)
    submitter = start.RuntimeTurnSubmitter(
        conversation=conversation,
        client=client,  # type: ignore[arg-type]
        health=await client.health(),
        submit_deadline=timezone.now() - timedelta(seconds=1),
    )
    message = await ConversationUserMessage.objects.acreate(
        conversation=conversation,
        content="hi",
        run_id="run-expired",
        owner=conversation.owner,
        tenant_id=conversation.tenant_id,
    )

    with pytest.raises(TimeoutError):
        await submitter.submit_user_message(message)


async def test_submitter_does_not_cancel_in_flight_submit_after_deadline(conversation):
    class SlowClient(FakeClient):
        async def start_run(self, *, run_id: str, **_kwargs: Any) -> FakeRun:
            await asyncio.sleep(0.25)
            run = FakeRun([])
            run.run_id = run_id
            return run

    client = SlowClient(HANDLE)
    submitter = start.RuntimeTurnSubmitter(
        conversation=conversation,
        client=client,  # type: ignore[arg-type]
        health=await client.health(),
        submit_deadline=timezone.now() + timedelta(seconds=0.1),
    )
    message = await ConversationUserMessage.objects.acreate(
        conversation=conversation,
        content="hi",
        run_id="run-in-flight",
        owner=conversation.owner,
        tenant_id=conversation.tenant_id,
    )

    run = await submitter.submit_user_message(message)

    assert run.run_id == "run-in-flight"
