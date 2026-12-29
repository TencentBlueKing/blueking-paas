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

"""The endpoints an Agent Runtime writes its state back through, and asks for project resources by.

Not part of the user-facing API and not authenticated as a user: the caller is a process this
service started itself, and it proves that with the token it was handed at spawn time. The
token names one conversation and every operation checks it against the one in the path, so a
Runtime cannot write into a conversation that is not its own even if it learns the address.
"""

from __future__ import annotations

import json
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, Literal

# django-ninja resolves an operation's annotations at runtime to build its request parsers, so
# a type used in a path parameter cannot live in the TYPE_CHECKING block below.
from uuid import UUID  # noqa: TC003

from django.http import HttpResponse
from ninja import Field, Path, Router, Schema

from app_spark_api.addons.constants import AddonKind
from app_spark_api.addons.services import aensure_addon, aget_preview_addon_env
from app_spark_api.agent.conversations import attachments, checkpoints, state
from app_spark_api.agent.conversations.attachment_storage import AGENT_CONTENT_PATH
from app_spark_api.agent.conversations.models import Conversation
from app_spark_api.agent.conversations.tokens import (
    InvalidStateToken,
    StateTokenClaims,
    read_state_token,
)
from app_spark_api.agent.runtime.factory import get_agent_runtime_provider
from app_spark_api.agent.runtime.lifetime import extend_lifetime_quietly
from app_spark_api.core.projects.models import Project
from app_spark_api.entities import ERROR_RESPONSES
from app_spark_api.utils.api_errors.error_codes import error_codes
from app_spark_api.utils.api_errors.translator import ErrorTranslator
from app_spark_api.utils.urls import reverse_public

if TYPE_CHECKING:
    from django.http import HttpRequest

# Same reason `PROJECT_ID` exists in the user-facing router: django-ninja classifies a
# parameter it cannot find in the operation's own path as a query parameter.
CONVERSATION_ID = Path(..., description="会话 ID，必须与 token 指向的会话一致")

BEARER_PREFIX = "Bearer "

# Paths relative to the conversation root handed to the Runtime.
MESSAGES_PATH = "state/messages"
UI_EVENTS_PATH = "state/ui-events"
CONTEXT_PATH = "state/context"
CHECKPOINT_PATH = "state/checkpoint"
ATTACHMENTS_PATH = "state/attachments"
ADDONS_PATH = "addons"

APPEND_MESSAGES_URL_NAME = "internal-append-messages"


async def runtime_token_required(request: HttpRequest) -> StateTokenClaims | None:
    """Authenticate a Runtime and hand the operation what its token claims.

    Returns the claims rather than resolving the row here, so the operation can compare them
    against its own path parameter. Reading the path from inside an auth callable would mean
    reaching into the URL resolver, which is both fragile and easy to get subtly wrong -- and
    getting it wrong here means one conversation writing into another.

    :param request: Request being authenticated.
    :return: The verified claims, or ``None`` to make django-ninja answer 401.
    """
    header = request.headers.get("Authorization", "")
    if not header.startswith(BEARER_PREFIX):
        return None
    try:
        return read_state_token(header.removeprefix(BEARER_PREFIX))
    except InvalidStateToken:
        return None


router = Router(tags=["internal"], auth=runtime_token_required)

# Runtime 回写路径上 ConversationStateError 表示对方推了非法状态（422），与用户读路径的 500 区分开；
# 只局部翻译这一类，其他领域/基础设施异常继续冒泡到全局处理器并记录 5xx 日志。
_STATE_WRITE_ERRORS = ErrorTranslator({state.ConversationStateError: error_codes.INVALID_CONVERSATION_STATE})


def control_plane_path(conversation_id: UUID) -> str:
    """Return the conversation root shared by the Runtime's state and add-on endpoints.

    Derived from a real route rather than assembled from a literal, so remounting this API
    somewhere else cannot quietly point a Runtime at nothing. The root itself has no route --
    it is a prefix, not an endpoint -- so reverse the messages route and strip its relative path.

    The path is the public route, including FORCE_SCRIPT_NAME when the service is published
    under a sub-path. Whether that prefix should be kept is the provider's decision: a local
    process talks to uvicorn on loopback and must strip it; a remote sandbox that comes in
    through Ingress must keep it.

    :param conversation_id: Conversation the Runtime will be serving.
    :return: An absolute path, ending in a slash so the Runtime's own relative channel names
        resolve underneath it rather than replacing its last segment.
    """
    url = reverse_public(
        f"api:{APPEND_MESSAGES_URL_NAME}",
        kwargs={"conversation_id": conversation_id},
    )
    return url.removesuffix(MESSAGES_PATH)


class ChannelRecord(Schema):
    """One append-only channel entry, exactly as the Runtime recorded it.

    The body is under whichever of ``message`` / ``event`` the channel uses, so both are
    optional here and the one that matters is picked per endpoint.
    """

    seq: int = Field(gt=0, description="会话内序号")
    run_id: str = Field(min_length=1, max_length=64, description="产生这条记录的 run")
    timestamp: str = Field(min_length=1, description="Runtime 侧记录时间，ISO-8601")
    message: Any = Field(default=None, description="原始模型消息，仅 messages 频道使用")
    event: Any = Field(default=None, description="AG-UI 事件，仅 ui-events 频道使用")


class AppendRequest(Schema):
    """One pushed batch. Entries must be in sequence order and contiguous."""

    records: list[ChannelRecord] = Field(description="要追加的记录")


class AppendResponse(Schema):
    """Where the channel stands now.

    Lower than the batch's own last entry when the batch was refused for leaving a gap, which
    is the Runtime's cue to rewind and re-send.
    """

    last_seq: int = Field(description="本频道当前已存到的最后一个游标")


class ContextResponse(Schema):
    """Which context version is now archived."""

    context_version: int = Field(description="已归档的上下文版本")


class CheckpointRequest(Schema):
    """一个已经到达远端的提交，以及做这次提交时会话所在的位置。"""

    commit: str = Field(min_length=7, max_length=64, description="已推送的提交 SHA")
    tag: str = Field(min_length=1, max_length=255, description="钉住该提交的远端 tag")
    run_id: str = Field(min_length=1, max_length=64, description="产生这次提交的 run")
    context_version: int = Field(ge=0, description="做这次提交时的上下文版本，只作记录")
    completed: bool = Field(description="该 run 是否完整结束并提交了最终上下文")
    summary_status: Literal["generating", "unavailable"] = Field(
        default="unavailable", description="登记时的摘要状态，开始生成时为 generating"
    )


class CheckpointSummaryRequest(Schema):
    """一个已登记版本的摘要结果。"""

    commit: str = Field(min_length=7, max_length=64, description="产生该版本的提交 SHA")
    summary: str | None = Field(
        min_length=1, max_length=120, description="按当轮用户输入的主要语言生成的中英文版本摘要，生成失败时为 null"
    )


class CheckpointResponse(Schema):
    """检查点已登记。"""


class AddonResponse(Schema):
    """增强服务的连接信息。"""

    kind: AddonKind = Field(description="服务类型")
    env: dict[str, str] = Field(description="连接用的环境变量，键名与正式环境注入应用的一致，如 MYSQL_HOST；含密码")


class AgentAttachmentSourceResponse(Schema):
    """Runtime 取一个附件的来源。"""

    url: str = Field(description="绝对地址，或相对于 Runtime 会话根地址的路径")
    authenticated: bool = Field(description="是否要带 Runtime token；预签名地址自带授权，不能带")


class AgentAttachmentResponse(Schema):
    """会话里的一个附件，以及 Runtime 从哪取它。"""

    filename: str = Field(description="上传时的文件名")
    mime_type: str = Field(description="识别出的文件类型")
    size: int = Field(description="字节数")
    source: AgentAttachmentSourceResponse


@router.post(
    f"{{conversation_id}}/{MESSAGES_PATH}",
    response={**ERROR_RESPONSES, HTTPStatus.OK: AppendResponse},
    url_name=APPEND_MESSAGES_URL_NAME,
    summary="回写原始对话记录",
)
async def append_messages(
    request: HttpRequest,
    payload: AppendRequest,
    conversation_id: UUID = CONVERSATION_ID,
):
    return await _append(request, conversation_id, "message", payload)


@router.post(
    f"{{conversation_id}}/{UI_EVENTS_PATH}",
    response={**ERROR_RESPONSES, HTTPStatus.OK: AppendResponse},
    url_name="internal-append-ui-events",
    summary="回写 AG-UI 事件历史",
)
async def append_ui_events(
    request: HttpRequest,
    payload: AppendRequest,
    conversation_id: UUID = CONVERSATION_ID,
):
    response = await _append(request, conversation_id, "ui_event", payload)
    if any(_ends_a_run(record.event) for record in payload.records):
        # A turn does not end with the client's stream any more, so the renewal the stream makes on
        # its way out can come long before the turn is over -- or never, for a turn nobody was
        # following. The turn's last event reaching this service is the one moment always seen.
        await extend_lifetime_quietly(get_agent_runtime_provider(), conversation_id)
    return response


@router.put(
    f"{{conversation_id}}/{CONTEXT_PATH}",
    response={**ERROR_RESPONSES, HTTPStatus.OK: ContextResponse},
    url_name="internal-put-context",
    summary="回写会话上下文文档",
)
async def put_context(
    request: HttpRequest,
    conversation_id: UUID = CONVERSATION_ID,
):
    """把 Runtime 当前的可信上下文归档下来，也就是把冷启动唯一的依据存好。

    请求体是 Runtime 的 ``GET /context`` 原样吐出的那份文档，所以这里不用 ninja 的 Schema
    解析——本服务不需要认识上下文的内部结构，多做一次校验只会在 Runtime 的 schema 演进时变成
    一道必须同步修改的枷锁。
    """
    await _authorized_conversation(request, conversation_id)
    with _STATE_WRITE_ERRORS.translate():
        document = _json_object(await _read_json(request))
        version = await state.asave_context(conversation_id, document)
    return ContextResponse(context_version=version)


@router.put(
    f"{{conversation_id}}/{CHECKPOINT_PATH}",
    response={**ERROR_RESPONSES, HTTPStatus.OK: CheckpointResponse},
    url_name="internal-put-checkpoint",
    summary="登记一个已推送到远端的检查点",
)
async def put_checkpoint(
    request: HttpRequest,
    payload: CheckpointRequest,
    conversation_id: UUID = CONVERSATION_ID,
):
    """记下 Runtime 刚推上去的那次提交。

    游标不由 Runtime 报，而是在这里就地读当前已存到哪：Runtime 报的是它自己以为推到了哪，一旦
    某个批次其实没落库，恢复就会从一个并不存在的位置继续。这里读到的是真的存下来的。这两个游标
    只作排查用，冷启动不从这里取游标。
    """
    conversation = await _authorized_conversation(request, conversation_id)
    await checkpoints.arecord(
        conversation_id,
        run_id=payload.run_id,
        commit=payload.commit,
        tag=payload.tag,
        context_version=payload.context_version,
        completed=payload.completed,
        summary_status=payload.summary_status,
        log_seq=await state.alast_seq(conversation_id, state.MESSAGE_CHANNEL),
        ui_event_seq=await state.alast_seq(conversation_id, state.UI_EVENT_CHANNEL),
        state_epoch=conversation.state_epoch,
    )
    return CheckpointResponse()


@router.put(
    f"{{conversation_id}}/{CHECKPOINT_PATH}/summary",
    response={**ERROR_RESPONSES, HTTPStatus.OK: CheckpointResponse},
    url_name="internal-put-checkpoint-summary",
    summary="回写版本变更说明",
)
async def put_checkpoint_summary(
    request: HttpRequest,
    payload: CheckpointSummaryRequest,
    conversation_id: UUID = CONVERSATION_ID,
) -> CheckpointResponse:
    """将摘要关联到当前会话已登记的提交。"""

    await _authorized_conversation(request, conversation_id)
    await checkpoints.afinish_summary(conversation_id, payload.commit, payload.summary)
    return CheckpointResponse()


@router.get(
    f"{{conversation_id}}/{ATTACHMENTS_PATH}/{{attachment_id}}/",
    response={**ERROR_RESPONSES, HTTPStatus.OK: AgentAttachmentResponse},
    url_name="internal-get-attachment",
    summary="读取会话附件的元数据和下载地址",
)
async def get_attachment(
    request: HttpRequest,
    attachment_id: UUID,
    conversation_id: UUID = CONVERSATION_ID,
):
    """告诉 Runtime 一个附件是什么、从哪取，供它在一轮开始前把附件放进工作区。"""
    conversation = await _authorized_conversation(request, conversation_id)
    attachment = await attachments.aget_attachment(conversation, attachment_id)
    source = await attachments.abuild_agent_attachment_source(attachment)
    return AgentAttachmentResponse(
        filename=attachment.filename,
        mime_type=attachment.mime_type,
        size=attachment.size,
        source=AgentAttachmentSourceResponse(url=source.url, authenticated=source.authenticated),
    )


@router.get(
    f"{{conversation_id}}/{AGENT_CONTENT_PATH}",
    response={**ERROR_RESPONSES, HTTPStatus.OK: None},
    url_name="internal-get-attachment-content",
    summary="读取会话附件的内容",
)
async def get_attachment_content(
    request: HttpRequest,
    attachment_id: UUID,
    conversation_id: UUID = CONVERSATION_ID,
):
    """把附件的字节交给 Runtime。只有存储后端给不出直连地址时，Runtime 才会被指到这里。"""
    conversation = await _authorized_conversation(request, conversation_id)
    attachment = await attachments.aget_attachment(conversation, attachment_id)
    return HttpResponse(await attachments.aread_content(attachment), content_type=attachment.mime_type)


@router.get(
    f"{{conversation_id}}/{ADDONS_PATH}/{{kind}}/",
    response={**ERROR_RESPONSES, HTTPStatus.OK: AddonResponse},
    url_name="internal-get-addon",
    summary="读取已申请的预览增强服务凭据",
)
async def get_addon(
    request: HttpRequest,
    response: HttpResponse,
    kind: AddonKind,
    conversation_id: UUID = CONVERSATION_ID,
):
    """恢复会话所属项目的预览凭据。只查询已有实例，不触发申请或读取正式环境。"""
    _, project = await _addon_context(request, conversation_id)
    env = await aget_preview_addon_env(project, kind)
    if env is None:
        raise error_codes.ADDON_NOT_PROVISIONED
    response["Cache-Control"] = "no-store"
    return AddonResponse(kind=kind, env=env)


@router.post(
    f"{{conversation_id}}/{ADDONS_PATH}/{{kind}}/",
    response={**ERROR_RESPONSES, HTTPStatus.OK: AddonResponse},
    url_name="internal-ensure-addon",
    summary="为项目开通增强服务",
)
async def ensure_addon(
    request: HttpRequest,
    response: HttpResponse,
    kind: AddonKind,
    conversation_id: UUID = CONVERSATION_ID,
):
    """为会话所属的项目开通一种增强服务，已开通时直接返回同一个实例的连接信息。

    模型在对话中途决定要用（如要存数据）时由 Runtime 调用；连接信息由 Runtime 自己注入
    沙箱。项目只认 token 指向的会话所属的那个，调用方没有办法指定别的项目。kind 只能取服务端登记过的
    类型，其他值按参数错误拒绝。
    """
    conversation, project = await _addon_context(request, conversation_id)
    operator = conversation.owner.username if conversation.owner else None
    env = await aensure_addon(project, kind, operator=operator)
    response["Cache-Control"] = "no-store"
    return AddonResponse(kind=kind, env=env)


async def _addon_context(request: HttpRequest, conversation_id: UUID) -> tuple[Conversation, Project]:
    """申请和读取凭据都只允许有效会话访问其所属项目。"""
    conversation = await _authorized_conversation(request, conversation_id)
    if not conversation.is_live:
        raise error_codes.CONVERSATION_CLOSED
    try:
        project = await Project.objects.aget(pk=conversation.project_id)
    except Project.DoesNotExist as exc:
        raise error_codes.CONVERSATION_NOT_FOUND from exc

    return conversation, project


async def _append(
    request: HttpRequest,
    conversation_id: UUID,
    channel: str,
    payload: AppendRequest,
) -> AppendResponse:
    """Store one batch on behalf of the two append endpoints."""
    await _authorized_conversation(request, conversation_id)
    records = [record.dict() for record in payload.records]
    with _STATE_WRITE_ERRORS.translate():
        stored_through = await state.aappend_records(conversation_id, channel, records)
    return AppendResponse(last_seq=stored_through)


# AG-UI's last event of every run, finished or failed. A stopped run ends with RUN_FINISHED too.
_RUN_END_EVENT_TYPES = frozenset({"RUN_FINISHED", "RUN_ERROR"})


def _ends_a_run(event: Any) -> bool:
    return isinstance(event, dict) and event.get("type") in _RUN_END_EVENT_TYPES


async def _authorized_conversation(request: HttpRequest, conversation_id: UUID) -> Conversation:
    """Return the conversation, having checked the token names exactly this one and is current.

    A mismatch is answered as 404 rather than 403: to a Runtime holding someone else's address,
    or one whose authority has been revoked, "this conversation does not exist for you" is the
    whole truth, and it leaks nothing.
    """
    # `request.auth` is what django-ninja stored from the auth callable; Django's own
    # `HttpRequest` knows nothing about it.
    claims: StateTokenClaims = request.auth  # type: ignore[attr-defined]
    if claims.conversation_id != str(conversation_id):
        raise error_codes.CONVERSATION_NOT_FOUND
    try:
        conversation = await Conversation.objects.aget(id=conversation_id)
    except Conversation.DoesNotExist as exc:
        raise error_codes.CONVERSATION_NOT_FOUND from exc
    if claims.epoch != conversation.state_epoch:
        # 这张 token 属于已经被吊销的那一代（比如上一代 Runtime 被显式终止过）。这个 Runtime
        # 可能还活着、还在推，但它写的已经不是当前这个会话该收的东西了。
        raise error_codes.CONVERSATION_NOT_FOUND
    return conversation


async def _read_json(request: HttpRequest) -> Any:
    """Decode a request body this service forwards rather than validates."""
    try:
        return json.loads(request.body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise error_codes.INVALID_JSON_BODY from exc


def _json_object(payload: Any) -> dict[str, Any]:
    """Insist that a forwarded body is a JSON object."""
    if not isinstance(payload, dict):
        raise error_codes.JSON_OBJECT_REQUIRED
    return payload
