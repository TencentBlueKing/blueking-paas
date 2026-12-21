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

"""Unified state reading and atomic state transitions for ``ConversationInitialRun``.

Kept as a leaf module (depending only on ``models`` and ``.constants``) so ``services``,
``.runner``, ``.tasks``, and project creation can all share one state-transition surface
without introducing circular imports.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import attrs
from django.utils import timezone

from app_spark_api.agent.conversations.initial_run.constants import (
    INITIAL_RUN_ERROR_MAX_LENGTH,
    INITIAL_RUN_TIMED_OUT_MESSAGE,
    INITIAL_RUN_TIMEOUT,
)
from app_spark_api.agent.conversations.models import (
    ConversationInitialRun,
    ConversationInitialRunQuerySet,
)
from app_spark_api.utils.api_errors.error_codes import error_codes

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID


@attrs.frozen
class InitialRunStateController:
    """Unified state reader and atomic transition controller for a conversation's initial run.

    Because ``ConversationInitialRun`` uses ``conversation`` as its primary key, every read and
    atomic state transition is addressed directly by ``conversation_id``.

    Example::

        controller = InitialRunStateController(conversation.id)
        record = await controller.get(expire=True, fail_if_inactive=True)
        if record is not None and not record.is_finished and await controller.claim(run_id):
            await controller.complete(run_id)

    :param conversation_id: Primary key of the conversation owning the initial-run record.
    """

    conversation_id: UUID

    async def get(
        self,
        *,
        expire: bool = True,
        fail_if_inactive: bool = False,
        select_related: Sequence[str] = (),
    ) -> ConversationInitialRun | None:
        """Fetch this conversation's initial-run record and optionally reconcile stale pending state.

        When a pending record is overdue (``expire=True``) or belongs to a closed conversation /
        deleted project (``fail_if_inactive=True``), this method atomically transitions it to
        ``FAILED`` and refreshes its mutable state fields from the database.

        :param expire: Advance pending records older than ``INITIAL_RUN_TIMEOUT`` to ``FAILED``.
        :param fail_if_inactive: Advance pending records whose conversation is closed or whose
            project is deleted to ``FAILED``. Automatically prefetches ``conversation`` and
            ``conversation__project``.
        :param select_related: Additional related fields to prefetch alongside the record.
        :return: The record, or ``None`` if this conversation has no initial-run record.
        """
        relations = set(select_related)
        if fail_if_inactive:
            relations.update(("conversation", "conversation__project"))

        queryset = ConversationInitialRun.objects.all()
        if relations:
            queryset = queryset.select_related(*sorted(relations))

        record = await queryset.filter(pk=self.conversation_id).afirst()
        if record is None or record.is_finished:
            return record

        failure_reason = _reconcile_failure_reason(
            record,
            expire=expire,
            fail_if_inactive=fail_if_inactive,
        )
        if failure_reason is not None:
            await self.fail(failure_reason)
            # 复用带 select_related 的 queryset 回读，既保留关联预取缓存，也避免并发级联删除时 arefresh_from_db 抛 DoesNotExist。
            return await queryset.filter(pk=self.conversation_id).afirst()
        return record

    async def claim(self, run_id: str) -> bool:
        """Atomically claim this conversation's pending initial-run record and record ``started_at``.

        Prevents duplicate worker deliveries from starting two concurrent initial turns.

        :param run_id: Reserve this ID before saving the input so a lost worker's message
            can be distinguished from a subsequent user retry.
        :return: ``True`` if this call won the claim; ``False`` if already claimed or finished.
        """
        now = timezone.now()
        changed = (
            await ConversationInitialRun.objects.unclaimed()
            .filter(pk=self.conversation_id)
            .aupdate(started_at=now, run_id=run_id, updated_at=now)
        )
        return bool(changed)

    async def complete(self, run_id: str) -> bool:
        """Atomically record that the Runtime accepted the initial turn; no-op once finished.

        :param run_id: Run ID accepted by the Agent Runtime.
        :return: ``True`` if this call transitioned the record from ``PENDING`` to ``STARTED``.
        """
        now = timezone.now()
        changed = (
            await ConversationInitialRun.objects.pending()
            .filter(pk=self.conversation_id)
            .aupdate(run_id=run_id, completed_at=now, updated_at=now)
        )
        return bool(changed)

    async def fail(self, message: str) -> bool:
        """Atomically mark this conversation's pending initial-run record as failed; no-op once finished.

        :param message: User-safe failure reason; truncated to ``INITIAL_RUN_ERROR_MAX_LENGTH``.
        :return: ``True`` if this call transitioned the record from ``PENDING`` to ``FAILED``.
        """
        changed = await _afail_pending(
            ConversationInitialRun.objects.filter(pk=self.conversation_id),
            message,
        )
        return bool(changed)

    @classmethod
    async def fail_for_project(cls, project_id: str, message: str) -> int:
        """Atomically mark every pending initial-run record under ``project_id`` as failed.

        :param project_id: Project primary key.
        :param message: User-safe failure reason; truncated to ``INITIAL_RUN_ERROR_MAX_LENGTH``.
        :return: Number of records transitioned to ``FAILED``.
        """
        return await _afail_pending(
            ConversationInitialRun.objects.for_project(project_id),
            message,
        )


def _reconcile_failure_reason(
    record: ConversationInitialRun,
    *,
    expire: bool,
    fail_if_inactive: bool,
) -> str | None:
    """Return the failure message if a pending ``record`` should be reconciled to ``FAILED``."""
    if expire and timezone.now() - record.created_at >= INITIAL_RUN_TIMEOUT:
        return INITIAL_RUN_TIMED_OUT_MESSAGE
    if fail_if_inactive and (not record.conversation.is_live or record.conversation.project.is_deleted):
        return str(error_codes.CONVERSATION_CLOSED.message)
    return None


async def _afail_pending(
    queryset: ConversationInitialRunQuerySet,
    message: str,
) -> int:
    """Atomically mark every pending initial-run record in ``queryset`` as failed."""
    now = timezone.now()
    truncated = message[:INITIAL_RUN_ERROR_MAX_LENGTH]
    return await queryset.pending().aupdate(
        error_at=now,
        error_msg=truncated,
        updated_at=now,
    )
