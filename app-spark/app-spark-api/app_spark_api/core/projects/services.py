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

"""Project 的改名与删除编排（创建逻辑见 :mod:`app_spark_api.core.projects.creation`）。"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from app_spark_api.addons.services import arelease_project_addons
from app_spark_api.agent.conversations.models import Conversation
from app_spark_api.agent.conversations.services import (
    aclose_project_conversations,
    adelete_project_conversations,
)
from app_spark_api.agent.runtime.exceptions import AgentResourceDeletionError
from app_spark_api.agent.runtime.factory import get_agent_runtime_provider
from app_spark_api.core.projects import constants
from app_spark_api.core.projects.exceptions import (
    ProjectAlreadyDeletedError,
    ProjectDeletionError,
)
from app_spark_api.core.projects.models import Project
from app_spark_api.core.projects.signals import project_deleting
from app_spark_api.repository.git.services import adelete_project_repository
from app_spark_api.repository.git.source_packages import adelete_project_source_packages

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable


async def rename_project(project: Project, *, name: str) -> Project:
    """把 Project 改名为 ``name``。

    名称只是展示用的标签，不要求唯一，改成当前名称也不算冲突，直接原样返回。名称只影响展示：
    仓库等外部资源以项目 ID 命名，不需要同步。

    :param project: 要改名的 Project，调用方负责确认它对当前用户可见。
    :param name: 新名称，长度必须已经校验过。
    :return: 改名后的 Project，字段已从数据库刷新。
    :raises ProjectAlreadyDeletedError: Project 在取出之后被并发删除了。
    """
    if name == project.name:
        return project

    changed = await Project.objects.arename(project.pk, name)
    if not changed:
        raise ProjectAlreadyDeletedError

    await project.arefresh_from_db()
    # 刷新走基础管理器，能读到软删除行：更新成功之后、刷新之前被并发删除，也按已删除处理。
    if project.is_deleted:
        raise ProjectAlreadyDeletedError
    return project


async def delete_project(project: Project) -> None:
    """Delete every located Project resource before hiding the Project itself."""
    current_category = "background task"

    try:
        async with asyncio.timeout(constants.DELETE_PROJECT_TIMEOUT_SECONDS):
            # 先让挂在项目上的后台任务（如发布）收手，否则清理期间它们还会动这个项目。receiver 自己说明失败类别。
            try:
                await project_deleting.asend(sender=Project, project=project)
            except ProjectDeletionError:
                raise
            except Exception as exc:
                raise ProjectDeletionError(current_category) from exc

            current_category = "conversation"
            # 先结束活跃会话，否则 Runtime 停掉后还能被新的一轮重新拉起来。
            try:
                await aclose_project_conversations(project.pk)
            except Exception as exc:
                raise ProjectDeletionError(current_category) from exc

            conversation_ids = [
                str(conversation_id)
                async for conversation_id in Conversation.objects.filter(project=project).values_list("id", flat=True)
            ]

            current_category = "sandbox"
            try:
                provider = get_agent_runtime_provider()
                await provider.delete_project_resources(project.pk, conversation_ids)
            except AgentResourceDeletionError as exc:
                raise ProjectDeletionError(exc.category) from exc
            except Exception as exc:
                # 内置 provider 会给出更精确的类别；未知 provider 的运行环境统一按沙箱对外描述。
                raise ProjectDeletionError(current_category) from exc

            stored_resource_cleanups: list[tuple[str, Callable[[], Awaitable[object]]]] = [
                ("context file", lambda: adelete_project_conversations(project.pk)),
                ("repository", lambda: adelete_project_repository(project)),
                # 放在仓库之后：远端仓库没了，就不会再有发布把新的包传上来。
                ("source package", lambda: adelete_project_source_packages(project.pk)),
                # 放在沙箱之后：预览应用停了，实例就不会再被用到；会话也已结束，不会再有新的开通请求。
                ("add-on service", lambda: arelease_project_addons(project)),
            ]
            for current_category, cleanup in stored_resource_cleanups:
                try:
                    await cleanup()
                except Exception as exc:
                    raise ProjectDeletionError(current_category) from exc

            current_category = "project record"
            try:
                changed = await Project.objects.asoft_delete(project.pk)
            except Exception as exc:
                raise ProjectDeletionError(current_category) from exc

            # 并发请求已经完成最终切换时，本请求按「已删除项目不可见」返回统一 404。
            if not changed:
                raise ProjectAlreadyDeletedError
    except TimeoutError as exc:
        raise ProjectDeletionError(current_category) from exc
