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

"""Unit tests for :mod:`app_spark_api.agent.conversations.delivery.state` and ``delivery.hint``."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.utils import timezone

from app_spark_api.agent.conversations import services
from app_spark_api.agent.conversations.delivery import state as delivery_state
from app_spark_api.agent.conversations.delivery.hint import DELIVERY_TIMEOUT
from app_spark_api.agent.conversations.entities import DeliveryHint
from app_spark_api.agent.conversations.lifecycle import start
from app_spark_api.agent.conversations.models import Conversation, ConversationUserMessage
from app_spark_api.agent.conversations.state_models import ConversationCheckpoint, ConversationUiEvent
from app_spark_api.agent.runtime import PreviewStartOutcome
from app_spark_api.agent.runtime.entities import AgentRuntimeHandle, RuntimeHealth
from app_spark_api.agent.runtime.exceptions import AgentUnavailableError

pytestmark = pytest.mark.django_db(transaction=True)

PROMPT = "build a pomodoro timer"


class TestGetStateAndDeliveryHint:
    async def test_get_state_is_strictly_read_only_across_sending_unconfirmed_and_reconciled(
        self, conversation, fake_agent_runtime
    ):
        message = await ConversationUserMessage.objects.acreate(
            conversation=conversation,
            content=PROMPT,
            run_id="run-1",
            after_seq=0,
            pending_delivery=True,
            owner=conversation.owner,
            tenant_id=conversation.tenant_id,
        )
        original_updated_at = message.updated_at

        # 1. Within timeout -> sending, no DB mutation.
        fake_agent_runtime.set_cold()
        sending_state = await services.get_state(conversation)
        assert sending_state.delivery_hint == DeliveryHint.SENDING
        await message.arefresh_from_db()
        assert (message.pending_delivery, message.delivery_error, message.updated_at) == (
            True,
            "",
            original_updated_at,
        )

        # 2. Past timeout -> unconfirmed, still strictly read-only.
        overdue = timezone.now() - DELIVERY_TIMEOUT - timedelta(seconds=5)
        await ConversationUserMessage.objects.filter(pk=message.id).aupdate(created_at=overdue)
        await message.arefresh_from_db()
        overdue_updated_at = message.updated_at

        unconfirmed_state = await services.get_state(conversation)
        assert unconfirmed_state.delivery_hint == DeliveryHint.UNCONFIRMED
        assert await delivery_state.is_delivery_pending(conversation) is False
        await message.arefresh_from_db()
        assert (message.pending_delivery, message.delivery_error, message.updated_at) == (True, "", overdue_updated_at)

        # 3. Runtime actively running the same run_id -> delivery_hint=None without mutating DB.
        handle = AgentRuntimeHandle(
            conversation_id=str(conversation.id),
            base_url="http://127.0.0.1:9999",
            runtime_token="tok",
        )
        fake_agent_runtime.set_health(
            RuntimeHealth(
                model="fake:chat",
                conversation_id=str(conversation.id),
                context_version=0,
                log_seq=0,
                ui_event_seq=0,
                running=True,
                run_id="run-1",
                model_ready=True,
            ),
            handle=handle,
        )
        running_state = await services.get_state(conversation)
        assert running_state.running is True
        assert running_state.delivery_hint is None
        assert await delivery_state.is_delivery_pending(conversation) is False
        await message.arefresh_from_db()
        assert message.pending_delivery is True

        # 4. Cold Runtime but replicated UI event exists for run_id -> delivery_hint=None (fast finish / crash).
        fake_agent_runtime.set_cold()
        await ConversationUiEvent.objects.acreate(
            conversation=conversation,
            seq=1,
            run_id="run-1",
            payload={"type": "RUN_FINISHED", "runId": "run-1"},
            recorded_at=timezone.now(),
        )
        replicated_state = await services.get_state(conversation)
        assert replicated_state.delivery_hint is None
        assert await delivery_state.is_delivery_pending(conversation) is False
        await message.arefresh_from_db()
        assert message.pending_delivery is True

    async def test_inspect_runtime_retries_once_on_transient_health_failure(
        self, conversation, fake_agent_runtime, monkeypatch
    ):
        """A single transient /health failure is absorbed transparently; persistent failure degrades to idle."""
        handle = AgentRuntimeHandle(
            conversation_id=str(conversation.id),
            base_url="http://127.0.0.1:9999",
            runtime_token="tok",
        )
        healthy = RuntimeHealth(
            model="fake:chat",
            conversation_id=str(conversation.id),
            context_version=0,
            log_seq=0,
            ui_event_seq=0,
            running=True,
            run_id="r1",
            model_ready=True,
        )
        monkeypatch.setattr(services, "HEALTH_INSPECT_RETRY_DELAY_SECONDS", 0)

        # 1. First probe fails transiently, retry succeeds -> running=True.
        fake_agent_runtime.set_health_sequence([AgentUnavailableError("502"), healthy], handle=handle)
        recovered = await services.get_state(conversation)
        assert fake_agent_runtime.health_calls == 2
        assert recovered.running is True
        assert recovered.run_id == "r1"

        # 2. Both probes fail -> cleanly degrades to running=False without raising.
        fake_agent_runtime.set_health_sequence(
            [AgentUnavailableError("502"), AgentUnavailableError("502")], handle=handle
        )
        degraded = await services.get_state(conversation)
        assert fake_agent_runtime.health_calls == 2
        assert degraded.running is False
        assert degraded.run_id is None

    async def test_get_state_reads_latest_message_before_runtime_to_avoid_completion_race(
        self, conversation, fake_agent_runtime
    ):
        """Clearing pending_delivery while /health is queried must not yield (running=False, delivery_hint=None)."""
        message = await ConversationUserMessage.objects.acreate(
            conversation=conversation,
            content=PROMPT,
            run_id="run-race",
            after_seq=0,
            pending_delivery=True,
            owner=conversation.owner,
            tenant_id=conversation.tenant_id,
        )

        async def clear_during_peek(_conversation_id: str) -> None:
            await message.mark_delivery_accepted()

        fake_agent_runtime.set_cold()
        fake_agent_runtime.provider.on_peek = clear_during_peek

        snapshot = await services.get_state(conversation)
        assert snapshot.running is False
        assert snapshot.delivery_hint == DeliveryHint.SENDING

        next_snapshot = await services.get_state(conversation)
        assert next_snapshot.delivery_hint is None

    async def test_ordinary_or_retried_conversation_has_no_delivery_hint_and_skips_runtime_peek(
        self, conversation, fake_agent_runtime
    ):
        fake_agent_runtime.set_cold()

        # Empty conversation: is_delivery_pending short-circuits without touching Runtime.
        assert await delivery_state.is_delivery_pending(conversation) is False
        assert fake_agent_runtime.provider.peek_calls == []
        assert (await services.get_state(conversation)).delivery_hint is None

        # An older pending message superseded by a newer normal user message no longer hints sending.
        await ConversationUserMessage.objects.acreate(
            conversation=conversation,
            content="first",
            run_id="run-1",
            after_seq=0,
            pending_delivery=True,
            owner=conversation.owner,
            tenant_id=conversation.tenant_id,
        )
        await ConversationUserMessage.objects.acreate(
            conversation=conversation,
            content="second",
            run_id="run-2",
            after_seq=0,
            pending_delivery=False,
            owner=conversation.owner,
            tenant_id=conversation.tenant_id,
        )
        fake_agent_runtime.provider.peek_calls.clear()
        assert await delivery_state.is_delivery_pending(conversation) is False
        assert fake_agent_runtime.provider.peek_calls == []
        assert (await services.get_state(conversation)).delivery_hint is None

    async def test_start_preview_returns_no_project_while_delivery_is_sending_and_proceeds_once_unconfirmed(
        self, conversation, fake_agent_runtime, monkeypatch
    ):
        message = await ConversationUserMessage.objects.acreate(
            conversation=conversation,
            content=PROMPT,
            run_id="run-preview",
            after_seq=0,
            pending_delivery=True,
            owner=conversation.owner,
            tenant_id=conversation.tenant_id,
        )
        fake_agent_runtime.set_cold()

        opened = 0

        async def fake_open_resumed_client(*args, **kwargs):
            nonlocal opened
            opened += 1
            client = SimpleNamespace(start_preview=self._starting_preview)
            return client, RuntimeHealth(
                model="fake:chat",
                conversation_id=str(conversation.id),
                context_version=0,
                log_seq=0,
                ui_event_seq=0,
                running=False,
                model_ready=True,
            )

        monkeypatch.setattr(start, "open_resumed_client", fake_open_resumed_client)

        assert await start.start_preview(conversation) == PreviewStartOutcome.NO_PROJECT
        assert opened == 0

        # Once DELIVERY_TIMEOUT elapses (unconfirmed), preview is no longer blocked.
        overdue = timezone.now() - DELIVERY_TIMEOUT - timedelta(seconds=1)
        await ConversationUserMessage.objects.filter(pk=message.id).aupdate(created_at=overdue)
        assert await start.start_preview(conversation) == PreviewStartOutcome.STARTING
        assert opened == 1

    async def test_start_preview_does_not_block_pending_delivery_when_project_already_has_checkpoint(
        self, conversation, fake_agent_runtime, monkeypatch
    ):
        """An existing project with saved code must not be reported as no_project by a later background delivery."""
        earlier_conv = await Conversation.objects.acreate(
            project_id=conversation.project_id,
            number=2,
            owner=conversation.owner,
            tenant_id=conversation.tenant_id,
        )
        await ConversationCheckpoint.objects.acreate(
            conversation=earlier_conv,
            run_id="run-earlier",
            commit="a" * 40,
            tag="v1",
            context_version=1,
        )
        await ConversationUserMessage.objects.acreate(
            conversation=conversation,
            content="follow-up background task",
            run_id="run-followup",
            after_seq=0,
            pending_delivery=True,
            owner=conversation.owner,
            tenant_id=conversation.tenant_id,
        )
        fake_agent_runtime.set_cold()

        opened = 0

        async def fake_open_resumed_client(*args, **kwargs):
            nonlocal opened
            opened += 1
            client = SimpleNamespace(start_preview=self._starting_preview)
            return client, RuntimeHealth(
                model="fake:chat",
                conversation_id=str(conversation.id),
                context_version=0,
                log_seq=0,
                ui_event_seq=0,
                running=False,
                model_ready=True,
            )

        monkeypatch.setattr(start, "open_resumed_client", fake_open_resumed_client)

        assert await delivery_state.is_delivery_pending(conversation) is True
        assert await delivery_state.is_awaiting_initial_workspace_delivery(conversation) is False
        assert await start.start_preview(conversation) == PreviewStartOutcome.STARTING
        assert opened == 1

    async def test_start_preview_does_not_block_pending_delivery_when_conversation_has_earlier_ui_events(
        self, conversation, fake_agent_runtime, monkeypatch
    ):
        """A conversation with earlier turns may already have files in its workspace and must not return no_project."""
        await ConversationUiEvent.objects.acreate(
            conversation=conversation,
            seq=1,
            run_id="run-earlier",
            payload={"type": "RUN_FINISHED", "runId": "run-earlier"},
            recorded_at=timezone.now(),
        )
        await ConversationUserMessage.objects.acreate(
            conversation=conversation,
            content="follow-up background task",
            run_id="run-followup",
            after_seq=1,
            pending_delivery=True,
            owner=conversation.owner,
            tenant_id=conversation.tenant_id,
        )
        fake_agent_runtime.set_cold()

        opened = 0

        async def fake_open_resumed_client(*args, **kwargs):
            nonlocal opened
            opened += 1
            client = SimpleNamespace(start_preview=self._starting_preview)
            return client, RuntimeHealth(
                model="fake:chat",
                conversation_id=str(conversation.id),
                context_version=0,
                log_seq=0,
                ui_event_seq=1,
                running=False,
                model_ready=True,
            )

        monkeypatch.setattr(start, "open_resumed_client", fake_open_resumed_client)

        assert await delivery_state.is_delivery_pending(conversation) is True
        assert await delivery_state.is_awaiting_initial_workspace_delivery(conversation) is False
        assert await start.start_preview(conversation) == PreviewStartOutcome.STARTING
        assert opened == 1

    @staticmethod
    async def _starting_preview() -> PreviewStartOutcome:
        return PreviewStartOutcome.STARTING
