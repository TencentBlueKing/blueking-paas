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

from __future__ import annotations

import logging
from http import HTTPStatus
from typing import TYPE_CHECKING, BinaryIO, cast

# django-ninja resolves an operation's annotations at runtime to build its request parsers, so
# a type used in a path parameter cannot live in the TYPE_CHECKING block below.
from uuid import UUID

from django.http import HttpResponse
from django.utils.http import content_disposition_header
from ninja import Body, File, Path, Query, Router, Status, UploadedFile
from ninja.pagination import paginate

from app_spark_api.agent.conversations import attachments, history, preview, services
from app_spark_api.agent.conversations.entities import (
    AddPrompt,
    AttachmentResponse,
    ConversationHistoryResponse,
    ConversationResponse,
    EditPrompt,
    PendingQuestionSchema,
    PreviewResponse,
    PreviewStartResponse,
    PromptAttachmentResponse,
    QueuedPromptResponse,
    RunStopResponse,
    RuntimeStateResponse,
    StartRunRequest,
    UiEventPageResponse,
    UiEventRecord,
)
from app_spark_api.agent.conversations.lifecycle import start
from app_spark_api.agent.conversations.models import Conversation
from app_spark_api.agent.runtime.exceptions import AgentProvisionError
from app_spark_api.core.shortcuts import aget_project_or_404
from app_spark_api.entities import ERROR_RESPONSES
from app_spark_api.infras.accounts.auth import get_authenticated_user, login_required
from app_spark_api.infras.accounts.credentials import get_user_credential
from app_spark_api.utils.api_errors.error_codes import error_codes
from app_spark_api.utils.concurrency import defer_cancellation
from app_spark_api.utils.http import ClosingStreamingHttpResponse

if TYPE_CHECKING:
    from collections.abc import Sequence

    from django.http import HttpRequest

    from app_spark_api.agent.conversations.services import ConversationState
    from app_spark_api.agent.runtime.entities import QueuedPrompt

logger = logging.getLogger(__name__)


router = Router(tags=["conversations"], auth=login_required)

# Nginx buffers a response body by default, which for an event stream means the client sees
# nothing until the run is over. django-ninja's own `SSE` format sets both of these; forwarding
# raw bytes means setting them here instead.
SSE_RESPONSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}

# django-ninja reads path parameters out of each operation's own path, not out of the prefix the
# router was mounted under, so `project_id` has to say what it is. Left implicit it would be
# classified as a query parameter and every request would fail validation.
PROJECT_ID = Path(..., description="项目 ID")

ATTACHMENT_FILE = File(..., description="任意类型的文件，不超过 5MB")

# 附件内容的浏览器缓存时长：一年。内容按附件 ID 固定不变，没有需要提前失效的时候。
ATTACHMENT_CACHE_SECONDS = 365 * 24 * 3600


@router.post(
    "",
    response={**ERROR_RESPONSES, HTTPStatus.CREATED: RuntimeStateResponse},
    url_name="conversations-create",
    summary="开始一个新会话",
)
async def create_conversation(request: HttpRequest, project_id: str = PROJECT_ID):
    """建一个会话，并把它的 Agent Runtime 拉起来。

    这里是唯一会顺手拉起 Runtime 的读接口：「新开一个会话」本身就意味着马上要干活，先把启动
    成本付掉，比让用户在第一句话上等着更好。
    """
    project = await aget_project_or_404(request, project_id)
    conversation = await services.create_conversation(project, owner=get_authenticated_user(request).pk)
    await services.open_client(conversation, credential=get_user_credential(request))
    return Status(HTTPStatus.CREATED, _to_state(conversation, await services.get_state(conversation)))


@router.get(
    "",
    response={**ERROR_RESPONSES, HTTPStatus.OK: list[ConversationResponse]},
    url_name="conversations-list",
    summary="列出一个 Project 下的会话",
)
@paginate
async def list_conversations(
    request: HttpRequest,
    project_id: str = PROJECT_ID,
    is_live: bool | None = Query(None, description="只看还活着的（true）或已结束的（false）会话，不传则全都要"),
):
    """列出这个 Project 的会话，按创建时间倒序，可按是否还活着（live）过滤。

    「活着」指的是会话还没被结束、还能继续推进，而不是「此刻有没有 Agent Runtime 在跑」。
    Runtime 是可丢弃的，会被反复回收和重新拉起，那是会话的实现细节而不是会话的状态。
    """
    # 返回还没取值的 queryset：`@paginate` 会自己 COUNT 加切片，这里 `async for` 一遍再交出去
    # 等于把整个列表读进内存，翻页也就白翻了。
    return Conversation.objects.for_project(await aget_project_or_404(request, project_id), is_live=is_live)


@router.get(
    "{number}/",
    response={**ERROR_RESPONSES, HTTPStatus.OK: RuntimeStateResponse},
    url_name="conversations-retrieve",
    summary="查看会话状态",
)
async def get_conversation(
    request: HttpRequest,
    number: int,
    project_id: str = PROJECT_ID,
):
    """查看已创建的会话目前的状态，不会触发创建任何 Agent Runtime 逻辑。

    主要用于恢复一个历史会话，client 可根据返回里的状态信息通过 history 接口拉取完整展示历史。
    """
    conversation = await _get_conversation(request, project_id, number)
    return _to_state(conversation, await services.get_state(conversation))


@router.post(
    "{number}/runs/",
    response={**ERROR_RESPONSES, HTTPStatus.OK: None},
    url_name="conversations-start-run",
    summary="发起一轮对话，返回 AG-UI 事件流",
)
async def start_run(
    request: HttpRequest,
    number: int,
    payload: StartRunRequest,
    project_id: str = PROJECT_ID,
):
    """把用户本轮内容发送给 Agent，并把 AG-UI 的 SSE 事件流原样透传回去。

    - 同时只能启动一轮，运行中追加输入请使用对应 run 的 prompts 接口；
    - 已结束的会话不能再推进，会返回 409；
    - 这条 SSE 只是在「看」这一轮：client 断开（刷新页面、网络中断）不会打断它，它会照常跑完并入库。
      重新进入会话后，用会话状态的 `running` 判断是否还在跑，用 ui-events 接口补上错过的事件；
    - 要提前结束这一轮，调用停止接口 `POST .../runs/<run_id>/stop/`。

    AG-UI 协议说明：https://github.com/ag-ui-protocol/ag-ui
    """
    # 透传的是原始字节，而不是 ninja 的 ``SSE[Schema]``：本服务不需要认识 AG-UI 的事件结构，
    # 每个 token delta 都做一次 pydantic 校验加 JSON 重新序列化也纯属浪费。
    conversation = await _get_conversation(request, project_id, number)

    # 所有 ORM 操作都必须在返回 StreamingHttpResponse 之前做完：生成器要跑到 run 结束为止，
    # 中途碰 ORM 会把一条数据库连接钉在一次可能长达数分钟的 run 上。
    run = await start.start_run(
        conversation,
        content=payload.content,
        credential=get_user_credential(request),
        model_id=payload.model_id,
        attachment_ids=payload.attachment_ids,
        ask_user_responses=[item.to_runtime_input() for item in payload.ask_user_responses],
    )

    return ClosingStreamingHttpResponse(
        services.stream_run(run, conversation.id),
        content_type="text/event-stream",
        headers=SSE_RESPONSE_HEADERS,
    )


@router.post(
    "{number}/attachments/",
    response={**ERROR_RESPONSES, HTTPStatus.CREATED: AttachmentResponse},
    url_name="conversations-attachments-create",
    summary="上传一个文件附件",
)
async def upload_attachment(
    request: HttpRequest,
    number: int,
    file: UploadedFile = ATTACHMENT_FILE,
    project_id: str = PROJECT_ID,
):
    """上传一个文件，返回附件 ID；发起一轮对话时把 ID 放进 attachment_ids 引用它。

    - 添加文件时就上传；没发出去的附件留在会话里，没有删除接口；
    - 不限类型，按内容识别为主、扩展名为辅得出 mime_type；超过 5MB 返回 413，已结束的会话返回 409。
    """
    conversation = await _get_conversation(request, project_id, number)
    attachment = await attachments.asave_attachment(
        conversation, handle=cast("BinaryIO", file.file), filename=file.name or ""
    )
    return Status(
        HTTPStatus.CREATED,
        attachments.build_attachment_response(attachment, project_id=project_id, number=number),
    )


@router.get(
    "{number}/attachments/{attachment_id}/",
    response={**ERROR_RESPONSES, HTTPStatus.OK: AttachmentResponse},
    url_name="conversations-attachments-retrieve",
    summary="查看一个文件附件",
)
async def get_attachment(
    request: HttpRequest,
    number: int,
    attachment_id: UUID,
    project_id: str = PROJECT_ID,
):
    """查看附件的元数据和读取内容的地址。"""
    conversation = await _get_conversation(request, project_id, number)
    attachment = await attachments.aget_attachment(conversation, attachment_id)
    return attachments.build_attachment_response(attachment, project_id=project_id, number=number)


@router.get(
    "{number}/attachments/{attachment_id}/content/",
    response={**ERROR_RESPONSES, HTTPStatus.OK: None},
    url_name=attachments.ATTACHMENT_CONTENT_URL_NAME,
    summary="读取文件附件的内容",
)
async def get_attachment_content(
    request: HttpRequest,
    number: int,
    attachment_id: UUID,
    project_id: str = PROJECT_ID,
):
    """返回文件本身：图片可直接用作 img 的 src，其他类型按下载处理；内容永远不变，浏览器会长期缓存。"""
    conversation = await _get_conversation(request, project_id, number)
    attachment = await attachments.aget_attachment(conversation, attachment_id)
    inline = attachments.is_image(attachment.mime_type)
    headers = {
        # private：要登录才能看，共享缓存不能替别人存。内容按 ID 固定不变，可以长期缓存不回源。
        "Cache-Control": f"private, max-age={ATTACHMENT_CACHE_SECONDS}, immutable",
        # 只按声明的类型解释，防止伪装的附件被浏览器按 HTML 渲染。
        "X-Content-Type-Options": "nosniff",
        # 只有几种位图内联显示。HTML、SVG 这类在本服务的源下打开会执行里面的脚本，一律按下载处理。
        # 文件名为空时 Django 给 inline 返回 None，原样塞进响应头会变成字面上的 "None"。
        "Content-Disposition": content_disposition_header(as_attachment=not inline, filename=attachment.filename)
        or "inline",
    }

    # 下载与否最终取决于浏览器是否遵守 Content-Disposition；再加一层沙箱，即便被直接打开也不执行脚本。
    if not inline:
        headers["Content-Security-Policy"] = "sandbox"

    return HttpResponse(
        await attachments.aread_content(attachment), content_type=attachment.mime_type, headers=headers
    )


@router.get(
    "{number}/runs/{run_id}/stream/",
    response={**ERROR_RESPONSES, HTTPStatus.OK: None},
    url_name="conversations-stream-run",
    summary="附着并实时读取正在进行的一轮对话的 AG-UI 事件流",
)
async def stream_run(
    request: HttpRequest,
    number: int,
    run_id: str,
    project_id: str = PROJECT_ID,
):
    """附着到正在跑的那一轮对话，从本轮第一条事件起实时转发 AG-UI SSE 事件流。

    - 用于刷新页面、重新打开会话或并发标签页接入实时输出；不会为了读流而拉起新的 Runtime；
    - 与 `POST .../runs/` 同样只是在「看」这一轮：客户端断开不会打断本轮执行；
    - `run_id` 来自会话状态接口的 `run_id`；
    - 这一轮不属于本会话返回 404（`RUN_NOT_FOUND`），已经结束或 Runtime 已不在返回 409（`RUN_NOT_RUNNING`），
      客户端应据此回退到 `history` / `ui-events` 读库。
    """
    # 所有 ORM 操作都在返回 StreamingHttpResponse 之前完成，避免把数据库连接钉在长连接上。
    conversation = await _get_conversation(request, project_id, number)
    run = await services.attach_run(conversation, run_id)
    return ClosingStreamingHttpResponse(
        services.stream_run(run, conversation.id),
        content_type="text/event-stream",
        headers=SSE_RESPONSE_HEADERS,
    )


@router.post(
    "{number}/runs/{run_id}/prompts/",
    response={**ERROR_RESPONSES, HTTPStatus.OK: list[QueuedPromptResponse]},
    summary="向当前轮追加输入、提升为插话或撤回",
)
async def change_prompt(
    request: HttpRequest,
    number: int,
    run_id: UUID,
    payload: Body[AddPrompt | EditPrompt],
    project_id: str = PROJECT_ID,
):
    """when_idle 等当前任务结束，asap 在下次模型请求时插话，返回操作后的待投递列表。"""

    conversation = await _get_conversation(request, project_id, number)
    items = await services.change_prompt(
        conversation,
        str(run_id),
        payload.model_dump(mode="json"),
        credential=get_user_credential(request),
    )
    # Ninja 将长度为二的 tuple 解释为状态码和响应体，队列统一返回列表。
    return _to_queued_prompts(conversation, items)


@router.post(
    "{number}/runs/{run_id}/stop/",
    response={**ERROR_RESPONSES, HTTPStatus.ACCEPTED: RunStopResponse},
    url_name="conversations-stop-run",
    summary="请求停止正在进行的一轮对话",
)
async def stop_run(
    request: HttpRequest,
    number: int,
    run_id: str,
    project_id: str = PROJECT_ID,
):
    """请求停止这个会话正在跑的那一轮，不等它收尾就返回 202。

    - 被停下的一轮照常收尾：已经做了的部分仍会写入会话上下文，下一轮的模型看得到；SSE 流以
      `RUN_FINISHED` 结束；会话状态的 `running` 变回 false 即收尾完成；
    - `run_id` 来自 AG-UI 事件里的 `runId`，或者会话状态里的 `run_id`；
    - 这一轮不属于本会话返回 404，已经结束或 Runtime 已不在返回 409；重复请求停止同一轮仍返回 202。
    """
    conversation = await _get_conversation(request, project_id, number)
    await services.stop_run(conversation, run_id)
    return Status(HTTPStatus.ACCEPTED, RunStopResponse(run_id=run_id))


@router.post(
    "{number}/close/",
    response={**ERROR_RESPONSES, HTTPStatus.OK: ConversationResponse},
    url_name="conversations-close",
    summary="结束一个仍然活跃的会话",
)
async def close_conversation(
    request: HttpRequest,
    number: int,
    project_id: str = PROJECT_ID,
):
    """结束一个会话，并回收它占着的 Agent Runtime。

    - 结束是终态，重复调用会返回 409；
    - 会话的历史（AG-UI 事件等）不会被删掉，仍然可以读，只是不能再发起新的一轮对话；
    - 如果此刻正有一轮对话在跑，它会被打断，那条 SSE 流上会收到一个 AG-UI `RUN_ERROR` 事件。
    """
    conversation = await _get_conversation(request, project_id, number)
    # 已经结束的会话会抛 ConversationClosedError，由 `app_spark_api.api` 里的统一处理器翻成 409。
    # 会话一旦标记结束，重试就不会再回收 Runtime。
    await defer_cancellation(services.close_conversation(conversation))
    return conversation


@router.get(
    "{number}/ui-events/",
    response={**ERROR_RESPONSES, HTTPStatus.OK: UiEventPageResponse},
    url_name="conversations-ui-events",
    summary="拉取已入库的 AG-UI 事件历史",
)
async def list_ui_events(
    request: HttpRequest,
    number: int,
    project_id: str = PROJECT_ID,
    since: int = Query(0, ge=0, description="从这个游标之后开始读"),
    limit: int | None = Query(None, ge=1, description="每页条数，默认值 200"),
):
    """拉取已入库的 AG-UI 事件，用于 SSE 意外终止后补上事件；完整展示历史请使用 history 接口。"""
    # 直接读本服务的库，不会为此拉起 Runtime。代价是最终一致：Runtime 是把事件流发完之后才回写
    # 的，所以刚结束的那一轮可能还差一点。要确认是否已经落定，看 `GET .../conversations/<n>/`
    # 的 `running` 与 `replication_pending` 是否都是 false。
    conversation = await _get_conversation(request, project_id, number)
    page = await services.read_ui_events(conversation, since=since, limit=limit)
    return UiEventPageResponse(
        since=page.since,
        last_seq=page.last_seq,
        exhausted=page.exhausted,
        records=[UiEventRecord(**record) for record in page.records],
    )


@router.get(
    "{number}/history/",
    response={**ERROR_RESPONSES, HTTPStatus.OK: ConversationHistoryResponse},
    url_name="conversations-history",
    summary="拉取用户输入和 AG-UI 事件的展示历史，按轮倒序分页",
)
async def list_history(
    request: HttpRequest,
    number: int,
    project_id: str = PROJECT_ID,
    *,
    cursor: str | None = Query(None, description="上一页返回的 next_cursor；不传则读最新一页"),
    runs: int = Query(
        history.DEFAULT_PAGE_RUNS,
        ge=1,
        le=history.MAX_PAGE_RUNS,
        description="本页覆盖几轮对话；单页事件过多时实际轮数会少于这个值",
    ),
    exclude_run_id: str | None = Query(
        None,
        min_length=1,
        description="排除指定 run（通常为正在附着的实时流）的 ui_event 并从其首条事件之前切页，保留该轮用户输入",
    ),
) -> ConversationHistoryResponse:
    """读取一页展示历史，不启动 Runtime，也适用于已结束的会话。

    第一页给的是**最新**的若干轮，往前翻用上一页的 ``next_cursor``，直到它为 null。分页单位是
    「轮」而不是「条」：页边界落在 run 边界上，客户端才能一页一页地回放事件流而不会切出半次工具
    调用，详见 :mod:`app_spark_api.agent.conversations.history`。

    :param request: 已登录用户的请求。
    :param number: 项目内会话编号。
    :param project_id: 所属项目 ID。
    :param cursor: 上一页的 ``next_cursor``；不传表示从最新一页开始。
    :param runs: 本页想覆盖的轮数。
    :param exclude_run_id: 附着到进行中实时流时排除该轮已落库的 ``ui_event``，使分页游标与 ``last_seq`` 水位
        停在该轮开始之前。
    :return: 合并后的一页历史；事件尚未回写时，后续重新读取即可补齐。
    :raises InvalidHistoryCursorError: 游标错误。
    """
    conversation = await _get_conversation(request, project_id, number)
    page = await history.aread_page(
        conversation,
        before_seq=history.decode_cursor(cursor) if cursor else None,
        runs=runs,
        exclude_run_id=exclude_run_id,
    )
    return ConversationHistoryResponse(
        records=page.records,
        next_cursor=page.next_cursor,
        last_seq=page.last_seq,
    )


@router.get(
    "{number}/preview/",
    response={**ERROR_RESPONSES, HTTPStatus.OK: PreviewResponse},
    url_name="conversations-preview",
    summary="查看会话工作区应用的预览地址",
)
async def get_preview(
    request: HttpRequest,
    number: int,
    project_id: str = PROJECT_ID,
):
    """拿到用 iframe 打开这个会话的工作区应用的地址，以及那个应用此刻的状态。

    地址每次向 provider 现查，不落库。拿到 origin 不等于这一刻就有东西可看，该看
    dev_server_status。Runtime 联系不上只会让 dev_server_status 变成 null，不会让这个接口失败。
    """
    conversation = await _get_conversation(request, project_id, number)

    # 记录损坏时退回反代地址。轮询接口一失败，前端在一次都没成功过时就会停掉，预览卡在占位上。
    try:
        target = await services.get_preview_target(conversation)
    except AgentProvisionError:
        logger.info(
            "Conversation %s has no usable preview target, falling back to the proxy origin",
            conversation.id,
        )
        target = None

    dev_server_status = await services.get_dev_server_status(conversation)

    # 远程沙箱的暴露域名由浏览器直接打开，不随这次请求的 Host 变，沙箱重建后跟着换。
    if target is not None and target.public:
        return PreviewResponse(
            origin=f"{target.base_url.rstrip('/')}/", direct=True, dev_server_status=dev_server_status
        )

    # 其余情况指回本服务的反代：local_process 的回环地址浏览器打不开，沙箱还没起来时也没有主机可给。
    return PreviewResponse(
        origin=preview.build_preview_origin(request, project_id=project_id, number=number),
        direct=False,
        dev_server_status=dev_server_status,
    )


@router.post(
    "{number}/preview/start/",
    response={**ERROR_RESPONSES, HTTPStatus.ACCEPTED: PreviewStartResponse},
    url_name="conversations-preview-start",
    summary="拉起会话工作区应用的预览",
)
async def start_preview(
    request: HttpRequest,
    number: int,
    project_id: str = PROJECT_ID,
):
    """把这个会话的工作区应用拉起来，不等它就绪就返回 202。

    给「进入一个已有代码的项目」用：查看会话不会拉 Runtime，没有一轮对话，模型也就不会去拉起应用，
    预览会一直空着。前端绑定活跃会话后调一次，之后照常轮询预览接口的 `dev_server_status`。

    - 会按需拉起 Runtime 并恢复工作区文件和会话上下文，和发起一轮对话时一样，所以可能要等几秒；
    - 应用已在跑就不动它，重复调用也只会有一次启动；
    - 已结束的会话返回 409，项目下另一个会话占着 workspace 也是 409；
    - 端口被别的进程占着返回 409（`PREVIEW_PORT_TAKEN`）。
    """
    conversation = await _get_conversation(request, project_id, number)
    outcome = await start.start_preview(conversation, credential=get_user_credential(request))
    return Status(HTTPStatus.ACCEPTED, PreviewStartResponse(outcome=str(outcome)))


@router.api_operation(
    ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"],
    # 前缀之后的一切都交给应用，包括它自己的子路径。`app` 后面不带斜杠，是为了让 subpath 把
    # 那个斜杠一起吃进去：Django 的 path 转换器匹配不到空串，分开写就得多一条路由。
    "{number}/preview/app{path:subpath}",
    response={**ERROR_RESPONSES, HTTPStatus.OK: None},
    url_name=preview.PREVIEW_APP_URL_NAME,
    summary="打开会话的工作区应用",
    # 不进 OpenAPI：这是一条什么都往里塞的透传路径，它的请求和响应是应用的契约，不是本服务的。
    include_in_schema=False,
)
async def proxy_preview(
    request: HttpRequest,
    number: int,
    subpath: str,
    project_id: str = PROJECT_ID,
):
    """把请求转给这个会话自己的工作区应用。

    先解析会话再转发，顺序不能反：这一步既是鉴权（`_get_conversation` 会复查项目归属），也是
    路由——转到哪个上游完全由解析出来的会话决定，请求里没有任何东西能指向别的会话。
    """
    conversation = await _get_conversation(request, project_id, number)

    # 没有 Runtime 就没有上游。不在这里顺手拉一个：看一眼预览不该等于给会话开一个 agent。
    # 地址和它要带的 headers 一次拿全，分两次问可能正好跨过沙箱被替换，拿到一个沙箱的地址配另一个的凭据。
    target = await services.get_preview_target(conversation)
    if target is None:
        raise error_codes.PREVIEW_RUNTIME_NOT_RUNNING

    return await preview.forward_to_app(
        request,
        target=target,
        subpath=subpath,
        # 和 origin 同一个值。应用自己发的重定向要靠它拉回前缀下面，否则浏览器第一跳就出去了。
        preview_root=preview.build_preview_origin(request, project_id=project_id, number=number),
    )


async def _get_conversation(request: HttpRequest, project_id: str, number: int) -> Conversation:
    """Return one of the Project's conversations by its number, or raise 404.

    The Project is re-checked rather than trusted from the path, so a conversation cannot be
    reached by naming a Project the caller does happen to have. Numbers only being unique
    within a Project, that check is also what makes this lookup unambiguous.
    """
    project = await aget_project_or_404(request, project_id)
    try:
        return await Conversation.objects.aget(number=number, project=project)
    except Conversation.DoesNotExist as exc:
        raise error_codes.CONVERSATION_NOT_FOUND from exc


def _to_queued_prompts(conversation: Conversation, items: Sequence[QueuedPrompt]) -> list[QueuedPromptResponse]:
    """把 Runtime 返回的队列项转换成带公开下载路径的响应体。"""
    return [
        QueuedPromptResponse(
            id=item.id,
            content=item.content,
            priority=item.priority,
            attachments=[
                PromptAttachmentResponse(
                    id=UUID(attachment.id),
                    filename=attachment.filename,
                    mime_type=attachment.mime_type,
                    size=attachment.size,
                    url=attachments.build_attachment_content_url(
                        project_id=conversation.project_id,
                        number=conversation.number,
                        attachment_id=attachment.id,
                    ),
                )
                for attachment in item.attachments
            ],
        )
        for item in items
    ]


def _to_state(conversation: Conversation, state: ConversationState) -> RuntimeStateResponse:
    """Present a conversation's stored state as this API's own view of it."""
    return RuntimeStateResponse(
        number=conversation.number,
        conversation_id=conversation.id,
        is_live=conversation.is_live,
        closed_at=conversation.closed_at,
        model=state.model,
        context_version=state.context_version,
        log_seq=state.log_seq,
        ui_event_seq=state.ui_event_seq,
        running=state.running,
        dev_server_status=state.dev_server_status,
        replication_pending=state.replication_pending,
        runtime_ready=state.runtime_ready,
        run_id=state.run_id,
        pending_questions=[PendingQuestionSchema.from_runtime(item) for item in state.pending_questions],
        delivery_hint=state.delivery_hint,
        queued_prompts=_to_queued_prompts(conversation, state.queued_prompts),
    )
