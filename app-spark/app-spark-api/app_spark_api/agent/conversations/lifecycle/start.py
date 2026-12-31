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

"""Starting something on a conversation's Runtime: a turn, or the workspace application's preview.

Both bring the Runtime up if needed and resume it the same way before asking it for anything;
what they share is in :mod:`app_spark_api.agent.conversations.lifecycle.utils`. Interactive
turns and background user-message delivery share :class:`RuntimeTurnSubmitter` and
:func:`is_uncertain_submit_error`.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import attrs
from asgiref.sync import sync_to_async
from django.utils import timezone

from app_spark_api.agent.conversations.attachments import (
    acheck_run_attachments,
    ahas_uploaded_images,
    build_attachment_uri,
    is_image,
)
from app_spark_api.agent.conversations.delivery.state import (
    is_awaiting_initial_workspace_delivery,
    is_delivery_pending,
)
from app_spark_api.agent.conversations.exceptions import ConversationClosedError, ModelImageInputUnsupportedError
from app_spark_api.agent.conversations.lifecycle.utils import (
    CLOSED_MESSAGE,
    reject_if_closed_meanwhile,
    resume_if_cold,
)
from app_spark_api.agent.conversations.models import ConversationUserMessage
from app_spark_api.agent.conversations.services import open_client
from app_spark_api.agent.model_catalog.services import list_models, resolve_run_model_id
from app_spark_api.agent.runtime import AgentWorkspaceSavePendingError, PreviewStartOutcome
from app_spark_api.agent.runtime.entities import AttachmentInput
from app_spark_api.agent.runtime.exceptions import AgentBusyError, AgentRunSubmissionUncertainError

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime
    from uuid import UUID

    from app_spark_api.agent.conversations.models import Conversation, ConversationAttachment
    from app_spark_api.agent.model_catalog.services import ModelCatalog
    from app_spark_api.agent.runtime import (
        AgentRun,
        AgentRuntimeClient,
        AskUserResponseInput,
        RuntimeHealth,
    )
    from app_spark_api.infras.bk_access_token import UserCredential

logger = logging.getLogger(__name__)


def is_uncertain_submit_error(exc: BaseException) -> bool:
    """Return whether a submit error leaves it unknown whether the Runtime accepted ``POST /runs``.

    Only transport failures raised before response headers arrive produce
    :class:`~app_spark_api.agent.runtime.exceptions.AgentRunSubmissionUncertainError`. Once a
    non-200 refusal status line has been received, even a mid-body read error is a definite
    refusal and returns ``False``.

    :param exc: Exception raised while submitting a run to the Runtime.
    :return: ``True`` if the Runtime may already be executing the submitted ``run_id``.
    """
    return isinstance(exc, AgentRunSubmissionUncertainError)


@attrs.frozen
class RuntimeTurnSubmitter:
    """An opened, resumed Runtime bound to a conversation that can accept runs.

    Shared by interactive :func:`start_run` and background
    :class:`~app_spark_api.agent.conversations.delivery.deliverer.UserMessageDeliverer`
    so both paths reuse the same Runtime opening, context-version plumbing, attachment encoding,
    and refusal/acceptance logging.

    Example::

        submitter = await RuntimeTurnSubmitter.open(conversation, credential=credential)
        run = await submitter.submit_user_message(message, model_id=model_id)

    :param conversation: Conversation bound to the Runtime.
    :param client: Connected client pointing at the Runtime.
    :param health: Health snapshot returned immediately after opening/resuming the Runtime.
    :param submit_deadline: Optional cutoff after which provisioning must stop and no new
        ``POST /runs`` may be initiated. Once ``POST /runs`` starts before the deadline, it is
        governed by the client's own handshake timeout rather than cancelled mid-flight.
    """

    conversation: Conversation
    client: AgentRuntimeClient
    health: RuntimeHealth
    submit_deadline: datetime | None = None

    @classmethod
    async def open(
        cls,
        conversation: Conversation,
        *,
        credential: UserCredential | None = None,
        submit_deadline: datetime | None = None,
    ) -> RuntimeTurnSubmitter:
        """Bring the conversation's Runtime up, verify it stayed live, and resume if cold.

        :param conversation: Conversation whose Runtime should be opened and resumed.
        :param credential: Caller's BlueKing login.
        :param submit_deadline: Optional cutoff bounding Runtime provisioning and later submission.
        :return: A submitter ready to send runs against the resumed Runtime.
        :raises TimeoutError: If ``submit_deadline`` expires before the Runtime is ready.
        """
        if submit_deadline is None:
            client, health = await open_resumed_client(conversation, credential)
        else:
            remaining = (submit_deadline - timezone.now()).total_seconds()
            if remaining <= 0:
                raise TimeoutError(
                    f"Submit deadline expired before opening Runtime for conversation {conversation.id}"
                )
            async with asyncio.timeout(remaining):
                client, health = await open_resumed_client(conversation, credential)
        return cls(conversation=conversation, client=client, health=health, submit_deadline=submit_deadline)

    async def submit_user_message(
        self,
        message: ConversationUserMessage,
        *,
        model_id: str | None = None,
        run_attachments: Sequence[ConversationAttachment] = (),
        image_input: bool = True,
    ) -> AgentRun:
        """Submit an already-persisted user message to the Runtime without mutating DB rows.

        :param message: Persisted :class:`ConversationUserMessage` with a non-empty ``run_id``.
        :param model_id: Model ID to forward to the Runtime, or ``None`` for its default.
        :param run_attachments: Resolved attachment rows belonging to this turn.
        :param image_input: Whether the chosen model may receive historical or attached images.
        :return: The accepted run whose event stream is open.
        """
        if not message.run_id:
            raise ValueError(f"User message {message.pk} must have a run_id before submission")

        return await self._submit(
            label="run",
            content=message.content,
            run_id=message.run_id,
            model_id=model_id,
            # 只传引用不传字节，Agent 在这一轮开始前自己把文件下载进工作区。
            attachments=[
                AttachmentInput(
                    url=build_attachment_uri(attachment.id),
                    mime_type=attachment.mime_type,
                    is_image=is_image(attachment.mime_type),
                )
                for attachment in run_attachments
            ],
            image_input=image_input,
        )

    async def submit_ask_user_responses(
        self,
        *,
        run_id: str,
        ask_user_responses: Sequence[AskUserResponseInput],
        model_id: str | None = None,
        image_input: bool = True,
    ) -> AgentRun:
        """Resume a paused ``ask_user_question`` call without recording a user message row.

        :param run_id: Run identifier assigned to this resume turn.
        :param ask_user_responses: Structured answers for the paused question(s).
        :param model_id: Model ID to forward to the Runtime, or ``None`` for its default.
        :param image_input: Whether the chosen model may receive historical images.
        :return: The accepted run whose event stream is open.
        """
        # 回答提问恢复的是一次挂起的工具调用，不写入 ConversationUserMessage，避免历史出现空白用户输入。
        return await self._submit(
            label="ask_user resume run",
            run_id=run_id,
            model_id=model_id,
            image_input=image_input,
            ask_user_responses=ask_user_responses,
        )

    async def _submit(self, *, label: str, **kwargs: Any) -> AgentRun:
        # 最后一步检查截止时间，检查与 POST /runs 调用之间不再等待数据库或其他 I/O；
        # 过闸门后不再用外层 timeout 包住 start_run，避免强行取消导致接受状态不确定。
        if self.submit_deadline is not None and timezone.now() >= self.submit_deadline:
            raise TimeoutError(
                f"Submit deadline expired before starting {label} for conversation {self.conversation.id}"
            )
        try:
            run = await self.client.start_run(context_version=self.health.context_version, **kwargs)
        except AgentWorkspaceSavePendingError as exc:
            # 409 不会进 API 的异常日志，而页面上的文案是固定的，沙箱地址和 Runtime 的说明只在这里。
            logger.warning(
                "Conversation %s at %s refused the %s because the previous turn is not saved yet: %s",
                self.conversation.id,
                self.client.handle.base_url,
                label,
                exc,
            )
            raise

        logger.info(
            "Conversation %s accepted %s %s at %s",
            self.conversation.id,
            label,
            run.run_id,
            self.client.handle.base_url,
        )
        return run


async def start_run(
    conversation: Conversation,
    *,
    content: str = "",
    credential: UserCredential | None = None,
    model_id: str | None = None,
    attachment_ids: Sequence[UUID] = (),
    ask_user_responses: Sequence[AskUserResponseInput] = (),
) -> AgentRun:
    """Submit one turn or structured question answer and return its open event stream.

    The context version is read from ``/health`` immediately before the run rather than
    remembered between turns. Compaction can move it in the middle of a run, so a version
    carried over from the previous turn is not merely stale, it is wrong often enough to matter.

    :param conversation: Conversation the turn belongs to.
    :param content: The user's message; may be empty when answering questions or carrying attachments.
    :param credential: The caller's BlueKing login, passed to :func:`~app_spark_api.agent.conversations.services.open_client`.
    :param model_id: The model this turn asked for; None runs it on the Runtime's default.
    :param attachment_ids: Files sent with this turn, in the order the user attached them.
    :param ask_user_responses: Structured answers resuming paused `ask_user_question` call(s).
    :return: The accepted run, whose bytes are still to come.
    :raises ConversationClosedError: If the conversation has been closed.
    :raises ModelNotAvailableError: If the model list does not offer model_id.
    :raises APIError: ATTACHMENT_NOT_FOUND or ATTACHMENT_ALREADY_USED, see select_unsent.
    :raises ModelImageInputUnsupportedError: If the turn carries images its model cannot read.
    :raises AgentBusyError: If a run is already occupying the Runtime.
    :raises AgentAskUserConflictError: If no matching pending questions remain on the Runtime.
    :raises AgentAskUserValidationError: If the submitted answers fail Runtime validation.
    :raises AgentProvisionError: If no Runtime could be brought up.
    :raises ModelAccessConfigurationError: If the model source or its settings are invalid, or
        no model is left to run on.
    :raises ModelCredentialMissingError: If bkaidev needs the caller's login, to check
        model_id or to start a Runtime, and credential is None.
    :raises AccessTokenUnavailableError: If the caller's access_token could not be obtained.
    :raises BkAidevGatewayError: If the gateway could not give the model list.
    :raises AgentUnavailableError: If the Runtime cannot be reached or refuses the turn.
    """
    # 这道闸门是「结束会话」有意义的前提。没有它，结束一个会话只是杀掉了一个进程：下一轮对话
    # 会照常把 Runtime 重新拉起来，被回收的 workspace 也会被重新占上。
    if not conversation.is_live:
        raise ConversationClosedError(CLOSED_MESSAGE.format(id=conversation.id))

    # 后台消息还在启动 Runtime 准备发送时拒绝并发发起新轮次，防止第二条消息抢占同一工作区或打乱顺序。
    if await is_delivery_pending(conversation):
        raise AgentBusyError(f"Conversation {conversation.id} is still delivering a background message")

    # 附件归属、模型可用性和模型能力都在拉起沙箱、写入用户消息之前查：这一轮本来就不会发生，
    # 不该为它付启动成本，也不该在历史里留一条没有回答的输入。绑定时还会在锁下复查一次归属。
    run_attachments = () if ask_user_responses else await acheck_run_attachments(conversation, attachment_ids)
    sends_images = any(is_image(attachment.mime_type) for attachment in run_attachments)

    # Runtime 会把最近几轮的历史图片也发给模型，所以本轮没带图（含回答提问恢复）也要看模型能不能读图：
    # 上一轮在多模态模型上发了图、这一轮换成纯文本模型时，图片不能跟着发过去。
    may_send_images = sends_images or await ahas_uploaded_images(conversation)

    # 两项检查都要模型列表时只取一次，两项看的是同一份。会话里从没有图、又没选模型时不必查。
    catalog = await list_models(credential) if model_id is not None or may_send_images else None
    forwarded_model_id = await resolve_run_model_id(model_id, credential, catalog=catalog)
    image_input = _check_image_input(catalog, model_id, sends_images=sends_images, may_send_images=may_send_images)

    submitter = await RuntimeTurnSubmitter.open(conversation, credential=credential)
    run_id = str(uuid4())

    if ask_user_responses:
        return await submitter.submit_ask_user_responses(
            run_id=run_id,
            ask_user_responses=ask_user_responses,
            model_id=forwarded_model_id,
            image_input=image_input,
        )

    # run_id 在请求 Runtime 之前就随消息落库。Runtime 一接受，/health 就会报出这个 run_id，前端随即可以
    # 拿它来停；要是等 Runtime 应答后再补写，这中间 stop_run 的归属校验会把一个真实的 run 当成不存在。
    # 落库在前，也就不会因为浏览器断开或任务取消而丢掉用户输入与 run 的关联。
    message = await sync_to_async(ConversationUserMessage.objects.create_for_conversation)(
        conversation, content=content, run_id=run_id, attachment_ids=attachment_ids
    )
    try:
        return await submitter.submit_user_message(
            message,
            model_id=forwarded_model_id,
            run_attachments=run_attachments,
            image_input=image_input,
        )
    except BaseException as exc:
        if not is_uncertain_submit_error(exc):
            # Runtime 明确拒绝的普通请求不应留在历史里；输入必须先于调用创建，才不会把本轮新事件算入游标。
            await message.adelete()
        raise


async def start_preview(
    conversation: Conversation, *, credential: UserCredential | None = None
) -> PreviewStartOutcome:
    """Bring the conversation's Runtime up if needed, and ask it to start the workspace application.

    The one read-side action that does provision a Runtime. Reading a conversation stays free;
    this is for a client that has decided the user is about to look at the preview -- typically
    on entering a Project whose code was written in an earlier session, when no turn is coming
    that would make the model launch it. The web client calls it on entering any live
    conversation, so that cost is paid for browsing too; see the preview section of docs/misc.md.

    The Runtime is resumed the way a turn resumes it, files and context both, before the start
    is asked for: the application is started from whatever is on disk, and a Runtime warmed here
    is one the user's next message does not have to wait for. Returns once the start is under
    way; installing a freshly restored project's dependencies can take minutes, and
    ``dev_server_status`` on :func:`~app_spark_api.agent.conversations.services.get_state` or the preview is what follows it.

    Example::

        outcome = await start_preview(conversation, credential=get_user_credential(request))
        # then poll services.get_dev_server_status(conversation) until it reads "ready"

    :param conversation: Conversation whose application is to be previewed.
    :param credential: The caller's BlueKing login, passed to :func:`~app_spark_api.agent.conversations.services.open_client`.
    :return: Whether a start is under way, or the workspace has no project to start yet.
    :raises ConversationClosedError: If the conversation has been closed.
    :raises AgentPreviewPortTakenError: If a process the Runtime did not start holds the port.
    :raises AgentUnavailableError: If the Runtime cannot be reached, or its files cannot be restored.
    :raises AgentProvisionError: Along with everything else :func:`~app_spark_api.agent.conversations.services.open_client` raises.
    """
    # 和 start_run 同一道闸门：已结束的会话交还了 workspace，看预览也不能把它重新占上。
    if not conversation.is_live:
        raise ConversationClosedError(CLOSED_MESSAGE.format(id=conversation.id))

    # 仅在新建项目尚无任何代码检查点、本会话尚无运行事件、且首条后台消息仍在发送中时直接返回
    # no_project：此时工作区必然为空，跳过启动可避免与后台首轮拉起沙箱并发抢占（AGENT_WORKSPACE_BUSY）。
    # 已有代码或历史轮次的项目即便存在其他后台投递任务，也不应被误判为 no_project。
    if await is_awaiting_initial_workspace_delivery(conversation):
        return PreviewStartOutcome.NO_PROJECT

    client, _health = await open_resumed_client(conversation, credential)

    outcome = await client.start_preview()
    logger.info("Conversation %s asked its Agent Runtime to start the preview: %s", conversation.id, outcome)
    return outcome


async def acheck_image_input_for_model(model_id: str | None, *, credential: UserCredential | None) -> None:
    """校验指定模型是否允许接收图片附件；不支持时抛出 ModelImageInputUnsupportedError。"""
    catalog = await list_models(credential)
    _check_image_input(catalog, model_id, sends_images=True, may_send_images=True)


def _check_image_input(
    catalog: ModelCatalog | None, model_id: str | None, *, sends_images: bool, may_send_images: bool
) -> bool:
    """Return whether this turn's model may be handed the conversation's images.

    :param catalog: The model list; None only when may_send_images is false.
    :param model_id: The model the turn asked for; None means the catalog's default model.
    :param sends_images: Whether this turn itself carries images.
    :param may_send_images: Whether this turn or an earlier one carries images.
    :return: False when the model cannot read images, so the Runtime sends none of them.
    :raises ModelImageInputUnsupportedError: If this turn carries images its model cannot read.
    """
    # 会话里没有图会被发给模型，模型能不能看图无关紧要；请求体也就不必带上这一项。
    if catalog is None or not may_send_images:
        return True

    # 不选模型时按列表的默认模型判断：沙箱的 MODEL_ID 由 resolve_model_access 取同一个默认模型，
    # 改了一边就要同步改另一边。
    effective_model_id = model_id or catalog.default_model_id

    # 列表里找不到也按不支持处理：说不清能不能看图的模型，宁可不发图，也不让模型调用因此失败。
    option = next((model for model in catalog.models if model.id == effective_model_id), None)
    supports_vision = option is not None and option.supports_vision

    # 本轮自己带的图被拒绝而不是换成占位：用户会拿到一个无视了图片的回答，却不知道为什么。
    if sends_images and not supports_vision:
        raise ModelImageInputUnsupportedError(f"Model {effective_model_id!r} does not support image input")

    return supports_vision


async def open_resumed_client(
    conversation: Conversation,
    credential: UserCredential | None,
) -> tuple[AgentRuntimeClient, RuntimeHealth]:
    """Bring the conversation's Runtime up and resume it if cold.

    :param conversation: Conversation whose Runtime should be opened and resumed.
    :param credential: Caller's BlueKing login.
    :return: The client, and the health to work against once any resume is done.
    """
    client = await open_client(conversation, credential=credential)

    # 先回库确认会话还活着，再读 client。open_client 要花好几秒，这中间会话可能已被关掉；
    # 确认没过会收掉刚拉起来的 Runtime 并返回 409。先碰 client.handle 会把这次拒绝变成 500。
    await reject_if_closed_meanwhile(conversation)

    logger.info(
        "Conversation %s is using the Agent Runtime at %s",
        conversation.id,
        client.handle.base_url,
    )
    health = await resume_if_cold(conversation, client, await client.health())
    logger.info(
        "Conversation %s runtime health at %s: model_ready=%s model=%s context_version=%s "
        "dev_server_status=%s running=%s",
        conversation.id,
        client.handle.base_url,
        health.model_ready,
        health.model,
        health.context_version,
        health.dev_server_status,
        health.running,
    )
    return client, health
