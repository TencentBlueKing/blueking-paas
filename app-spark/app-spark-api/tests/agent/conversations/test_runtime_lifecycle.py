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

"""What the conversation service tells the provider about a Runtime's use, and reads back.

Only turns count as activity, so the end of every turn renews the Runtime; looking at a
conversation must neither renew nor rebuild one, and has to say truthfully when there is none.
"""

from contextlib import aclosing

import attrs
import pytest
from django.utils import timezone

from app_spark_api.agent.conversations import services
from app_spark_api.agent.conversations.exceptions import RunNotFoundError, RunNotInProgressError
from app_spark_api.agent.conversations.models import Conversation, ConversationUiEvent, ConversationUserMessage
from app_spark_api.agent.runtime import AgentUnavailableError, AskUserOption, AskUserQuestion, PendingQuestion
from app_spark_api.core.projects.models import Project
from app_spark_api.utils.http import ClosingStreamingHttpResponse
from tests.agent.conversations.support import HEALTH, FakeClient, FakeProvider, FakeRun, install_fake_provider

pytestmark = pytest.mark.django_db


@pytest.fixture
def provider(monkeypatch) -> FakeProvider:
    return install_fake_provider(monkeypatch)


@pytest.fixture
def conversation(bk_user) -> Conversation:
    project = Project.objects.create(
        id="runtime-lifecycle",
        name="Runtime Lifecycle",
        creator=bk_user,
        owner=bk_user,
        tenant_id=bk_user.tenant_id,
    )
    return Conversation.objects.create_for_project(project, owner=bk_user.pk)


async def collect_stream(run: FakeRun, conversation: Conversation) -> list[bytes]:
    return [chunk async for chunk in services.stream_run(run, conversation.id)]  # type: ignore[arg-type]


# --- 状态查询 --------------------------------------------------------------------------------


async def test_a_healthy_runtime_is_ready_for_the_next_turn(provider, conversation):
    state = await services.get_state(conversation)

    assert (state.runtime_ready, state.running, state.dev_server_status) == (True, True, "ready")


async def test_no_runtime_means_the_next_turn_prepares_one(provider, conversation):
    provider.handle = None

    state = await services.get_state(conversation)

    assert (state.runtime_ready, state.running, state.model) == (False, False, None)


async def test_an_agent_that_does_not_answer_is_reported_as_no_runtime(provider, conversation):
    """Agent 已退出、沙箱还在：前端轮询时如实报「无可用运行环境」，不报错、不续期、不重建。"""
    FakeClient.health_error = AgentUnavailableError("connection refused")

    state = await services.get_state(conversation)

    assert (state.runtime_ready, state.running, state.dev_server_status) == (False, False, None)
    assert provider.extended == []


async def test_a_runtime_about_to_be_replaced_is_not_ready(provider, conversation):
    """到了最长存活期的沙箱下一轮会被重建，前端要照样提示「正在准备运行环境」。"""
    provider.replacing = True
    FakeClient.answer = attrs.evolve(HEALTH, running=False)

    state = await services.get_state(conversation)

    assert state.runtime_ready is False
    # Still the live Runtime's own facts: it serves previews until the next turn replaces it.
    assert state.dev_server_status == "ready"


async def test_a_runtime_past_its_lifetime_mid_turn_is_not_replaced_so_it_is_ready(provider, conversation):
    """有一轮在跑时 ensure 不会换掉它，不能让前端误报「正在准备运行环境」。"""
    provider.replacing = True

    state = await services.get_state(conversation)

    assert (state.running, state.runtime_ready) == (True, True)


async def test_the_state_names_the_turn_in_progress(provider, conversation):
    """刷新页面后的客户端手里没有 SSE 里的 runId，要停下这一轮，只能从会话状态里拿。"""
    FakeClient.answer = attrs.evolve(HEALTH, run_id="run-1")

    state = await services.get_state(conversation)

    assert state.run_id == "run-1"


async def test_the_state_exposes_pending_questions_from_runtime_health(provider, conversation):
    pending = PendingQuestion(
        tool_call_id="call-ask-1",
        questions=(
            AskUserQuestion(
                header="Style",
                question="Which style?",
                options=(AskUserOption(label="Clean", description="Minimal"),),
            ),
        ),
    )
    FakeClient.answer = attrs.evolve(HEALTH, running=False, pending_questions=(pending,))

    state = await services.get_state(conversation)

    assert state.pending_questions == (pending,)


# --- 停止一轮 ---------------------------------------------------------------------------------


# The service reads the run back through the async ORM, which runs on a connection of its own:
# rows left uncommitted in the test's transaction would be invisible to it, or lock it out.
STOP_TESTS = pytest.mark.django_db(transaction=True)


async def accepted_run(conversation: Conversation, run_id: str) -> None:
    """Record that the conversation accepted this run, the way start_run does."""
    message = await ConversationUserMessage.objects.acreate(conversation=conversation, content="hi", run_id=run_id)
    assert message.run_id == run_id


@STOP_TESTS
async def test_a_stop_is_handed_to_the_runtime_running_the_turn(provider, conversation):
    await accepted_run(conversation, "run-1")

    await services.stop_run(conversation, "run-1")

    assert FakeClient.stopped == ["run-1"]


@STOP_TESTS
async def test_a_run_of_another_conversation_is_never_asked_about(provider, conversation):
    with pytest.raises(RunNotFoundError):
        await services.stop_run(conversation, "run-of-someone-else")

    assert FakeClient.stopped == []


@STOP_TESTS
async def test_an_unknown_run_with_no_runtime_is_not_found(provider, conversation):
    provider.handle = None

    with pytest.raises(RunNotFoundError):
        await services.stop_run(conversation, "run-never-existed")


@STOP_TESTS
async def test_a_turn_with_no_runtime_left_is_not_in_progress(provider, conversation):
    """只看不拉：为了停一轮去拉起一个 Runtime，只会多出一个空转的沙箱。"""
    await accepted_run(conversation, "run-1")
    provider.handle = None

    with pytest.raises(RunNotInProgressError):
        await services.stop_run(conversation, "run-1")


@STOP_TESTS
async def test_a_turn_that_has_already_ended_is_not_in_progress(provider, conversation):
    await accepted_run(conversation, "run-1")
    FakeClient.stop_accepted = False

    with pytest.raises(RunNotInProgressError):
        await services.stop_run(conversation, "run-1")


@STOP_TESTS
async def test_a_resumed_ask_user_run_can_be_stopped_via_runtime_health_run_id(provider, conversation):
    """回答提问触发的恢复 run 不写 ConversationUserMessage，仍可通过会话专属 Runtime 的 health.run_id 确认归属并停止。"""
    FakeClient.answer = attrs.evolve(HEALTH, run_id="run-answer-1")

    await services.stop_run(conversation, "run-answer-1")

    assert FakeClient.stopped == ["run-answer-1"]


@STOP_TESTS
async def test_a_finished_resumed_ask_user_run_reports_not_in_progress(provider, conversation):
    """恢复 run 结束后事件已入库，再请求停止应返回 RunNotInProgressError 而非 RunNotFoundError。"""
    await ConversationUiEvent.objects.acreate(
        conversation=conversation,
        seq=1,
        run_id="run-answer-done",
        payload={"type": "RUN_FINISHED"},
        recorded_at=timezone.now(),
    )
    FakeClient.stop_accepted = False

    with pytest.raises(RunNotInProgressError):
        await services.stop_run(conversation, "run-answer-done")


# --- 附着到正在进行的 run 事件流 ---------------------------------------------------------------


@STOP_TESTS
async def test_attach_run_streams_from_the_runtime_running_the_turn(provider, conversation):
    await accepted_run(conversation, "run-1")

    run = await services.attach_run(conversation, "run-1")

    assert run is FakeClient.attached_run
    assert FakeClient.attached == ["run-1"]


@STOP_TESTS
async def test_attach_run_rejects_a_run_of_another_conversation(provider, conversation):
    with pytest.raises(RunNotFoundError):
        await services.attach_run(conversation, "run-of-someone-else")

    assert FakeClient.attached == []


@STOP_TESTS
async def test_attach_run_for_unknown_run_with_no_runtime_is_not_found(provider, conversation):
    provider.handle = None

    with pytest.raises(RunNotFoundError):
        await services.attach_run(conversation, "run-never-existed")


@STOP_TESTS
async def test_attach_run_with_no_runtime_left_is_not_in_progress(provider, conversation):
    await accepted_run(conversation, "run-1")
    provider.handle = None

    with pytest.raises(RunNotInProgressError):
        await services.attach_run(conversation, "run-1")


@STOP_TESTS
async def test_attach_run_when_runtime_already_finished_is_not_in_progress(provider, conversation):
    await accepted_run(conversation, "run-1")
    FakeClient.attached_run = None

    with pytest.raises(RunNotInProgressError):
        await services.attach_run(conversation, "run-1")


@STOP_TESTS
async def test_attach_run_supports_resumed_ask_user_run_via_runtime_health(provider, conversation):
    FakeClient.answer = attrs.evolve(HEALTH, run_id="run-answer-1")

    run = await services.attach_run(conversation, "run-answer-1")

    assert run is FakeClient.attached_run
    assert FakeClient.attached == ["run-answer-1"]


# --- 一轮结束时续期 ----------------------------------------------------------------------------


async def test_the_end_of_a_turn_renews_its_runtime(provider, conversation):
    chunks = await collect_stream(FakeRun([b"data: {}\n\n"]), conversation)

    assert chunks == [b"data: {}\n\n"]
    assert provider.extended == [str(conversation.id)]


async def test_a_turn_that_broke_mid_stream_still_renews_its_runtime(provider, conversation):
    chunks = await collect_stream(
        FakeRun([b"data: {}\n\n"], error=RuntimeError("internal-secret-reset")), conversation
    )

    assert b"RUN_ERROR" in chunks[-1]
    assert b"internal-secret-reset" not in chunks[-1]
    assert services.STREAM_BROKEN_MESSAGE.encode() in chunks[-1]
    assert provider.extended == [str(conversation.id)]


async def test_a_turn_that_broke_with_domain_error_emits_safe_error_message(provider, conversation):
    from app_spark_api.agent.runtime.exceptions import AgentUnavailableError
    from app_spark_api.utils.api_errors.error_codes import error_codes

    chunks = await collect_stream(
        FakeRun([b"data: {}\n\n"], error=AgentUnavailableError("http://secret.internal:9999 dropped")),
        conversation,
    )

    assert b"RUN_ERROR" in chunks[-1]
    assert b"secret.internal" not in chunks[-1]
    assert str(error_codes.AGENT_UNAVAILABLE.message).encode() in chunks[-1]


async def test_a_failed_renewal_does_not_break_the_finished_turn(provider, conversation, caplog):
    provider.extend_error = RuntimeError("database gone")

    chunks = await collect_stream(FakeRun([b"data: {}\n\n"]), conversation)

    assert chunks == [b"data: {}\n\n"]
    assert any("Could not extend" in r.message for r in caplog.records if r.levelname == "WARNING")


async def test_stream_run_closes_underlying_run_when_closed_mid_stream(provider, conversation):
    run = FakeRun([b"data: 1\n\n", b"data: 2\n\n"])
    stream = services.stream_run(run, conversation.id)  # type: ignore[arg-type]

    assert await anext(stream) == b"data: 1\n\n"
    await stream.aclose()

    assert run.closed is True
    assert run.close_count >= 1
    assert provider.extended == [str(conversation.id)]


async def test_closing_streaming_response_closes_inner_stream_on_mid_stream_disconnect(provider, conversation):
    """客户端在 chunk 之间断连时，ASGIHandler 经 aclosing(aiter(response)) 立即关闭内层 stream_run。"""
    run = FakeRun([b"data: 1\n\n", b"data: 2\n\n"])
    response = ClosingStreamingHttpResponse(
        services.stream_run(run, conversation.id),  # type: ignore[arg-type]
        content_type="text/event-stream",
    )

    async with aclosing(aiter(response)) as content:
        assert await anext(content) == b"data: 1\n\n"

    assert run.closed is True
    assert run.close_count >= 1
    assert provider.extended == [str(conversation.id)]


@pytest.mark.django_db(transaction=True)
async def test_terminate_runtime_still_stops_provider_when_conversation_row_was_deleted(provider, conversation):
    """并发删项目已经删除 Conversation 行时，revoke_state_access 不得抛 DoesNotExist 阻断回收 Runtime。"""
    conversation_id = str(conversation.id)
    await Conversation.objects.filter(pk=conversation.pk).adelete()

    await services.terminate_runtime(conversation)

    assert provider.terminated == [conversation_id]


@pytest.mark.django_db(transaction=True)
async def test_reject_if_closed_meanwhile_terminates_runtime_when_conversation_was_deleted(provider, conversation):
    """后台建沙箱期间项目被删除时，必须按 ConversationClosedError 退出并回收刚建好的 Runtime。"""
    from app_spark_api.agent.conversations.exceptions import ConversationClosedError
    from app_spark_api.agent.conversations.lifecycle.utils import reject_if_closed_meanwhile

    conversation_id = str(conversation.id)
    await Conversation.objects.filter(pk=conversation.pk).adelete()

    with pytest.raises(ConversationClosedError):
        await reject_if_closed_meanwhile(conversation)

    assert provider.terminated == [conversation_id]
