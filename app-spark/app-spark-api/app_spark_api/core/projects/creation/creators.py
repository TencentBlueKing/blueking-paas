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

"""Project 创建器与创建入口：手动创建与首句提示词创建。"""

from __future__ import annotations

import logging
import secrets
import string
from abc import ABC, abstractmethod

import attrs
from asgiref.sync import sync_to_async
from django.db import IntegrityError, transaction

from app_spark_api.agent.conversations.initial_run.constants import INITIAL_RUN_START_FAILED_MESSAGE
from app_spark_api.agent.conversations.initial_run.state import InitialRunStateController
from app_spark_api.agent.conversations.models import Conversation, ConversationInitialRun
from app_spark_api.core.projects import constants
from app_spark_api.core.projects.exceptions import ProjectIdTakenError
from app_spark_api.core.projects.models import Project
from app_spark_api.repository.git.services import aprovision_project_repository

logger = logging.getLogger(__name__)

_GENERATED_ID_ALPHABET = string.ascii_lowercase + string.digits


@attrs.frozen
class PromptProjectCreation:
    """从一句话建出来的东西：Project 和承接第一轮对话的会话。

    :param project: 已落库的 Project。
    :param conversation: 已落库、尚未拉起 Runtime 的会话。
    """

    project: Project
    conversation: Conversation


def generate_project_id() -> str:
    """生成一个符合 ``PROJECT_ID_PATTERN`` 的随机项目 ID，例如 ``p-k3x9q0m2ab``。"""
    suffix = "".join(
        secrets.choice(_GENERATED_ID_ALPHABET) for _ in range(constants.GENERATED_PROJECT_ID_SUFFIX_LENGTH)
    )
    return f"{constants.GENERATED_PROJECT_ID_PREFIX}{suffix}"


async def _reject_id_taken(project_id: str) -> None:
    """ID 已被占用就直接拒掉。ID 是全局唯一的，不分租户，因此软删除的项目也仍占着它。

    :raises ProjectIdTakenError: ID 已被占用。
    """
    if await Project.default_objects.filter(pk=project_id).aexists():
        raise ProjectIdTakenError(f"Project id {project_id} is already taken")


@attrs.frozen(kw_only=True)
class ProjectCreator[T](ABC):
    """Project 创建基类，封装「ID 确定/自动生成 -> 原子落库 -> 事务外建仓」的公共骨架。

    - 传入 ``project_id`` 时直接使用该 ID，冲突时抛出 :class:`ProjectIdTakenError`；
    - ``project_id`` 为 ``None`` 时自动生成随机 ID，并在冲突时最多重试
      ``GENERATED_PROJECT_ID_MAX_ATTEMPTS`` 次。

    :param owner: 建项目的用户 pk，同时记为 ``creator``。
    :param tenant_id: 项目所属租户。
    :param project_id: 显式指定的项目 ID；为 ``None`` 时由基类自动生成并处理碰撞重试。
    """

    owner: str
    tenant_id: str
    project_id: str | None = None

    async def create(self) -> T:
        """完成项目落库，并在事务外准备远端 Git 仓库。"""
        result = await self._persist_project()
        # 建仓在事务外：远端失败必须留下已落库的记录和 failed 仓库状态，而不是把刚建成的行回滚掉。
        try:
            await aprovision_project_repository(self._extract_project(result))
        except BaseException:
            await self._on_provision_failed(result)
            raise
        return result

    async def _on_provision_failed(self, result: T) -> None:  # noqa: B027
        """事务外建仓意外抛错时的可选子类清理钩子；默认无需额外处理。"""

    async def _persist_project(self) -> T:
        """按「显式指定 ID」或「自动生成并碰撞重试」完成落库。"""
        if self.project_id is not None:
            return await self._persist(self.project_id)

        for attempt in range(1, constants.GENERATED_PROJECT_ID_MAX_ATTEMPTS + 1):
            project_id = generate_project_id()
            try:
                return await self._persist(project_id)
            except ProjectIdTakenError:
                if attempt == constants.GENERATED_PROJECT_ID_MAX_ATTEMPTS:
                    raise
                logger.warning("Generated project id %s is taken, generating another one", project_id)
        raise ProjectIdTakenError("Failed to generate an unused project id")

    async def _persist(self, project_id: str) -> T:
        """检查 ID 唯一性并在工作线程的事务中落库；主键碰撞时翻译为 ``ProjectIdTakenError``。"""
        await _reject_id_taken(project_id)
        try:
            return await sync_to_async(self._insert_in_transaction)(project_id)
        except IntegrityError:
            # 上面查过了还是撞，那就只有一种情况：在检查和插入之间有人抢先把同一个 ID 建成了。
            # 主键约束是这里真正的保证，前面那次检查只负责把话说清楚。
            await _reject_id_taken(project_id)
            raise

    def _insert_in_transaction(self, project_id: str) -> T:
        """把 Project 及其伴随记录同步落库，因为 Django 的异步 ORM 没有自己的事务。"""
        # 放在事务里，是为了让 Project 和它的会话计数器一起成立：计数器行由 post_save signal
        # 建（见 conversations.signals），没有事务的话，signal 挂掉就会留下一个永远开不出会话
        # 的 Project。
        with transaction.atomic():
            return self._insert(project_id)

    def _create_project_record(self, *, project_id: str, name: str, initial_prompt: str) -> Project:
        return Project.objects.create(
            id=project_id,
            name=name,
            creator=self.owner,
            owner=self.owner,
            tenant_id=self.tenant_id,
            initial_prompt=initial_prompt,
        )

    @abstractmethod
    def _insert(self, project_id: str) -> T:
        """在数据库事务内写入 Project 及子类的伴随记录。"""

    @abstractmethod
    def _extract_project(self, result: T) -> Project:
        """从落库结果中取出 Project，供事务外建仓使用。"""


@attrs.frozen(kw_only=True)
class ManualProjectCreator(ProjectCreator[Project]):
    """手动创建单个 Project，``owner`` 与 ``creator`` 均记为 ``owner``；未提供 ``project_id`` 时自动生成。

    Example::

        project = await ManualProjectCreator(
            project_id="my-app",
            name="My App",
            owner=user.pk,
            tenant_id="default",
        ).create()

    :param name: 项目名称，不要求唯一。
    :param initial_prompt: 从一句话创建时的那句话；手动创建时留空。
    """

    name: str
    initial_prompt: str = ""

    def _insert(self, project_id: str) -> Project:
        return self._create_project_record(
            project_id=project_id,
            name=self.name,
            initial_prompt=self.initial_prompt,
        )

    def _extract_project(self, result: Project) -> Project:
        return result


@attrs.frozen(kw_only=True)
class PromptProjectCreator(ProjectCreator[PromptProjectCreation]):
    """用用户的第一句话创建 Project，并在同一事务内建好首个会话与首轮启动记录。

    未指定 ``project_id`` 时由基类自动生成，名称暂时与 ID 相同，之后交给自动命名去改。会话与
    ``ConversationInitialRun`` 在同一数据库事务内随 Project 一起落库，避免建完项目后请求被取消时
    留下 ``initial_run=None`` 的哑项目。不在这里同步拉 Runtime：自动命名与首轮对话启动都要用调用方
    请求里的用户登录态换 access_token，只有 API 层拿得到。调用方建完项目后应调用
    ``initial_run.tasks.start_initial_run`` 与 ``tasks.start_int_renaming``。

    Example::

        created = await PromptProjectCreator(
            content="做一个番茄钟",
            owner=user.pk,
            tenant_id="default",
        ).create()
        # 随后由后台任务拉起 Runtime 并发起第一轮对话，客户端进入项目页后查询状态并附着到实时流

    :param content: 用户的第一句话。
    :param model_id: 经校验可透传给 Runtime 的模型 ID，``None`` 表示使用默认模型。
    """

    content: str
    model_id: str | None = None

    def _insert(self, project_id: str) -> PromptProjectCreation:
        project = self._create_project_record(
            project_id=project_id,
            name=project_id,
            initial_prompt=self.content,
        )
        conversation = Conversation.objects.create_for_project(project, owner=self.owner)
        ConversationInitialRun.objects.create(
            conversation=conversation,
            prompt=self.content,
            model_id=self.model_id,
            tenant_id=self.tenant_id,
        )
        return PromptProjectCreation(project=project, conversation=conversation)

    def _extract_project(self, result: PromptProjectCreation) -> Project:
        return result.project

    async def _on_provision_failed(self, result: PromptProjectCreation) -> None:
        """建仓意外抛错时标记首轮启动失败，避免尚未排队的 PENDING 记录滞留并阻塞会话直到超时。"""
        try:
            await InitialRunStateController(result.conversation.id).fail(
                INITIAL_RUN_START_FAILED_MESSAGE,
            )
        except Exception:
            logger.exception(
                "Recording initial-run failure after repo provisioning error for conversation %s failed",
                result.conversation.id,
            )
