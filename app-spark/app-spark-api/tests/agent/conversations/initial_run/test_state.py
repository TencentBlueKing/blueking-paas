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

"""Unit tests for ``InitialRunStateController`` and state/preview guards."""

from __future__ import annotations

from datetime import timedelta

import attrs
import pytest
from django.utils import timezone

from app_spark_api.agent.conversations import services
from app_spark_api.agent.conversations.initial_run.constants import (
    INITIAL_RUN_TIMED_OUT_MESSAGE,
    INITIAL_RUN_TIMEOUT,
    InitialRunStatus,
)
from app_spark_api.agent.conversations.initial_run.state import InitialRunStateController
from app_spark_api.agent.conversations.lifecycle import start
from app_spark_api.agent.conversations.models import (
    Conversation,
    ConversationInitialRun,
    ConversationUserMessage,
)
from app_spark_api.agent.runtime.constants import PreviewStartOutcome
from app_spark_api.core.projects.models import Project
from app_spark_api.utils.api_errors.error_codes import error_codes
from tests.agent.conversations.initial_run.helpers import OWNER, PROMPT, TENANT, make_conversation
from tests.agent.conversations.support import HEALTH, FakeClient, install_fake_provider

pytestmark = pytest.mark.django_db(transaction=True)


class TestInitialRunStateController:
    async def test_claim_is_atomic_and_only_succeeds_once(self):
        conversation = await make_conversation()
        record = await ConversationInitialRun.objects.acreate(
            conversation=conversation, prompt=PROMPT, tenant_id=TENANT
        )
        controller = InitialRunStateController(conversation.id)

        assert await controller.claim("first") is True
        await record.arefresh_from_db()
        assert record.started_at is not None
        assert await controller.claim("duplicate") is False
        await record.arefresh_from_db()
        assert record.run_id == "first"

    async def test_complete_and_fail_do_not_overwrite_finished_records(self):
        conversation = await make_conversation()
        record = await ConversationInitialRun.objects.acreate(
            conversation=conversation, prompt=PROMPT, tenant_id=TENANT
        )
        controller = InitialRunStateController(conversation.id)

        assert await controller.complete("run-123") is True
        assert await controller.complete("run-456") is False
        assert await controller.fail("late error") is False
        await record.arefresh_from_db()

        assert record.status == InitialRunStatus.STARTED
        assert record.run_id == "run-123"
        assert record.completed_at is not None
        assert record.error_at is None
        assert record.error_msg == ""

    async def test_get_respects_expire_flag(self):
        conversation = await make_conversation()
        record = await ConversationInitialRun.objects.acreate(
            conversation=conversation, prompt=PROMPT, tenant_id=TENANT
        )
        await ConversationInitialRun.objects.filter(pk=record.pk).aupdate(
            created_at=timezone.now() - INITIAL_RUN_TIMEOUT - timedelta(seconds=5)
        )
        controller = InitialRunStateController(conversation.id)

        unexpired = await controller.get(expire=False)
        assert unexpired is not None
        assert unexpired.status == InitialRunStatus.PENDING

        expired = await controller.get(expire=True)
        assert expired is not None
        assert expired.status == InitialRunStatus.FAILED
        assert expired.error_msg == INITIAL_RUN_TIMED_OUT_MESSAGE

    async def test_get_fails_pending_record_when_conversation_closed_or_project_deleted(self):
        closed_conv = await make_conversation(project_id="p-closed-conv")
        await Conversation.objects.filter(pk=closed_conv.pk).aupdate(closed_at=timezone.now())
        await ConversationInitialRun.objects.acreate(conversation=closed_conv, prompt=PROMPT, tenant_id=TENANT)

        closed_record = await InitialRunStateController(closed_conv.id).get(expire=True, fail_if_inactive=True)
        assert closed_record is not None
        assert closed_record.status == InitialRunStatus.FAILED
        assert closed_record.error_msg == str(error_codes.CONVERSATION_CLOSED.message)
        # select_related 缓存刷新后仍保留，异步下访问关联对象不会触发同步查询。
        assert closed_record.conversation.is_live is False

        deleted_proj_conv = await make_conversation(project_id="p-deleted-proj")
        await Project.objects.filter(pk=deleted_proj_conv.project_id).aupdate(is_deleted=True)
        await ConversationInitialRun.objects.acreate(conversation=deleted_proj_conv, prompt=PROMPT, tenant_id=TENANT)

        deleted_record = await InitialRunStateController(deleted_proj_conv.id).get(expire=True, fail_if_inactive=True)
        assert deleted_record is not None
        assert deleted_record.status == InitialRunStatus.FAILED
        assert deleted_record.error_msg == str(error_codes.CONVERSATION_CLOSED.message)
        assert deleted_record.conversation.project.is_deleted is True

    async def test_fail_for_project_only_updates_pending_records_of_target_project(self):
        conv_pending = await make_conversation(project_id="p-bulk-target")
        conv_started = await services.create_conversation(conv_pending.project, owner=OWNER)
        conv_other = await make_conversation(project_id="p-bulk-other")

        rec_pending = await ConversationInitialRun.objects.acreate(
            conversation=conv_pending, prompt=PROMPT, tenant_id=TENANT
        )
        rec_started = await ConversationInitialRun.objects.acreate(
            conversation=conv_started, prompt=PROMPT, tenant_id=TENANT
        )
        rec_other = await ConversationInitialRun.objects.acreate(
            conversation=conv_other, prompt=PROMPT, tenant_id=TENANT
        )
        await InitialRunStateController(conv_started.id).complete("run-done")

        updated = await InitialRunStateController.fail_for_project("p-bulk-target", "project closed")
        assert updated == 1

        await rec_pending.arefresh_from_db()
        await rec_started.arefresh_from_db()
        await rec_other.arefresh_from_db()
        assert rec_pending.status == InitialRunStatus.FAILED
        assert rec_pending.error_msg == "project closed"
        assert rec_started.status == InitialRunStatus.STARTED
        assert rec_other.status == InitialRunStatus.PENDING


class TestStateAndPreviewGuards:
    async def test_start_between_health_snapshot_and_response_keeps_polling(self, monkeypatch):
        conversation = await make_conversation()
        await ConversationInitialRun.objects.acreate(conversation=conversation, prompt=PROMPT, tenant_id=TENANT)
        controller = InitialRunStateController(conversation.id)
        assert await controller.claim("first")
        install_fake_provider(monkeypatch)

        async def health_before_acceptance(self):
            # The Runtime was idle at sampling time, but the worker completes before the read returns.
            await controller.complete("first")
            return attrs.evolve(HEALTH, running=False, run_id=None)

        with monkeypatch.context() as patch:
            patch.setattr(FakeClient, "health", health_before_acceptance)
            snapshot = await services.get_state(conversation)
        assert not snapshot.running
        assert snapshot.initial_run is not None
        assert snapshot.initial_run.status == InitialRunStatus.PENDING

        FakeClient.answer = attrs.evolve(HEALTH, run_id="first")
        current = await services.get_state(conversation)
        assert current.initial_run is not None
        assert current.initial_run.status == InitialRunStatus.STARTED
        assert current.running
        assert current.run_id == "first"

    async def test_lost_worker_after_saving_input_does_not_hide_timeout(self, monkeypatch):
        conversation = await make_conversation()
        install_fake_provider(monkeypatch).handle = None
        record = await ConversationInitialRun.objects.acreate(
            conversation=conversation, prompt=PROMPT, tenant_id=TENANT
        )
        assert await InitialRunStateController(conversation.id).claim("first")
        await ConversationUserMessage.objects.acreate(
            conversation=conversation, content=PROMPT, run_id="first", after_seq=0, tenant_id=TENANT, owner=OWNER
        )
        await ConversationInitialRun.objects.filter(pk=record.pk).aupdate(
            created_at=timezone.now() - INITIAL_RUN_TIMEOUT
        )

        failed = await services.get_state(conversation)
        assert failed.initial_run is not None
        assert failed.initial_run.status == InitialRunStatus.FAILED
        assert failed.initial_run.error_msg == INITIAL_RUN_TIMED_OUT_MESSAGE

        # A deliberate retry may contain exactly the same text.
        await ConversationUserMessage.objects.acreate(
            conversation=conversation, content=PROMPT, run_id="retry", after_seq=0, tenant_id=TENANT, owner=OWNER
        )
        assert (await services.get_state(conversation)).initial_run is None

    async def test_start_preview_returns_no_project_while_initial_run_is_pending(self, monkeypatch):
        conversation = await make_conversation()
        await ConversationInitialRun.objects.acreate(conversation=conversation, prompt=PROMPT, tenant_id=TENANT)

        async def unexpected(*args, **kwargs):
            raise AssertionError("start_preview must not provision a runtime while initial_run is pending")

        monkeypatch.setattr(start, "open_resumed_client", unexpected)

        assert await start.start_preview(conversation) == PreviewStartOutcome.NO_PROJECT

    async def test_get_state_reports_initial_run_and_hides_stale_failure_after_user_sends_a_turn(self, monkeypatch):
        conversation = await make_conversation()
        provider = install_fake_provider(monkeypatch)
        provider.handle = None

        await ConversationInitialRun.objects.acreate(conversation=conversation, prompt=PROMPT, tenant_id=TENANT)

        pending_state = await services.get_state(conversation)
        assert pending_state.initial_run is not None
        assert pending_state.initial_run.status == InitialRunStatus.PENDING
        assert pending_state.initial_run.prompt == PROMPT

        await InitialRunStateController(conversation.id).fail("temporary outage")
        failed_state = await services.get_state(conversation)
        assert failed_state.initial_run is not None
        assert failed_state.initial_run.status == InitialRunStatus.FAILED
        assert failed_state.initial_run.error_msg == "temporary outage"

        # Once the user retries and persists a message, the stale initial-run failure disappears.
        await ConversationUserMessage.objects.acreate(
            conversation=conversation, content=PROMPT, run_id="run-retry", after_seq=0, tenant_id=TENANT, owner=OWNER
        )
        retried_state = await services.get_state(conversation)
        assert retried_state.initial_run is None

    async def test_close_conversation_fails_pending_initial_run_and_get_state_does_not_report_pending(
        self, monkeypatch
    ):
        conversation = await make_conversation()
        provider = install_fake_provider(monkeypatch)
        provider.handle = None
        record = await ConversationInitialRun.objects.acreate(
            conversation=conversation, prompt=PROMPT, tenant_id=TENANT
        )

        await services.close_conversation(conversation)

        await record.arefresh_from_db()
        assert record.status == InitialRunStatus.FAILED
        assert record.error_msg == str(error_codes.CONVERSATION_CLOSED.message)

        closed_state = await services.get_state(conversation)
        assert closed_state.initial_run is not None
        assert closed_state.initial_run.status == InitialRunStatus.FAILED

    async def test_get_state_does_not_report_started_when_runtime_runs_after_initial_failure(self, monkeypatch):
        """A user retry running on Runtime after initial_run failed must not turn initial_run into STARTED."""
        conversation = await make_conversation()
        install_fake_provider(monkeypatch)
        await ConversationInitialRun.objects.acreate(conversation=conversation, prompt=PROMPT, tenant_id=TENANT)

        # While still PENDING, a running Runtime reports STARTED (pre-commit window).
        pending_running_state = await services.get_state(conversation)
        assert pending_running_state.initial_run is not None
        assert pending_running_state.initial_run.status == InitialRunStatus.STARTED

        # Once FAILED and user sends a retry turn, running Runtime must hide the stale failure (None), not STARTED.
        await InitialRunStateController(conversation.id).fail("temporary outage")
        await ConversationUserMessage.objects.acreate(
            conversation=conversation,
            content="retry prompt",
            run_id="run-retry",
            after_seq=0,
            tenant_id=TENANT,
            owner=OWNER,
        )
        retried_running_state = await services.get_state(conversation)
        assert retried_running_state.running is True
        assert retried_running_state.initial_run is None
