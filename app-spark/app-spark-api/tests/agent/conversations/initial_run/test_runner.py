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

"""Unit tests for ``execute_initial_run`` worker execution invariants."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import attrs
import pytest
from django.utils import timezone

from app_spark_api.agent.conversations import services
from app_spark_api.agent.conversations.initial_run import runner
from app_spark_api.agent.conversations.initial_run.constants import (
    INITIAL_RUN_START_FAILED_MESSAGE,
    INITIAL_RUN_TIMED_OUT_MESSAGE,
    INITIAL_RUN_TIMEOUT,
    InitialRunStatus,
)
from app_spark_api.agent.conversations.initial_run.state import InitialRunStateController
from app_spark_api.agent.conversations.models import (
    Conversation,
    ConversationInitialRun,
    ConversationUiEvent,
    ConversationUserMessage,
)
from app_spark_api.agent.runtime.entities import RuntimeHealth
from app_spark_api.agent.runtime.exceptions import AgentProvisionError, AgentRunStartTimeout, AgentUnavailableError
from app_spark_api.utils.api_errors.error_codes import error_codes
from tests.agent.conversations.initial_run.helpers import OWNER, PROMPT, TENANT, make_conversation
from tests.agent.conversations.support import HEALTH

pytestmark = pytest.mark.django_db(transaction=True)


class _DummyRun:
    def __init__(self, run_id: str = "run-bg-1") -> None:
        self.run_id = run_id
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class TestExecuteInitialRun:
    async def test_detaches_stream_immediately_and_records_completion(self, monkeypatch):
        conversation = await make_conversation()
        record = await ConversationInitialRun.objects.acreate(
            conversation=conversation, prompt=PROMPT, tenant_id=TENANT
        )
        dummy_run = _DummyRun(run_id="run-bg-42")
        dummy_health = RuntimeHealth(
            model="fake:write-file",
            conversation_id=str(conversation.id),
            context_version=0,
            log_seq=0,
            ui_event_seq=0,
            running=False,
        )

        async def fake_open_resumed_client(*args, **kwargs):
            return object(), dummy_health

        async def fake_submit_user_turn(*args, **kwargs):
            return dummy_run

        monkeypatch.setattr(runner, "open_resumed_client", fake_open_resumed_client)
        monkeypatch.setattr(runner, "submit_user_turn", fake_submit_user_turn)

        await runner.execute_initial_run(conversation.id)

        await record.arefresh_from_db()
        assert dummy_run.closed is True
        assert record.status == InitialRunStatus.STARTED
        assert record.run_id == "run-bg-42"
        assert record.started_at is not None
        assert record.completed_at is not None
        assert record.started_at <= record.completed_at

    async def test_skips_closed_conversation_and_marks_failed(self, monkeypatch):
        conversation = await make_conversation()
        await Conversation.objects.filter(pk=conversation.pk).aupdate(closed_at=timezone.now())
        record = await ConversationInitialRun.objects.acreate(
            conversation=conversation, prompt=PROMPT, tenant_id=TENANT
        )

        async def unexpected(*args, **kwargs):
            raise AssertionError("closed conversation must not open a runtime")

        monkeypatch.setattr(runner, "open_resumed_client", unexpected)

        await runner.execute_initial_run(conversation.id)

        await record.arefresh_from_db()
        assert record.status == InitialRunStatus.FAILED
        assert record.error_msg == str(error_codes.CONVERSATION_CLOSED.message)

    @pytest.mark.parametrize(
        ("exc", "expected_msg"),
        [
            (
                AgentProvisionError("secret-token-xyz failed at https://internal.e2b.local"),
                str(error_codes.AGENT_UNAVAILABLE.message),
            ),
            (
                RuntimeError("db password leaked"),
                INITIAL_RUN_START_FAILED_MESSAGE,
            ),
        ],
    )
    async def test_records_safe_error_message_without_leaking_internal_details(self, monkeypatch, exc, expected_msg):
        conversation = await make_conversation()
        record = await ConversationInitialRun.objects.acreate(
            conversation=conversation, prompt=PROMPT, tenant_id=TENANT
        )

        async def fail_open(*args, **kwargs):
            raise exc

        monkeypatch.setattr(runner, "open_resumed_client", fail_open)

        await runner.execute_initial_run(conversation.id)

        await record.arefresh_from_db()
        assert record.status == InitialRunStatus.FAILED
        assert record.error_msg == expected_msg

    async def test_aborts_submit_if_record_timed_out_and_user_retried_during_provision(self, monkeypatch, caplog):
        """A claimed worker waking up after timeout/retry must not submit the stale initial prompt."""
        conversation = await make_conversation()
        record = await ConversationInitialRun.objects.acreate(
            conversation=conversation, prompt=PROMPT, tenant_id=TENANT
        )
        start_run_called = False

        class _RejectingClient:
            async def start_run(self, *args, **kwargs):
                nonlocal start_run_called
                start_run_called = True
                raise AssertionError("stale worker must not submit a run after record timed out")

        async def slow_open_resumed_client(*args, **kwargs):
            # Simulate polling marking the record overdue while Runtime provisioning is in flight,
            # followed by the user retrying with their own message.
            await ConversationInitialRun.objects.filter(pk=record.pk).aupdate(
                created_at=timezone.now() - INITIAL_RUN_TIMEOUT - timedelta(seconds=5)
            )
            assert await services.is_initial_run_pending(conversation) is False
            await ConversationUserMessage.objects.acreate(
                conversation=conversation,
                content="用户重试的新消息",
                run_id="run-user-retry",
                after_seq=0,
                tenant_id=TENANT,
                owner=OWNER,
            )
            return (
                _RejectingClient(),
                RuntimeHealth(
                    model="fake:write-file",
                    conversation_id=str(conversation.id),
                    context_version=0,
                    log_seq=0,
                    ui_event_seq=0,
                    running=False,
                ),
            )

        monkeypatch.setattr(runner, "open_resumed_client", slow_open_resumed_client)

        with caplog.at_level("INFO", logger=runner.__name__):
            await runner.execute_initial_run(conversation.id)

        await record.arefresh_from_db()
        assert start_run_called is False
        assert record.status == InitialRunStatus.FAILED
        assert record.error_msg == INITIAL_RUN_TIMED_OUT_MESSAGE
        assert any("already reached a terminal state before submit" in rec.message for rec in caplog.records)
        assert not any(rec.levelname == "ERROR" for rec in caplog.records)
        messages = [
            msg.content
            async for msg in ConversationUserMessage.objects.filter(conversation=conversation).order_by("id")
        ]
        assert messages == ["用户重试的新消息"]

    async def test_times_out_when_runtime_provisioning_exceeds_remaining_deadline(self, monkeypatch):
        """Provisioning that outlives INITIAL_RUN_TIMEOUT is cancelled and recorded as timed out."""
        conversation = await make_conversation()
        record = await ConversationInitialRun.objects.acreate(
            conversation=conversation, prompt=PROMPT, tenant_id=TENANT
        )
        await ConversationInitialRun.objects.filter(pk=record.pk).aupdate(
            created_at=timezone.now() - INITIAL_RUN_TIMEOUT + timedelta(milliseconds=50)
        )

        async def hang(*args, **kwargs):
            await asyncio.sleep(5)

        monkeypatch.setattr(runner, "open_resumed_client", hang)

        await runner.execute_initial_run(conversation.id)

        await record.arefresh_from_db()
        assert record.status == InitialRunStatus.FAILED
        assert record.error_msg == INITIAL_RUN_TIMED_OUT_MESSAGE

    async def test_records_completion_even_if_closing_detached_stream_fails(self, monkeypatch, caplog):
        """A transient error while closing the detached SSE stream must not mark an accepted run as failed."""
        conversation = await make_conversation()
        record = await ConversationInitialRun.objects.acreate(
            conversation=conversation, prompt=PROMPT, tenant_id=TENANT
        )

        class _FailingCloseRun:
            run_id = "run-bg-close-err"

            async def aclose(self) -> None:
                raise RuntimeError("close failed after accept")

        dummy_health = RuntimeHealth(
            model="fake:write-file",
            conversation_id=str(conversation.id),
            context_version=0,
            log_seq=0,
            ui_event_seq=0,
            running=False,
        )

        async def fake_open_resumed_client(*args, **kwargs):
            return object(), dummy_health

        async def fake_submit_user_turn(*args, **kwargs):
            return _FailingCloseRun()

        monkeypatch.setattr(runner, "open_resumed_client", fake_open_resumed_client)
        monkeypatch.setattr(runner, "submit_user_turn", fake_submit_user_turn)

        with caplog.at_level("WARNING", logger=runner.__name__):
            await runner.execute_initial_run(conversation.id)

        await record.arefresh_from_db()
        assert record.status == InitialRunStatus.STARTED
        assert record.run_id == "run-bg-close-err"
        assert record.error_at is None
        assert any("Closing detached stream" in rec.message for rec in caplog.records)

    async def test_aborts_submit_if_conversation_closed_during_provision(self, monkeypatch):
        """Closing a conversation while provisioning finishes must stop submit_user_turn and mark failed."""
        conversation = await make_conversation()
        record = await ConversationInitialRun.objects.acreate(
            conversation=conversation, prompt=PROMPT, tenant_id=TENANT
        )
        submit_called = False
        dummy_health = RuntimeHealth(
            model="fake:write-file",
            conversation_id=str(conversation.id),
            context_version=0,
            log_seq=0,
            ui_event_seq=0,
            running=False,
        )

        async def close_mid_provision(*args, **kwargs):
            # Simulate direct DB closure after open_resumed_client's own reject_if_closed_meanwhile passed.
            await Conversation.objects.filter(pk=conversation.pk).aupdate(closed_at=timezone.now())
            return object(), dummy_health

        async def unexpected_submit(*args, **kwargs):
            nonlocal submit_called
            submit_called = True
            return _DummyRun()

        monkeypatch.setattr(runner, "open_resumed_client", close_mid_provision)
        monkeypatch.setattr(runner, "submit_user_turn", unexpected_submit)

        await runner.execute_initial_run(conversation.id)

        await record.arefresh_from_db()
        assert submit_called is False
        assert record.status == InitialRunStatus.FAILED
        assert record.error_msg == str(error_codes.CONVERSATION_CLOSED.message)

    async def test_submit_user_turn_is_not_cancelled_by_remaining_provision_deadline(self, monkeypatch):
        """Once provisioning finishes before the deadline, submit_user_turn uses its own HTTP timeout."""
        conversation = await make_conversation()
        record = await ConversationInitialRun.objects.acreate(
            conversation=conversation, prompt=PROMPT, tenant_id=TENANT
        )
        await ConversationInitialRun.objects.filter(pk=record.pk).aupdate(
            created_at=timezone.now() - INITIAL_RUN_TIMEOUT + timedelta(milliseconds=80)
        )
        dummy_run = _DummyRun(run_id="run-edge-submit")
        dummy_health = RuntimeHealth(
            model="fake:write-file",
            conversation_id=str(conversation.id),
            context_version=0,
            log_seq=0,
            ui_event_seq=0,
            running=False,
        )

        async def fast_open(*args, **kwargs):
            return object(), dummy_health

        async def slow_submit(*args, **kwargs):
            # Exceeds the 80ms remaining provision deadline; must not be cancelled mid-POST.
            await asyncio.sleep(0.15)
            return dummy_run

        monkeypatch.setattr(runner, "open_resumed_client", fast_open)
        monkeypatch.setattr(runner, "submit_user_turn", slow_submit)

        await runner.execute_initial_run(conversation.id)

        await record.arefresh_from_db()
        assert dummy_run.closed is True
        assert record.status == InitialRunStatus.STARTED
        assert record.run_id == "run-edge-submit"

    @pytest.mark.parametrize("evidence", ["running", "replicated", "other-run"])
    async def test_uncertain_submit_keeps_input_and_checks_exact_run(self, monkeypatch, evidence):
        conversation = await make_conversation()
        record = await ConversationInitialRun.objects.acreate(
            conversation=conversation, prompt=PROMPT, tenant_id=TENANT
        )

        class Client:
            async def start_run(self, *, run_id, **kwargs):
                self.run_id = run_id
                if evidence == "replicated":
                    await ConversationUiEvent.objects.acreate(
                        conversation=conversation, run_id=run_id, seq=1, recorded_at=timezone.now(), payload={}
                    )
                raise AgentRunStartTimeout("no headers")

            async def health(self):
                if evidence == "replicated":
                    raise AgentUnavailableError("already gone")
                return attrs.evolve(HEALTH, run_id=self.run_id if evidence == "running" else "another")

        async def fake_open(*args, **kwargs):
            return Client(), HEALTH

        monkeypatch.setattr(runner, "open_resumed_client", fake_open)
        await runner.execute_initial_run(conversation.id)

        await record.arefresh_from_db()
        message = await ConversationUserMessage.objects.aget(conversation=conversation)
        assert message.run_id == record.run_id
        assert record.run_id
        if evidence == "other-run":
            assert record.status == InitialRunStatus.FAILED
            assert record.error_msg == INITIAL_RUN_TIMED_OUT_MESSAGE
        else:
            assert record.status == InitialRunStatus.STARTED

    async def test_logs_warning_when_complete_loses_race_to_terminal_record(self, monkeypatch, caplog):
        """If the record became failed right before complete(), log a warning rather than silently reporting success."""
        conversation = await make_conversation()
        record = await ConversationInitialRun.objects.acreate(
            conversation=conversation, prompt=PROMPT, tenant_id=TENANT
        )
        dummy_run = _DummyRun(run_id="run-raced")
        dummy_health = RuntimeHealth(
            model="fake:write-file",
            conversation_id=str(conversation.id),
            context_version=0,
            log_seq=0,
            ui_event_seq=0,
            running=False,
        )

        async def fake_open(*args, **kwargs):
            return object(), dummy_health

        async def submit_and_race_timeout(*args, **kwargs):
            # Simulate a concurrent poll marking the record failed between _is_still_pending and complete().
            await InitialRunStateController(conversation.id).fail(INITIAL_RUN_TIMED_OUT_MESSAGE)
            return dummy_run

        monkeypatch.setattr(runner, "open_resumed_client", fake_open)
        monkeypatch.setattr(runner, "submit_user_turn", submit_and_race_timeout)

        with caplog.at_level("WARNING", logger=runner.__name__):
            await runner.execute_initial_run(conversation.id)

        await record.arefresh_from_db()
        assert dummy_run.closed is True
        assert record.status == InitialRunStatus.FAILED
        assert any("already reached a terminal state" in rec.message for rec in caplog.records)
