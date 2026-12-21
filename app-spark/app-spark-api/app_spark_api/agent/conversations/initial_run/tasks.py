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

"""Background tasks for starting a prompt-created conversation's initial turn.

Dispatch adapts to the active Runtime provider:

* Database-backed sandbox providers (e.g. ``E2BProvider``) share Runtime handles across processes,
  so the task is queued onto Celery (the same worker that runs automatic project naming).
* Process-local providers (``LocalProcessProvider``) hold child-process handles in process memory
  only, so dispatching to a separate Celery worker would leave the API server unable to see, stream,
  or stop the spawned Runtime; those run as tracked ``asyncio`` tasks on the API event loop.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
from functools import partial
from typing import TYPE_CHECKING
from uuid import UUID

from asgiref.sync import async_to_sync, sync_to_async
from celery import shared_task

from app_spark_api.agent.conversations.initial_run.constants import INITIAL_RUN_START_FAILED_MESSAGE
from app_spark_api.agent.conversations.initial_run.runner import execute_initial_run
from app_spark_api.agent.conversations.initial_run.state import InitialRunStateController
from app_spark_api.agent.conversations.models import ConversationInitialRun
from app_spark_api.agent.model_catalog.services import resolve_model_access
from app_spark_api.agent.runtime.constants import ModelSource
from app_spark_api.agent.runtime.entities import BkAidevModelAccess
from app_spark_api.agent.runtime.exceptions import ModelAccessConfigurationError, ModelCredentialMissingError
from app_spark_api.agent.runtime.factory import get_agent_runtime_provider
from app_spark_api.agent.runtime.model_access import build_bkaidev_llm_base_url, get_model_source

if TYPE_CHECKING:
    from app_spark_api.agent.conversations.models import Conversation
    from app_spark_api.agent.runtime import ModelAccess, ModelAccessResolver
    from app_spark_api.infras.bk_access_token import UserCredential

logger = logging.getLogger(__name__)

# Hold strong references to in-process background tasks so the GC cannot drop one mid-provision.
_local_tasks: set[asyncio.Task[None]] = set()


async def start_initial_run(
    conversation: Conversation,
    *,
    prompt: str,
    model_id: str | None = None,
    credential: UserCredential | None = None,
) -> None:
    """Record and schedule the background initial turn for a prompt-created conversation.

    Persists a pending :class:`ConversationInitialRun` first so entering the project immediately
    sees the prompt and waiting state, then extracts any user-scoped model token and dispatches
    execution. Any preparation or enqueue failure marks the record ``failed`` without raising, so
    a created project is never rolled back or lost.

    Example::

        created = await creation.PromptProjectCreator(...).create()
        await initial_run_tasks.start_initial_run(
            created.conversation,
            prompt=payload.content,
            model_id=forwarded_model_id,
            credential=get_user_credential(request),
        )

    :param conversation: Newly created first conversation of the project.
    :param prompt: The user's initial prompt text.
    :param model_id: Validated model ID to forward to the Runtime, or ``None`` for the default.
    :param credential: Caller's BlueKing login; used under ``bkaidev`` to exchange an access token.
    """
    dispatched = False
    try:
        await ConversationInitialRun.objects.aget_or_create(
            conversation_id=conversation.id,
            defaults={
                "prompt": prompt,
                "model_id": model_id,
                "tenant_id": conversation.tenant_id,
            },
        )
        access_token, tenant_id, default_model_id = await _prepare_bkaidev_task_args(credential)
        provider = get_agent_runtime_provider()
        # 有意按 provider 能力分流，而不是把 LocalProcessProvider 改造成跨进程持久化（文件/DB）：
        # LocalProcessProvider 仅用于本地开发与测试，刻意保持纯内存句柄 + atexit 自动清理；
        # 若跨进程由 Celery 拉起本地子进程，必须引入脱离父进程、PID 判活/防僵尸、跨进程锁与孤儿清理，
        # 且会让本地最小开发环境强依赖 RabbitMQ + Celery worker，投入与收益不成正比。
        if provider.supports_cross_process_runtimes:
            # Celery 的投递是同步网络操作，在事件循环里直接调用会占住 worker。
            # TODO: access_token 是用户登录态凭据，现在明文随任务参数进了 broker 和监控面板。有了缓存后改成
            # 加密写入带 TTL 的缓存，任务只传引用、用完即删（与 core.projects.tasks.start_int_renaming 同）。
            await sync_to_async(start_initial_run_task.apply_async, thread_sensitive=False)(
                args=(str(conversation.id),),
                kwargs={
                    "access_token": access_token,
                    "tenant_id": tenant_id,
                    "default_model_id": default_model_id,
                },
            )
        else:
            schedule_local_initial_run(
                str(conversation.id),
                access_token=access_token,
                tenant_id=tenant_id,
                default_model_id=default_model_id,
            )
        dispatched = True
    except asyncio.CancelledError:
        # 例如 @uninterruptible 宽限期到期取消时，未成功入队的记录必须立即标为失败，避免滞留 PENDING 6 分钟。
        if not dispatched:
            logger.warning("Scheduling initial run for conversation %s was cancelled before dispatch", conversation.id)
            await _record_failure(conversation.id, INITIAL_RUN_START_FAILED_MESSAGE)
        raise
    except Exception:
        logger.exception("Scheduling initial run for conversation %s failed", conversation.id)
        await _record_failure(conversation.id, INITIAL_RUN_START_FAILED_MESSAGE)


def schedule_local_initial_run(
    conversation_id: str,
    *,
    access_token: str | None = None,
    tenant_id: str | None = None,
    default_model_id: str | None = None,
) -> asyncio.Task[None]:
    """Schedule an in-process initial-run task for process-local Runtime providers."""
    # 用全新 contextvars.Context() 与发起本次请求的 asgiref ThreadSensitiveContext 彻底隔离：
    # 继承请求上下文会让后台协程绑在即将退出的 CurrentThreadExecutor 上，请求一返回，后续 ORM
    # 调用（sync_to_async）就会报 "CurrentThreadExecutor already quit or is broken"。
    task = asyncio.create_task(
        arun_initial_run(
            conversation_id,
            access_token=access_token,
            tenant_id=tenant_id,
            default_model_id=default_model_id,
        ),
        name=f"initial-run-{conversation_id}",
        context=contextvars.Context(),
    )
    _local_tasks.add(task)
    task.add_done_callback(_local_tasks.discard)
    return task


async def drain_local_initial_runs() -> None:
    """Wait for every currently scheduled local initial-run task to finish."""
    if not _local_tasks:
        return
    await asyncio.gather(*list(_local_tasks), return_exceptions=True)


@shared_task(
    name="conversations.start_initial_run",
    acks_late=True,
    reject_on_worker_lost=True,
    ignore_result=True,
)
def start_initial_run_task(
    conversation_id: str,
    *,
    access_token: str | None = None,
    tenant_id: str | None = None,
    default_model_id: str | None = None,
) -> None:
    """Celery worker entry point for starting a prompt-created conversation's initial turn."""
    async_to_sync(arun_initial_run)(
        conversation_id,
        access_token=access_token,
        tenant_id=tenant_id,
        default_model_id=default_model_id,
    )


async def arun_initial_run(
    conversation_id: str,
    *,
    access_token: str | None = None,
    tenant_id: str | None = None,
    default_model_id: str | None = None,
) -> None:
    """Rebuild model access from serializable task arguments and execute the initial turn."""
    parsed_id = UUID(conversation_id)
    try:
        model_access = _build_worker_model_access_resolver(
            access_token=access_token,
            tenant_id=tenant_id,
            default_model_id=default_model_id,
        )
    except Exception:
        logger.exception("Building model access for initial run of conversation %s failed", conversation_id)
        await _record_failure(parsed_id, INITIAL_RUN_START_FAILED_MESSAGE)
        return

    await execute_initial_run(parsed_id, model_access=model_access)


async def _prepare_bkaidev_task_args(
    credential: UserCredential | None,
) -> tuple[str | None, str | None, str | None]:
    """Resolve user-scoped bkaidev token and default model while the HTTP login is available.

    与 ``core.projects.tasks.start_int_renaming`` 同理：Celery worker 没有 HTTP 登录态，只能在请求期
    先换好用户态凭据再以可序列化参数传入。不同之处在于 Agent Runtime 的默认模型由网关目录动态算出，
    因此这里一并取出 ``default_model_id``。
    """
    if get_model_source() != ModelSource.BKAIDEV:
        return None, None, None

    access = await resolve_model_access(credential)
    if not isinstance(access, BkAidevModelAccess):
        raise ModelAccessConfigurationError("Expected BkAidevModelAccess for bkaidev model source")
    return access.access_token, access.tenant_id, access.model_id


def _build_worker_model_access_resolver(
    *,
    access_token: str | None,
    tenant_id: str | None,
    default_model_id: str | None,
) -> ModelAccessResolver:
    """Build the ``ModelAccessResolver`` handed to ``open_client`` inside a background task.

    对应 ``core.projects.tasks`` 里在 worker 端调用的 ``build_llm_client``：把任务参数还原成下游契约。
    ``AgentRuntimeProvider.ensure`` 接收延迟求值的 ``ModelAccessResolver`` 回调（以便普通请求复用已有
    Runtime 时免去换票），因此在 worker 里将已换好的凭据包装成直接返回该 ``BkAidevModelAccess`` 的回调。
    """
    if get_model_source() == ModelSource.DIRECT:
        return partial(resolve_model_access, None)

    if not access_token or not default_model_id:
        raise ModelCredentialMissingError("Background initial run is missing bkaidev model access arguments")

    access = BkAidevModelAccess(
        base_url=build_bkaidev_llm_base_url(),
        access_token=access_token,
        model_id=default_model_id,
        tenant_id=tenant_id or "",
    )

    async def _resolve() -> ModelAccess:
        return access

    return _resolve


async def _record_failure(conversation_id: UUID, message: str) -> None:
    """Best-effort failure recording when scheduling or worker setup itself raises."""
    try:
        await InitialRunStateController(conversation_id).fail(message)
    except Exception:
        logger.exception("Recording initial-run failure for conversation %s failed", conversation_id)
