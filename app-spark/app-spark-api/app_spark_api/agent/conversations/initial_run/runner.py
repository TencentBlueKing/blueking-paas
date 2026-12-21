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

"""Execute a conversation's background initial-prompt run once its task is claimed.

Queueing, credential extraction, and provider-aware dispatch live in
:mod:`app_spark_api.agent.conversations.initial_run.tasks`; this module only runs the turn once
invoked so it can be tested directly without a broker.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING
from uuid import uuid4

from django.utils import timezone

from app_spark_api.agent.conversations.exceptions import ConversationClosedError
from app_spark_api.agent.conversations.initial_run.constants import (
    INITIAL_RUN_START_FAILED_MESSAGE,
    INITIAL_RUN_TIMED_OUT_MESSAGE,
    INITIAL_RUN_TIMEOUT,
)
from app_spark_api.agent.conversations.initial_run.state import InitialRunStateController
from app_spark_api.agent.conversations.lifecycle.start import open_resumed_client, submit_user_turn
from app_spark_api.agent.conversations.models import ConversationUiEvent
from app_spark_api.agent.runtime import (
    AgentBusyError,
    AgentRuntimeError,
    AgentWorkspaceBusyError,
    ModelAccessConfigurationError,
    ModelCredentialMissingError,
    ModelNotAvailableError,
)
from app_spark_api.agent.runtime.exceptions import AgentRunStartTimeout, AgentUnavailableError
from app_spark_api.infras.bk_access_token import AccessTokenError
from app_spark_api.infras.bkaidev import BkAidevGatewayError
from app_spark_api.repository.git.exceptions import GitRepositoryNotReadyError
from app_spark_api.utils.api_errors.error_codes import error_codes

if TYPE_CHECKING:
    from uuid import UUID

    from app_spark_api.agent.conversations.models import ConversationInitialRun
    from app_spark_api.agent.runtime import AgentRuntimeClient, ModelAccessResolver

logger = logging.getLogger(__name__)

_SAFE_ERROR_CODES = (
    (ConversationClosedError, error_codes.CONVERSATION_CLOSED),
    (GitRepositoryNotReadyError, error_codes.GIT_REPOSITORY_NOT_READY),
    (AgentBusyError, error_codes.AGENT_BUSY),
    (AgentWorkspaceBusyError, error_codes.AGENT_WORKSPACE_BUSY),
    (ModelAccessConfigurationError, error_codes.MODEL_ACCESS_CONFIGURATION_ERROR),
    (ModelCredentialMissingError, error_codes.MODEL_CREDENTIAL_MISSING),
    (ModelNotAvailableError, error_codes.MODEL_NOT_AVAILABLE),
    (AccessTokenError, error_codes.MODEL_ACCESS_TOKEN_UNAVAILABLE),
    (BkAidevGatewayError, error_codes.MODEL_CATALOG_UNAVAILABLE),
    (AgentRuntimeError, error_codes.AGENT_UNAVAILABLE),
)


async def execute_initial_run(
    conversation_id: UUID,
    *,
    model_access: ModelAccessResolver | None = None,
) -> None:
    """Provision the Runtime and launch the conversation's initial turn, then detach immediately.

    Once ``POST /runs`` returns HTTP 200, the Agent Runtime owns the turn as a detached task and
    streams/replicates it independently; this function closes the HTTP stream right away so the
    worker is not occupied for the duration of the model run.

    Duplicate deliveries are absorbed by an atomic :meth:`InitialRunStateController.claim` update.

    :param conversation_id: Conversation whose ``ConversationInitialRun`` record should be started.
    :param model_access: Pre-built model access resolver for the Runtime.
    """
    controller = InitialRunStateController(conversation_id)
    record = await _claim_runnable_record(controller)
    if record is None:
        return

    await _run_claimed_initial_turn(controller, record, model_access=model_access)


async def _claim_runnable_record(controller: InitialRunStateController) -> ConversationInitialRun | None:
    """Load and atomically claim an initial-run record if it is still eligible to execute."""
    record = await controller.get(expire=True, fail_if_inactive=True)
    if record is None:
        logger.warning("Conversation %s has no initial-run record, skipping", controller.conversation_id)
        return None
    if record.is_finished:
        return None

    run_id = str(uuid4())
    if not await controller.claim(run_id):
        logger.info(
            "Initial run for conversation %s was already claimed, skipping duplicate execution",
            controller.conversation_id,
        )
        return None

    record.run_id = run_id
    return record


async def _run_claimed_initial_turn(
    controller: InitialRunStateController,
    record: ConversationInitialRun,
    *,
    model_access: ModelAccessResolver | None,
) -> None:
    """Execute a claimed initial run within its remaining timeout and record the outcome."""
    conversation = record.conversation
    conversation_id = conversation.id
    assert record.run_id is not None  # Reserved atomically by claim().
    remaining = _remaining_timeout_seconds(record)
    if remaining <= 0:
        logger.warning("Initial run for conversation %s timed out before starting", conversation_id)
        await controller.fail(INITIAL_RUN_TIMED_OUT_MESSAGE)
        return

    try:
        async with asyncio.timeout(remaining):
            client, health = await open_resumed_client(conversation, credential=None, model_access=model_access)
        # 沙箱准备可能耗时较长；提交前再复核一次资格（含超时推进与会话存活），避免任务已终结后仍向 Runtime 补发旧首轮。
        if not await _is_still_pending(controller):
            logger.info(
                "Initial run for conversation %s already reached a terminal state before submit, skipping",
                conversation_id,
            )
            return
        # submit_user_turn 不再套用剩余的 INITIAL_RUN_TIMEOUT，由 AgentRuntimeClient 自身的短连接/响应头
        # 超时控制；避免刚好卡在截止边界取消 POST /runs 时，Runtime 已接受执行而本地误删 ConversationUserMessage。
        run = await submit_user_turn(
            conversation,
            client,
            content=record.prompt,
            run_id=record.run_id,
            context_version=health.context_version,
            model_id=record.model_id,
        )
    except AgentRunStartTimeout:
        # 未接回流也可能是这一轮已经跑完。只有 Runtime 或回写事件能证明已接受，预写输入不算。
        if await _was_accepted(client, conversation_id, record.run_id):
            await controller.complete(record.run_id)
        else:
            await controller.fail(INITIAL_RUN_TIMED_OUT_MESSAGE)
        return
    except TimeoutError:
        logger.warning("Starting initial run for conversation %s timed out", conversation_id)
        await controller.fail(INITIAL_RUN_TIMED_OUT_MESSAGE)
        return
    except Exception as exc:
        logger.exception("Starting initial run for conversation %s failed", conversation_id)
        await controller.fail(_safe_error_message(exc))
        return

    # Runtime 接受后已启动独立的后台任务驱动本轮并缓冲全部事件；先记录完成再尽力关闭连接，
    # 避免关闭 SSE 响应时的瞬态错误把已经开始执行的这一轮误标为失败。
    # 前端随后通过 GET .../runs/{run_id}/stream/ 附着并从首条事件开始实时读取。
    try:
        completed = await controller.complete(run.run_id)
    finally:
        try:
            await run.aclose()
        except Exception:
            logger.warning(
                "Closing detached stream for initial run %s of conversation %s failed",
                run.run_id,
                conversation_id,
                exc_info=True,
            )
    if completed:
        logger.info("Initial run %s for conversation %s started in background", run.run_id, conversation_id)
    else:
        logger.warning(
            "Initial run %s for conversation %s was accepted by Runtime, "
            "but its initial-run record had already reached a terminal state",
            run.run_id,
            conversation_id,
        )


async def _was_accepted(client: AgentRuntimeClient, conversation_id: UUID, run_id: str) -> bool:
    """Check the exact run, including one that finished before we could reattach."""
    try:
        if (await client.health()).run_id == run_id:
            return True
    except AgentUnavailableError:
        logger.warning("Could not verify initial run %s on its Runtime", run_id)
    return await ConversationUiEvent.objects.filter(conversation_id=conversation_id, run_id=run_id).aexists()


async def _is_still_pending(controller: InitialRunStateController) -> bool:
    """Re-check from the database that the initial-run record is still pending on a live conversation."""
    latest = await controller.get(expire=True, fail_if_inactive=True)
    return latest is not None and not latest.is_finished


def _remaining_timeout_seconds(record: ConversationInitialRun) -> float:
    """Return how many seconds remain before ``record`` exceeds ``INITIAL_RUN_TIMEOUT``."""
    return (record.created_at + INITIAL_RUN_TIMEOUT - timezone.now()).total_seconds()


def _safe_error_message(exc: Exception) -> str:
    """Translate an exception into a user-safe message without leaking internal URLs or credentials."""
    for exc_type, code in _SAFE_ERROR_CODES:
        if isinstance(exc, exc_type):
            return str(code.message)
    return INITIAL_RUN_START_FAILED_MESSAGE
