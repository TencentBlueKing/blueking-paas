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

from http import HTTPStatus
from typing import TYPE_CHECKING

from ninja import Path, Router, Status
from ninja.pagination import paginate

from app_spark_api.agent.conversations.delivery import deliverer as message_delivery
from app_spark_api.agent.model_catalog.services import resolve_run_model_id
from app_spark_api.core.projects import creation, services, tasks
from app_spark_api.core.projects.constants import (
    COLLECTION_ACTIONS_SEGMENT,
    DELETE_PROJECT_TIMEOUT_SECONDS,
    PROJECT_ID_PATTERN,
)
from app_spark_api.core.projects.entities import (
    ProjectCreateRequest,
    ProjectFromPromptRequest,
    ProjectFromPromptResponse,
    ProjectIntRenamingResponse,
    ProjectRenameRequest,
    ProjectResponse,
)
from app_spark_api.core.projects.exceptions import (
    ProjectAlreadyDeletedError,
    ProjectDeletionError,
    ProjectIdTakenError,
)
from app_spark_api.core.projects.models import Project, ProjIntRenaming
from app_spark_api.core.shortcuts import aget_project_or_404
from app_spark_api.core.tenant.user import get_tenant
from app_spark_api.entities import ERROR_RESPONSES
from app_spark_api.infras.accounts.auth import get_authenticated_user, login_required
from app_spark_api.infras.accounts.credentials import get_user_credential
from app_spark_api.infras.bk_paas.registration import aregister_user_profile
from app_spark_api.utils.api_errors.error_codes import error_codes
from app_spark_api.utils.concurrency import defer_cancellation

if TYPE_CHECKING:
    from django.http import HttpRequest

router = Router(tags=["projects"], auth=login_required)
PROJECT_ID = Path(
    ...,
    pattern=PROJECT_ID_PATTERN,
    description="项目 ID，2-20 个字符，小写字母开头，仅含小写字母、数字与连字符",
)


@router.post(
    "",
    response={**ERROR_RESPONSES, HTTPStatus.CREATED: ProjectResponse},
    url_name="projects-create",
    summary="创建一个 Project",
)
async def create_project(request: HttpRequest, payload: ProjectCreateRequest):
    """创建一个 Project。"""
    user = get_authenticated_user(request)

    # 建项目时注册：这个人接下来才会在开发者中心建应用。AppSpark 进站不会创建 UserProfile。
    # 失败只记日志，不挡住这次创建；下次再建项目还会再试。
    await aregister_user_profile(request)

    creator = creation.ManualProjectCreator(
        project_id=payload.id,
        name=payload.name,
        owner=user.pk,
        tenant_id=get_tenant(user).id,
    )
    try:
        # 建仓在项目事务提交之后，断连可能留下没有仓库的项目。
        project = await defer_cancellation(creator.create())
    except ProjectIdTakenError as exc:
        raise error_codes.PROJECT_ID_TAKEN.f(project_id=payload.id) from exc
    return Status(HTTPStatus.CREATED, project)


@router.post(
    f"{COLLECTION_ACTIONS_SEGMENT}/create-from-prompt/",
    response={**ERROR_RESPONSES, HTTPStatus.CREATED: ProjectFromPromptResponse},
    url_name="projects-create-from-prompt",
    summary="用第一句话创建一个 Project",
)
async def create_project_from_prompt(request: HttpRequest, payload: ProjectFromPromptRequest):
    """用用户的第一句话创建一个 Project，开好第一个会话，并在后台自动发出第一条消息。

    - 项目 ID 由服务端生成，名称暂时与 ID 相同，之后会在后台自动改成更好认的名字；
    - 第一条用户消息与项目在同一事务内落库，并由进程内后台任务在响应返回后拉起 Runtime 发出；
      客户端进入项目页后按普通会话流程查询状态（`delivery_hint` / `running`）并附着到实时流；
    - 若指定了 `model_id`，会在建项目之前先校验模型可用性，不可用直接返回 422；
    - 自动命名在后台执行，客户端可轮询 `GET /projects/{project_id}/int-renaming/` 获取结果。
    """
    user = get_authenticated_user(request)
    credential = get_user_credential(request)

    # 先校验 model_id 再建项目：不可用的模型当场返回 422，不留下空项目。
    forwarded_model_id = await resolve_run_model_id(payload.model_id, credential)

    # 和手动建项目一样：注册失败只记日志，不挡住这次创建。
    await aregister_user_profile(request)

    creator = creation.PromptProjectCreator(
        content=payload.content,
        owner=user.pk,
        tenant_id=get_tenant(user).id,
    )

    async def create_and_schedule() -> creation.PromptProjectCreation:
        created = await creator.create()
        # 先发消息再排自动命名，两者都需要当前用户的登录态换票。
        await message_delivery.start_message_delivery(
            created.user_message, model_id=forwarded_model_id, credential=credential
        )
        await tasks.start_int_renaming(created.project, credential=credential)
        return created

    # 首条消息随项目落库，建仓期间断连也要完成派发。
    created = await defer_cancellation(create_and_schedule())
    return Status(HTTPStatus.CREATED, {"project": created.project, "conversation": created.conversation})


@router.get(
    "/{project_id}/int-renaming/",
    response={**ERROR_RESPONSES, HTTPStatus.OK: ProjectIntRenamingResponse},
    url_name="projects-int-renaming",
    summary="查询项目的自动命名状态",
)
async def get_project_int_renaming(request: HttpRequest, project_id: str = PROJECT_ID):
    """查询一个项目的自动命名任务。

    只有用 `POST /projects/-/create-from-prompt/` 创建的项目有这个任务；手动创建的项目没有，
    返回 404。前端在创建后轮询本接口，直到 `status` 不再是 `pending`；任务迟迟没有结论时，本接口会把它
    记为 `failed`，轮询总能结束。
    """
    project = await aget_project_or_404(request, project_id)
    record = await ProjIntRenaming.objects.filter(project_id=project.pk).afirst()
    if record is None:
        raise error_codes.PROJECT_INT_RENAMING_NOT_FOUND
    await record.fail_if_overdue()
    return record


@router.get(
    "",
    response={**ERROR_RESPONSES, HTTPStatus.OK: list[ProjectResponse]},
    url_name="projects-list",
    summary="列出当前用户的 Project",
)
@paginate
async def list_projects(request: HttpRequest):
    """列出当前登录用户的 Project，按创建时间倒序。

    暂不支持自定义排序。目前也没有「别人的项目」这个说法可查：Project 上还没有成员或权限模型，
    所以列表固定按 owner 收在当前用户身上。
    """
    user = get_authenticated_user(request)
    # 返回还没取值的 queryset，翻页由 `@paginate` 完成，理由同会话列表。
    return Project.objects.owned_by(user.pk, tenant_id=get_tenant(user).id)


@router.post(
    "/{project_id}/rename/",
    response={**ERROR_RESPONSES, HTTPStatus.OK: ProjectResponse},
    url_name="projects-rename",
    summary="给一个 Project 改名",
)
async def rename_project(request: HttpRequest, payload: ProjectRenameRequest, project_id: str = PROJECT_ID):
    """给当前用户自己的 Project 改名；名称不要求唯一，可以和其他项目相同。"""
    project = await aget_project_or_404(request, project_id)

    try:
        project = await services.rename_project(project, name=payload.name)
    except ProjectAlreadyDeletedError as exc:
        # 取出之后被并发删除，与请求开始前就已删除的项目保持相同的不可见响应。
        raise error_codes.RESOURCE_NOT_FOUND from exc
    return project


@router.delete(
    "/{project_id}/",
    response={**ERROR_RESPONSES, HTTPStatus.NO_CONTENT: None},
    url_name="projects-delete",
    summary="删除一个 Project 及其资源",
)
async def delete_project(request: HttpRequest, project_id: str = PROJECT_ID):
    """Delete a Project visible to its owner, ending its live conversations and releasing its resources."""
    project = await aget_project_or_404(request, project_id)

    try:
        # 外部资源清理后还要软删除项目，避免留下仍可访问的空项目。
        await defer_cancellation(services.delete_project(project), grace_seconds=DELETE_PROJECT_TIMEOUT_SECONDS)
    except ProjectAlreadyDeletedError as exc:
        # 并发删除已经完成后，该项目与请求开始前就已删除的项目保持相同的不可见响应。
        raise error_codes.RESOURCE_NOT_FOUND from exc
    except ProjectDeletionError as exc:
        raise error_codes.PROJECT_DELETE_FAILED.f(category=exc.category) from exc

    return Status(HTTPStatus.NO_CONTENT, None)
