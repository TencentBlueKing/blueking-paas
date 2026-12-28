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

"""Unit tests for :mod:`app_spark_api.agent.conversations.delivery.deliverer`."""

from __future__ import annotations

import asyncio
import contextvars
import threading
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx2
import pytest
from asgiref.sync import SyncToAsync, sync_to_async
from django.db import connections
from django.utils import timezone

from app_spark_api.agent.conversations.delivery import deliverer as delivery
from app_spark_api.agent.conversations.delivery.deliverer import (
    MessageDeliveryScheduler,
    UserMessageDeliverer,
)
from app_spark_api.agent.conversations.delivery.hint import DELIVERY_TIMEOUT
from app_spark_api.agent.conversations.exceptions import ConversationClosedError
from app_spark_api.agent.conversations.lifecycle import start as lifecycle_start
from app_spark_api.agent.conversations.lifecycle.start import RuntimeTurnSubmitter
from app_spark_api.agent.conversations.models import Conversation, ConversationUserMessage
from app_spark_api.agent.runtime.entities import RuntimeHealth
from app_spark_api.agent.runtime.exceptions import (
    AgentBusyError,
    AgentProvisionError,
    AgentRunStartTimeout,
    AgentRunSubmissionUncertainError,
    AgentUnavailableError,
    AgentWorkspaceBusyError,
    AgentWorkspaceSavePendingError,
)
from app_spark_api.core.projects.models import Project
from app_spark_api.infras.bk_access_token import UserCredential, UserCredentialType
from app_spark_api.infras.forgejo.exceptions import ForgejoError
from app_spark_api.utils.api_errors.error_codes import error_codes
from tests.fakes.agent_runtime import FakeRun

pytestmark = pytest.mark.django_db(transaction=True)

PROMPT = "build a pomodoro timer"


@pytest.fixture()
def make_pending_message(conversation: Conversation):
    """Build a pre-persisted user message attached to the shared ``conversation`` fixture."""

    async def _create(
        *,
        prompt: str = PROMPT,
        run_id: str | None = None,
        pending_delivery: bool = True,
    ) -> ConversationUserMessage:
        return await ConversationUserMessage.objects.acreate(
            conversation=conversation,
            content=prompt,
            run_id=run_id if run_id is not None else str(uuid4()),
            after_seq=0,
            pending_delivery=pending_delivery,
            owner=conversation.owner,
            tenant_id=conversation.tenant_id,
        )

    return _create


def make_health(*, running: bool = False, run_id: str | None = None, context_version: int = 0) -> RuntimeHealth:
    return RuntimeHealth(
        model="fake:write-file",
        conversation_id=None,
        context_version=context_version,
        log_seq=0,
        ui_event_seq=0,
        running=running,
        run_id=run_id,
        model_ready=True,
    )


def make_fake_submitter(
    conversation: Conversation,
    *,
    context_version: int = 0,
    on_start_run=None,
    submit_deadline=None,
) -> RuntimeTurnSubmitter:
    class StubClient:
        handle = SimpleNamespace(base_url="http://127.0.0.1:9999")

        async def start_run(self, **kwargs):
            if on_start_run is not None:
                return await on_start_run(**kwargs)
            return FakeRun(run_id=kwargs["run_id"])

    return RuntimeTurnSubmitter(
        conversation=conversation,
        client=StubClient(),  # type: ignore[arg-type]
        health=make_health(context_version=context_version),
        submit_deadline=submit_deadline,
    )


class TestConversationUserMessageDeliveryMethods:
    async def test_clear_pending_delivery_and_mark_failed_are_conditional_and_sync_instance(
        self, make_pending_message
    ):
        message = await make_pending_message()

        assert await message.clear_pending_delivery() is True
        assert message.pending_delivery is False
        assert message.delivery_error == ""
        # Once terminal, subsequent transitions are no-ops.
        assert await message.mark_delivery_failed("late error") is False
        await message.arefresh_from_db()
        assert (message.pending_delivery, message.delivery_error) == (False, "")

    async def test_mark_delivery_failed_truncates_and_record_delivery_failure_swallows_db_errors(
        self, make_pending_message, monkeypatch
    ):
        message = await make_pending_message()
        long_err = "x" * (ConversationUserMessage.DELIVERY_ERROR_MAX_LENGTH + 50)

        assert await message.mark_delivery_failed(long_err) is True
        assert len(message.delivery_error) == ConversationUserMessage.DELIVERY_ERROR_MAX_LENGTH
        await message.arefresh_from_db()
        assert message.pending_delivery is False
        assert len(message.delivery_error) == ConversationUserMessage.DELIVERY_ERROR_MAX_LENGTH

        message2 = await make_pending_message()

        async def broken_fail(_self, _error=""):
            raise RuntimeError("db temporarily unavailable")

        monkeypatch.setattr(ConversationUserMessage, "mark_delivery_failed", broken_fail)
        # Must log and not propagate DB errors.
        await message2.record_delivery_failure("boom")


class TestUserMessageDeliverer:
    async def test_delivers_existing_message_clears_pending_and_closes_stream(
        self, conversation, make_pending_message, monkeypatch
    ):
        message = await make_pending_message(run_id="run-1")
        credential = UserCredential(
            type=UserCredentialType.BK_TOKEN,
            value="secret-token",
            username=conversation.owner,
            tenant_id=conversation.tenant_id,
        )
        seen_open: list[tuple[str, UserCredential | None, object]] = []
        seen_start_run: list[dict[str, object]] = []
        fake_run = FakeRun(run_id="run-1")

        async def on_start_run(**kwargs):
            seen_start_run.append(kwargs)
            return fake_run

        async def fake_open(cls, conv, *, credential=None, submit_deadline=None):
            seen_open.append((str(conv.id), credential, submit_deadline))
            return make_fake_submitter(
                conv, context_version=2, on_start_run=on_start_run, submit_deadline=submit_deadline
            )

        monkeypatch.setattr(RuntimeTurnSubmitter, "open", classmethod(fake_open))

        await UserMessageDeliverer(message_id=message.id, model_id="claude-sonnet", credential=credential).run()

        await message.arefresh_from_db()
        assert message.pending_delivery is False
        assert message.delivery_error == ""
        assert fake_run.closed is True
        expected_deadline = message.created_at + DELIVERY_TIMEOUT - delivery.DELIVERY_SUBMIT_BUDGET
        assert seen_open == [(str(conversation.id), credential, expected_deadline)]
        assert seen_start_run == [
            {
                "content": PROMPT,
                "run_id": "run-1",
                "context_version": 2,
                "model_id": "claude-sonnet",
                "attachments": [],
                "image_input": True,
            }
        ]
        assert await ConversationUserMessage.objects.filter(conversation=conversation).acount() == 1

    async def test_e2b_provider_uses_same_in_process_delivery_without_celery(
        self, conversation, make_pending_message, monkeypatch, settings
    ):
        """E2B also delivers in-process via asyncio task, forwarding credential directly."""
        settings.AGENT_RUNTIME_PROVIDER = "e2b"
        message = await make_pending_message(run_id="run-e2b")
        credential = UserCredential(
            type=UserCredentialType.BK_TOKEN,
            value="secret-token",
            username=conversation.owner,
            tenant_id=conversation.tenant_id,
        )
        fake_run = FakeRun(run_id="run-e2b")
        seen_creds: list[UserCredential | None] = []

        async def fake_open(cls, conv, *, credential=None, submit_deadline=None):
            seen_creds.append(credential)

            async def on_start_run(**_kwargs):
                return fake_run

            return make_fake_submitter(conv, on_start_run=on_start_run, submit_deadline=submit_deadline)

        monkeypatch.setattr(RuntimeTurnSubmitter, "open", classmethod(fake_open))

        await delivery.start_message_delivery(message, model_id="hy3", credential=credential)
        await delivery.drain_message_deliveries()

        await message.arefresh_from_db()
        assert message.pending_delivery is False
        assert message.delivery_error == ""
        assert seen_creds == [credential]
        assert fake_run.closed is True

    async def test_scheduler_deduplicates_by_message_id_and_isolates_contextvars(
        self, make_pending_message, monkeypatch
    ):
        message = await make_pending_message()
        request_marker: contextvars.ContextVar[str] = contextvars.ContextVar("request_marker", default="clean")
        observed_markers: list[str] = []
        started = asyncio.Event()
        release = asyncio.Event()

        async def fake_run(self):
            observed_markers.append(request_marker.get())
            started.set()
            await release.wait()

        monkeypatch.setattr(UserMessageDeliverer, "run", fake_run)
        scheduler = MessageDeliveryScheduler()

        token = request_marker.set("request-scoped")
        try:
            task1 = scheduler.schedule(message.id)
            task2 = scheduler.schedule(message.id)
        finally:
            request_marker.reset(token)

        assert task1 is task2
        await started.wait()
        release.set()
        await scheduler.drain()

        assert observed_markers == ["clean"]
        assert message.id not in scheduler._tasks

    async def test_scheduler_runs_delivery_on_dedicated_thread_and_closes_db_connection(
        self, make_pending_message, monkeypatch
    ):
        message = await make_pending_message(run_id="run-db-close")
        single_thread_id = SyncToAsync.single_thread_executor.submit(threading.get_ident).result()
        observed: list[tuple[int, object, bool]] = []

        async def fake_open(cls, conv, *, credential=None, submit_deadline=None):
            def inspect_db_state() -> tuple[int, object, bool]:
                conn = connections["default"]
                return threading.get_ident(), conn, conn.connection is not None

            observed.append(await sync_to_async(inspect_db_state)())
            return make_fake_submitter(conv, submit_deadline=submit_deadline)

        monkeypatch.setattr(RuntimeTurnSubmitter, "open", classmethod(fake_open))
        scheduler = MessageDeliveryScheduler()

        scheduler.schedule(message.id)
        await scheduler.drain()

        assert len(observed) == 1
        worker_thread_id, task_conn, was_open_during_run = observed[0]
        assert worker_thread_id != single_thread_id
        assert was_open_during_run is True
        assert getattr(task_conn, "connection") is None
        await message.arefresh_from_db()
        assert message.pending_delivery is False

    async def test_scheduler_start_marks_failed_when_scheduling_raises(self, make_pending_message, monkeypatch):
        message = await make_pending_message()
        scheduler = MessageDeliveryScheduler()

        def boom(*args, **kwargs):
            raise RuntimeError("loop broken")

        monkeypatch.setattr(scheduler, "schedule", boom)

        await scheduler.start(message)

        await message.arefresh_from_db()
        assert message.pending_delivery is False
        assert message.delivery_error == delivery.DELIVERY_FAILED_MESSAGE

    async def test_scheduler_drain_cancels_tasks_exceeding_timeout(
        self, make_pending_message, monkeypatch, caplog: pytest.LogCaptureFixture
    ):
        message = await make_pending_message()
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def slow_run(self):
            started.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        monkeypatch.setattr(UserMessageDeliverer, "run", slow_run)
        scheduler = MessageDeliveryScheduler()
        scheduler.schedule(message.id)
        await started.wait()

        with caplog.at_level("WARNING", logger=delivery.__name__):
            await asyncio.wait_for(scheduler.drain(grace_seconds=0.05), timeout=1.0)

        assert cancelled.is_set()
        assert message.id not in scheduler._tasks
        assert any("did not finish within" in rec.message for rec in caplog.records)

        with pytest.raises(ValueError, match="positive or None"):
            await scheduler.drain(grace_seconds=0)

    @pytest.mark.parametrize(
        ("exc", "expected_detail"),
        [
            (AgentProvisionError("internal http://secret.internal:9000"), str(error_codes.AGENT_UNAVAILABLE.message)),
            (AgentWorkspaceBusyError("busy"), str(error_codes.AGENT_WORKSPACE_BUSY.message)),
            (AgentWorkspaceSavePendingError("unsaved"), str(error_codes.AGENT_WORKSPACE_SAVE_PENDING.message)),
            (ForgejoError("forgejo http://secret.internal:3000"), str(error_codes.REPO_SERVER_UNAVAILABLE.message)),
            (RuntimeError("raw secret token"), delivery.DELIVERY_FAILED_MESSAGE),
        ],
    )
    async def test_provision_failure_records_safe_error_and_keeps_message(
        self, make_pending_message, monkeypatch, exc, expected_detail
    ):
        message = await make_pending_message()

        async def fail_open(cls, _conv, *, credential=None, submit_deadline=None):
            raise exc

        monkeypatch.setattr(RuntimeTurnSubmitter, "open", classmethod(fail_open))

        await UserMessageDeliverer(message_id=message.id).run()

        await message.arefresh_from_db()
        assert message.pending_delivery is False
        assert message.delivery_error == expected_detail
        assert message.content == PROMPT

    async def test_provision_timeout_records_timeout_and_never_submits(self, make_pending_message, monkeypatch):
        message = await make_pending_message()
        # Leave 0.05s before submit_deadline so RuntimeTurnSubmitter.open times out promptly.
        almost_expired = (
            timezone.now() - (DELIVERY_TIMEOUT - delivery.DELIVERY_SUBMIT_BUDGET) + timedelta(seconds=0.05)
        )
        await ConversationUserMessage.objects.filter(pk=message.id).aupdate(created_at=almost_expired)

        async def slow_open_resumed(_conv, _credential):
            await asyncio.sleep(5)
            raise AssertionError("open_resumed_client should have timed out")

        monkeypatch.setattr(lifecycle_start, "open_resumed_client", slow_open_resumed)

        await UserMessageDeliverer(message_id=message.id).run()

        await message.arefresh_from_db()
        assert message.pending_delivery is False
        assert message.delivery_error == delivery.DELIVERY_TIMED_OUT_MESSAGE

    async def test_message_past_submit_deadline_before_post_is_not_submitted(self, make_pending_message, monkeypatch):
        """High 1: once submit_deadline has elapsed by the time POST would start, abort POST."""
        message = await make_pending_message()

        async def unexpected_submit(**_kwargs):
            raise AssertionError("submit_user_message must not run once submit_deadline has passed")

        async def open_returning_expired_deadline(cls, conv, *, credential=None, submit_deadline=None):
            return make_fake_submitter(
                conv,
                on_start_run=unexpected_submit,
                submit_deadline=timezone.now() - timedelta(seconds=1),
            )

        monkeypatch.setattr(RuntimeTurnSubmitter, "open", classmethod(open_returning_expired_deadline))

        await UserMessageDeliverer(message_id=message.id).run()

        await message.arefresh_from_db()
        assert message.pending_delivery is False
        assert message.delivery_error == delivery.DELIVERY_TIMED_OUT_MESSAGE

    async def test_submit_uses_its_own_timeout_once_provision_finishes_in_time(
        self, make_pending_message, monkeypatch
    ):
        """Provision timeout must not cancel submit_user_message once POST starts before submit_deadline."""
        message = await make_pending_message(run_id="run-slow-post")
        barely_in_budget = (
            timezone.now() - (DELIVERY_TIMEOUT - delivery.DELIVERY_SUBMIT_BUDGET) + timedelta(seconds=0.15)
        )
        await ConversationUserMessage.objects.filter(pk=message.id).aupdate(created_at=barely_in_budget)
        fake_run = FakeRun(run_id="run-slow-post")

        async def slow_submit(**_kwargs):
            await asyncio.sleep(0.25)
            return fake_run

        async def fast_open(cls, conv, *, credential=None, submit_deadline=None):
            return make_fake_submitter(conv, on_start_run=slow_submit, submit_deadline=submit_deadline)

        monkeypatch.setattr(RuntimeTurnSubmitter, "open", classmethod(fast_open))

        await UserMessageDeliverer(message_id=message.id).run()

        await message.arefresh_from_db()
        assert message.pending_delivery is False
        assert message.delivery_error == ""
        assert fake_run.closed is True

    @pytest.mark.parametrize(
        "exc",
        [
            AgentRunStartTimeout("timed out waiting for headers"),
            AgentRunSubmissionUncertainError("pre-header read error"),
        ],
    )
    async def test_uncertain_transport_failure_keeps_pending_without_error_or_delete(
        self, make_pending_message, monkeypatch, exc
    ):
        """Lost response headers / pre-header drop leaves pending_delivery=True so get_state reconciles or expires."""
        message = await make_pending_message()

        async def fail_submit(**_kwargs):
            raise exc

        async def fake_open(cls, conv, *, credential=None, submit_deadline=None):
            return make_fake_submitter(conv, on_start_run=fail_submit, submit_deadline=submit_deadline)

        monkeypatch.setattr(RuntimeTurnSubmitter, "open", classmethod(fake_open))

        await UserMessageDeliverer(message_id=message.id).run()

        await message.arefresh_from_db()
        assert message.pending_delivery is True
        assert message.delivery_error == ""

    @pytest.mark.parametrize(
        ("exc", "cause", "expected_detail"),
        [
            (AgentBusyError("already running"), None, str(error_codes.AGENT_BUSY.message)),
            (
                AgentUnavailableError("connect refused"),
                httpx2.ConnectError("connection refused"),
                str(error_codes.AGENT_UNAVAILABLE.message),
            ),
            (
                AgentUnavailableError("mid-refusal read error"),
                httpx2.ReadError("reset while reading 409 body"),
                str(error_codes.AGENT_UNAVAILABLE.message),
            ),
        ],
    )
    async def test_explicit_submit_refusal_records_delivery_error_and_keeps_message(
        self, make_pending_message, monkeypatch, exc, cause, expected_detail
    ):
        if cause is not None:
            exc.__cause__ = cause
        message = await make_pending_message()

        async def fail_submit(**_kwargs):
            raise exc

        async def fake_open(cls, conv, *, credential=None, submit_deadline=None):
            return make_fake_submitter(conv, on_start_run=fail_submit, submit_deadline=submit_deadline)

        monkeypatch.setattr(RuntimeTurnSubmitter, "open", classmethod(fake_open))

        await UserMessageDeliverer(message_id=message.id).run()

        await message.arefresh_from_db()
        assert message.pending_delivery is False
        assert message.delivery_error == expected_detail

    async def test_aclose_failure_does_not_overwrite_accepted_delivery(self, make_pending_message, monkeypatch):
        message = await make_pending_message(run_id="run-close")
        fake_run = FakeRun(run_id="run-close", close_error=RuntimeError("socket already dead"))

        async def fake_submit(**_kwargs):
            return fake_run

        async def fake_open(cls, conv, *, credential=None, submit_deadline=None):
            return make_fake_submitter(conv, on_start_run=fake_submit, submit_deadline=submit_deadline)

        monkeypatch.setattr(RuntimeTurnSubmitter, "open", classmethod(fake_open))

        await UserMessageDeliverer(message_id=message.id).run()

        await message.arefresh_from_db()
        assert fake_run.closed is True
        assert message.pending_delivery is False
        assert message.delivery_error == ""

    async def test_closing_conversation_during_provision_aborts_submit_without_error(
        self, conversation, make_pending_message, monkeypatch
    ):
        message = await make_pending_message()

        async def unexpected_submit(**_kwargs):
            raise AssertionError("must not submit after conversation closed")

        async def close_mid_provision(cls, conv, *, credential=None, submit_deadline=None):
            await Conversation.objects.filter(pk=conversation.pk).aupdate(closed_at=timezone.now())
            return make_fake_submitter(conv, on_start_run=unexpected_submit, submit_deadline=submit_deadline)

        monkeypatch.setattr(RuntimeTurnSubmitter, "open", classmethod(close_mid_provision))

        await UserMessageDeliverer(message_id=message.id).run()

        await message.arefresh_from_db()
        assert message.pending_delivery is False
        assert message.delivery_error == ""

    async def test_deleting_project_during_provision_aborts_submit_without_error(
        self, project, make_pending_message, monkeypatch
    ):
        message = await make_pending_message()

        async def unexpected_submit(**_kwargs):
            raise AssertionError("must not submit after project deleted")

        async def delete_mid_provision(cls, conv, *, credential=None, submit_deadline=None):
            await Project.objects.filter(pk=project.pk).aupdate(is_deleted=True)
            return make_fake_submitter(conv, on_start_run=unexpected_submit, submit_deadline=submit_deadline)

        monkeypatch.setattr(RuntimeTurnSubmitter, "open", classmethod(delete_mid_provision))

        await UserMessageDeliverer(message_id=message.id).run()

        await message.arefresh_from_db()
        assert message.pending_delivery is False
        assert message.delivery_error == ""

    async def test_conversation_closed_error_during_provision_clears_pending_silently(
        self, make_pending_message, monkeypatch
    ):
        message = await make_pending_message()

        async def raise_closed(cls, _conv, *, credential=None, submit_deadline=None):
            raise ConversationClosedError("closed")

        monkeypatch.setattr(RuntimeTurnSubmitter, "open", classmethod(raise_closed))

        await UserMessageDeliverer(message_id=message.id).run()

        await message.arefresh_from_db()
        assert message.pending_delivery is False
        assert message.delivery_error == ""

    async def test_superseded_message_skips_submit(self, conversation, make_pending_message, monkeypatch):
        message = await make_pending_message()

        async def unexpected_submit(**_kwargs):
            raise AssertionError("must not submit superseded message")

        async def supersede_mid_provision(cls, conv, *, credential=None, submit_deadline=None):
            await ConversationUserMessage.objects.acreate(
                conversation=conversation,
                content="manual follow-up",
                run_id="run-new",
                after_seq=0,
                pending_delivery=False,
                owner=conversation.owner,
                tenant_id=conversation.tenant_id,
            )
            return make_fake_submitter(conv, on_start_run=unexpected_submit, submit_deadline=submit_deadline)

        monkeypatch.setattr(RuntimeTurnSubmitter, "open", classmethod(supersede_mid_provision))

        await UserMessageDeliverer(message_id=message.id).run()
