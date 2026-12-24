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

"""预落库用户消息的进程内后台投递。

为什么采用 API 进程内 ``asyncio`` 任务而不是 Celery：

- ``local_process`` 模式下 Agent Runtime 子进程由 API 进程直接持有与回收，Celery worker 无法共享同一份进程生命周期；
- 走 bkaidev 网关时需用用户登录态凭据（``UserCredential``）换取 ``access_token``，在进程内直接完成可避免凭据或 token 经由 broker 落盘；
- 本任务只负责拉起/恢复 Runtime 并完成一次 ``POST /runs`` 握手，Runtime 接单后即独立跑完本轮并回写状态，本任务随即关闭 SSE 订阅退出，无需额外维护队列与状态机。

最差情况（API 进程在 ``POST /runs`` 被接受前异常退出或重启）对用户的影响：

- 尚未发出的后台任务会随进程丢失，但消息已随项目同事务落库、仍可见于对话历史；
- 超过等待期（``DELIVERY_TIMEOUT``）仍无运行或回写证据时，状态接口只读返回 ``delivery_hint="unconfirmed"``，前端放开交互并提示用户检查后手动重发；
- 若 Runtime 已接受 ``POST /runs``，该轮由 Runtime 独立完成并回写，不受 API 进程重启影响。
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

import attrs
from django.utils import timezone

from app_spark_api.agent.conversations.delivery.hint import DELIVERY_TIMEOUT
from app_spark_api.agent.conversations.exceptions import ConversationClosedError
from app_spark_api.agent.conversations.lifecycle.start import (
    RuntimeTurnSubmitter,
    is_uncertain_submit_error,
)
from app_spark_api.agent.conversations.models import ConversationUserMessage
from app_spark_api.agent.runtime.client import DEFAULT_TIMEOUT_SECONDS, RUN_START_TIMEOUT_SECONDS
from app_spark_api.error_mappings import safe_error_message
from app_spark_api.utils.concurrency import create_isolated_task

if TYPE_CHECKING:
    from uuid import UUID

    from app_spark_api.agent.runtime import AgentRun
    from app_spark_api.infras.bk_access_token import UserCredential

logger = logging.getLogger(__name__)

# 提交前预留一次 POST /runs 握手和一次接流恢复的预算，防止过慢的准备任务在等待期结束后才发出旧请求。
DELIVERY_SUBMIT_BUDGET = timedelta(seconds=RUN_START_TIMEOUT_SECONDS + DEFAULT_TIMEOUT_SECONDS)

DELIVERY_FAILED_MESSAGE = ConversationUserMessage.DEFAULT_DELIVERY_FAILED_MESSAGE
DELIVERY_TIMED_OUT_MESSAGE = "Sending the message did not finish in time."


async def start_message_delivery(
    message: ConversationUserMessage,
    *,
    model_id: str | None = None,
    credential: UserCredential | None = None,
) -> None:
    """Schedule one in-process background delivery for ``message`` on the default scheduler.

    Example::

        created = await creation.PromptProjectCreator(...).create()
        await start_message_delivery(
            created.user_message,
            model_id=forwarded_model_id,
            credential=credential,
        )

    :param message: Pending :class:`ConversationUserMessage` to deliver.
    :param model_id: Validated model ID to forward to the Runtime, or ``None`` for the default.
    :param credential: Extracted user login value object; never pass an ``HttpRequest``.
    """
    await delivery_scheduler.start(message, model_id=model_id, credential=credential)


async def drain_message_deliveries(*, grace_seconds: float | None = None) -> None:
    """Wait for every currently scheduled in-process delivery task on the default scheduler.

    :param grace_seconds: Optional maximum seconds to wait before cancelling any remaining tasks.
    """
    await delivery_scheduler.drain(grace_seconds=grace_seconds)


@attrs.frozen(kw_only=True)
class UserMessageDeliverer:
    """Deliver one pre-persisted :class:`ConversationUserMessage` to its Runtime in the background.

    Composes :class:`~app_spark_api.agent.conversations.lifecycle.start.RuntimeTurnSubmitter`
    (shared with interactive ``start_run``) and :class:`DeliveryBudget`, adding the background-only
    concerns: deadline enforcement, staleness checks, model outcome recording, and detaching from
    the SSE stream once the Runtime accepts the turn.

    Example::

        await UserMessageDeliverer(
            message_id=message.id,
            model_id=forwarded_model_id,
            credential=credential,
        ).run()

    :param message_id: Primary key of the pending :class:`ConversationUserMessage`.
    :param model_id: Validated model ID to forward to the Runtime, or ``None`` for the default.
    :param credential: Extracted user login value object; never pass an ``HttpRequest``.
    :param budget: Timing budget guarding Runtime provisioning and submission.
    """

    message_id: int
    model_id: str | None = None
    credential: UserCredential | None = None
    budget: DeliveryBudget = attrs.field()

    @budget.default
    def _default_budget(self) -> DeliveryBudget:
        return DeliveryBudget()

    async def run(self) -> None:
        """Prepare the conversation's Runtime, submit ``message_id`` once, and detach."""
        message = await self._load_deliverable()
        if message is None:
            return

        submitter = await self._open_submitter(message)
        if submitter is None:
            return

        # 准备结束后再复核一次会话存活、项目状态与消息仍为最新待发项。
        message = await self._load_deliverable(require_latest=True)
        if message is None:
            return

        run = await self._submit(message, submitter)
        if run is None:
            return

        # Runtime 已接受并由自身后台驱动本轮；清掉待发送标记后立即关闭本次 SSE 订阅。
        try:
            await message.clear_pending_delivery()
        finally:
            await self._close_detached_run(run, conversation_id=message.conversation_id)
        logger.info(
            "User message %s (run %s) of conversation %s delivered",
            self.message_id,
            run.run_id,
            message.conversation_id,
        )

    async def _load_deliverable(self, *, require_latest: bool = False) -> ConversationUserMessage | None:
        """Load the message if still pending on a live, undeleted conversation."""
        message = (
            await ConversationUserMessage.objects.select_related("conversation", "conversation__project")
            .filter(pk=self.message_id)
            .afirst()
        )
        if message is None or not message.pending_delivery or not message.run_id:
            return None
        if not message.conversation.is_live or message.conversation.project.is_deleted:
            await message.clear_pending_delivery()
            return None
        if require_latest:
            latest_id = (
                await ConversationUserMessage.objects.latest_first(message.conversation_id)
                .values_list("id", flat=True)
                .afirst()
            )
            if latest_id != message.id:
                # 仅同一会话最新一条消息的 pending_delivery 有业务意义，此处跳过即可，无需再写旧行。
                logger.info(
                    "User message %s of conversation %s was superseded before submit, skipping",
                    self.message_id,
                    message.conversation_id,
                )
                return None
        return message

    async def _open_submitter(self, message: ConversationUserMessage) -> RuntimeTurnSubmitter | None:
        """Bring up and resume the Runtime within the remaining provision budget."""
        provision_remaining = self.budget.remaining_before_submit(message.created_at)
        if provision_remaining <= 0:
            logger.warning("Delivery for user message %s timed out before provisioning", message.id)
            await message.mark_delivery_failed(DELIVERY_TIMED_OUT_MESSAGE)
            return None

        try:
            async with asyncio.timeout(provision_remaining):
                return await RuntimeTurnSubmitter.open(message.conversation, credential=self.credential)
        except ConversationClosedError:
            await message.clear_pending_delivery()
        except TimeoutError:
            logger.warning(
                "Provisioning Runtime for user message %s of conversation %s timed out",
                message.id,
                message.conversation_id,
            )
            await message.mark_delivery_failed(DELIVERY_TIMED_OUT_MESSAGE)
        except Exception as exc:
            logger.exception(
                "Provisioning Runtime for user message %s of conversation %s failed",
                message.id,
                message.conversation_id,
            )
            await message.mark_delivery_failed(safe_error_message(exc, fallback=DELIVERY_FAILED_MESSAGE))
        return None

    async def _submit(
        self,
        message: ConversationUserMessage,
        submitter: RuntimeTurnSubmitter,
    ) -> AgentRun | None:
        """Perform the final zero-await budget check and submit ``message`` once."""
        # 最后一步检查剩余预算，检查与 POST /runs 调用之间不再等待数据库或其他 I/O。
        if self.budget.remaining_before_submit(message.created_at) <= 0:
            logger.warning("Delivery for user message %s missed submit budget before POST", message.id)
            await message.mark_delivery_failed(DELIVERY_TIMED_OUT_MESSAGE)
            return None

        try:
            return await submitter.submit_user_message(message, model_id=self.model_id)
        except Exception as exc:
            if is_uncertain_submit_error(exc):
                # POST 可能已被 Runtime 接受但未收到响应头/响应体：不标记明确失败、不重发，留给普通恢复或等待期结束。
                logger.warning(
                    "Delivery for user message %s (run %s) had uncertain outcome; leaving pending: %s",
                    message.id,
                    message.run_id,
                    exc,
                )
                return None
            logger.exception(
                "Submitting user message %s of conversation %s failed", message.id, message.conversation_id
            )
            await message.mark_delivery_failed(safe_error_message(exc, fallback=DELIVERY_FAILED_MESSAGE))
            return None

    async def _close_detached_run(self, run: AgentRun, *, conversation_id: UUID) -> None:
        """Best-effort close of the background task's SSE subscription after Runtime acceptance."""
        try:
            await run.aclose()
        except Exception:
            logger.warning(
                "Closing detached stream for user message %s (run %s) of conversation %s failed",
                self.message_id,
                run.run_id,
                conversation_id,
                exc_info=True,
            )


class MessageDeliveryScheduler:
    """Track and deduplicate in-process ASGI background delivery tasks by message ID."""

    def __init__(self) -> None:
        # Hold strong references keyed by message ID so GC cannot drop a task mid-provision and
        # duplicate in-process schedules for the same message collapse into one task.
        self._tasks: dict[int, asyncio.Task[None]] = {}

    async def start(
        self,
        message: ConversationUserMessage,
        *,
        model_id: str | None = None,
        credential: UserCredential | None = None,
    ) -> None:
        """Schedule one in-process background delivery for ``message``.

        Scheduling failure records a safe error on the message without raising, so a created
        project is never rolled back or hidden from the caller.

        :param message: Pending :class:`ConversationUserMessage` to deliver.
        :param model_id: Validated model ID to forward to the Runtime, or ``None`` for the default.
        :param credential: Extracted user login value object; never pass an ``HttpRequest``.
        """
        # schedule() 是纯同步方法，不会挂起事件循环，因此无需捕获 asyncio.CancelledError。
        try:
            self.schedule(message.id, model_id=model_id, credential=credential)
        except Exception:
            logger.exception("Scheduling delivery for user message %s failed", message.id)
            await message.record_delivery_failure(DELIVERY_FAILED_MESSAGE)

    def schedule(
        self,
        message_id: int,
        *,
        model_id: str | None = None,
        credential: UserCredential | None = None,
    ) -> asyncio.Task[None]:
        """Create and track a single in-process delivery task for ``message_id``.

        :param message_id: Primary key of the pending :class:`ConversationUserMessage`.
        :param model_id: Validated model ID to forward to the Runtime, or ``None`` for the default.
        :param credential: Extracted user login value object.
        :return: The running task for ``message_id`` (reusing an existing live task if already scheduled).
        """
        existing = self._tasks.get(message_id)
        if existing is not None and not existing.done():
            return existing

        deliverer = UserMessageDeliverer(
            message_id=message_id,
            model_id=model_id,
            credential=credential,
        )
        task = create_isolated_task(
            deliverer.run(),
            name=f"deliver-user-message-{message_id}",
        )
        self._tasks[message_id] = task
        task.add_done_callback(lambda finished: self._on_task_done(message_id, finished))
        return task

    async def drain(self, *, grace_seconds: float | None = None) -> None:
        """Wait for every currently scheduled in-process message delivery task to finish.

        When ``grace_seconds`` is set and expires before all tasks complete, remaining tasks are
        cancelled and given a short bounded cleanup window so process shutdown never hangs.

        :param grace_seconds: Optional maximum seconds to wait for in-flight tasks, or ``None`` to
            wait indefinitely.
        """
        if grace_seconds is None:
            while self._tasks:
                await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)
            return

        if grace_seconds <= 0:
            raise ValueError("grace_seconds must be positive or None")

        deadline = time.monotonic() + grace_seconds
        while self._tasks:
            remaining_seconds = deadline - time.monotonic()
            if remaining_seconds <= 0:
                break
            await asyncio.wait(list(self._tasks.values()), timeout=remaining_seconds)

        pending = [task for task in self._tasks.values() if not task.done()]
        if not pending:
            return

        logger.warning(
            "%d in-process message delivery task(s) did not finish within %.1fs during drain; cancelling",
            len(pending),
            grace_seconds,
        )
        for task in pending:
            task.cancel()
        await asyncio.wait(pending, timeout=min(grace_seconds, 2.0))

    def _on_task_done(self, message_id: int, task: asyncio.Task[None]) -> None:
        if self._tasks.get(message_id) is task:
            self._tasks.pop(message_id, None)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("Unhandled exception in delivery task for user message %s", message_id, exc_info=exc)


delivery_scheduler = MessageDeliveryScheduler()


@attrs.frozen
class DeliveryBudget:
    """Time budget ensuring a slow background provision never starts ``POST /runs`` past the waiting window.

    :param total: Overall waiting window after the user message was persisted.
    :param submit_reserve: Time reserved for the ``POST /runs`` handshake once provisioning finishes.
    """

    total: timedelta = DELIVERY_TIMEOUT
    submit_reserve: timedelta = DELIVERY_SUBMIT_BUDGET

    def remaining_before_submit(self, created_at: datetime, *, now: datetime | None = None) -> float:
        """Return seconds left before the deliverer must stop starting a new ``POST /runs``.

        :param created_at: Timestamp when the pending ``ConversationUserMessage`` was persisted.
        :param now: Optional reference timestamp; defaults to ``timezone.now()``.
        :return: Remaining seconds (non-positive once the submit budget is exhausted).
        """
        current = timezone.now() if now is None else now
        return (created_at + self.total - self.submit_reserve - current).total_seconds()
