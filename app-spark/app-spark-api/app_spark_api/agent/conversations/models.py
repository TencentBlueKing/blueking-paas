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
import uuid
from typing import TYPE_CHECKING

from django.db import models, transaction
from django.db.models import F
from django.utils import timezone

from app_spark_api.agent.conversations.state_models import (
    ConversationMessage,
    ConversationUiEvent,
)
from app_spark_api.core.tenant.fields import tenant_id_field_factory
from app_spark_api.repository.storage.blob_stores import BlobStore, make_blob_store
from app_spark_api.utils.api_errors.error_codes import error_codes
from app_spark_api.utils.models import OwnerTimestampedModel

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from app_spark_api.core.projects.models import Project

# Django 只会 import `<app>.models`，所以拆出去的状态表必须从这里能够到，否则不会被注册。
# 它们通过字符串引用 Conversation，因此这个方向的 import 不会成环。
logger = logging.getLogger(__name__)

__all__ = [
    "Conversation",
    "ConversationAttachment",
    "ConversationAttachmentQuerySet",
    "ConversationManager",
    "ConversationMessage",
    "ConversationNumber",
    "ConversationQuerySet",
    "ConversationUiEvent",
    "ConversationUserMessage",
    "ConversationUserMessageManager",
    "ConversationUserMessageQuerySet",
]


class ConversationNumber(models.Model):
    """每个 Project 一行，记录这个 Project 已经发出去的最大会话序号。

    单独用一张计数器表，而不是每次取 ``MAX(number) + 1``，是因为后者有两个毛病：

    * 并发下会撞号——两个请求各自读到同一个最大值，然后都想用它 + 1；
    * 会话被删掉之后号码会被重发一次，之前分享出去的链接就指到别的会话上了。

    行的生死跟着 Project 走：建 Project 时由 signal 一并备好（见
    :mod:`~app_spark_api.agent.conversations.signals`），删 Project 时随外键级联消失。
    所以取号的时候可以直接假定它在，不必每次先去确认一遍。
    """

    project = models.OneToOneField(
        "projects.Project",
        verbose_name="所属项目",
        on_delete=models.CASCADE,
        related_name="conversation_number",
        primary_key=True,
    )
    last_number = models.PositiveIntegerField(verbose_name="已发放的最大序号", default=0)

    @classmethod
    def take_next(cls, project_id: str) -> int:
        """取走这个 Project 的下一个序号。

        :param project_id: 要取号的 Project。
        :return: 分配到的序号，从 1 开始。
        :raises ConversationNumber.DoesNotExist: 计数器行不存在。正常情况下不会发生。
        """
        if not transaction.get_connection().in_atomic_block:
            raise RuntimeError("take_next() 必须在事务里调用，否则行锁会在读回序号之前就放掉。")

        # 用一条 `UPDATE ... last_number + 1` 推进，而不是「读出来、加一、写回去」：加法在
        # 数据库里做，这条语句本身就把行锁拿到手了，一直持有到事务提交。于是同一个 Project
        # 的并发取号在这里排成一队，后面那句 SELECT 读到的必然是本事务刚写进去的值。
        if not cls.objects.filter(project_id=project_id).update(last_number=F("last_number") + 1):
            raise cls.DoesNotExist(f"Project {project_id} has no conversation number counter")
        return cls.objects.values_list("last_number", flat=True).get(project_id=project_id)


class ConversationQuerySet(models.QuerySet["Conversation"]):
    """Conversation 的查询集"""

    def live(self) -> "ConversationQuerySet":
        """只留下还活着的会话，也就是尚未被结束、还可以继续推进的那些。"""
        return self.filter(closed_at__isnull=True)

    def closed(self) -> "ConversationQuerySet":
        """只留下已经结束的会话。它们的历史仍可读，但不能再推进。"""
        return self.filter(closed_at__isnull=False)


class ConversationManager(models.Manager["Conversation"]):
    """Conversation 的管理器，建会话必须走这里，序号才有人发。"""

    def get_queryset(self) -> ConversationQuerySet:
        return ConversationQuerySet(self.model, using=self._db)

    def for_project(self, project: Project, *, is_live: bool | None = None) -> ConversationQuerySet:
        """列出一个 Project 的会话，按创建时间倒序。

        :param project: 要列出会话的 Project。
        :param is_live: ``True`` 只要还活着的，``False`` 只要已结束的，``None``（默认）全都要。
        :return: 排好序、尚未取值的 queryset，翻页交给调用方。
        """
        queryset = self.get_queryset().filter(project=project)
        if is_live is True:
            queryset = queryset.live()
        elif is_live is False:
            queryset = queryset.closed()
        return queryset.order_by("-created_at", "-number")

    def create_for_project(self, project: Project, *, owner: str | None) -> Conversation:
        """建一个会话，并给它分配所属 Project 内的下一个序号。

        取号和建行在同一个事务里：中间失败的话号也一并回滚，不会留下一个用掉但没人认领的
        号码。

        :param project: 会话所属的 Project。
        :param owner: 建会话的用户 pk。
        :return: 已经落库的会话。
        """
        with transaction.atomic():
            number = ConversationNumber.take_next(project.pk)
            return self.create(
                project=project,
                number=number,
                owner=owner,
                tenant_id=project.tenant_id,
            )


class Conversation(OwnerTimestampedModel):
    """一次由 Agent 驱动的 Project 开发会话，对应 Agent Runtime 里的一个 conversation。

    这张表只回答「这个 Project 有哪些会话」。用户输入保存在 ConversationUserMessage 中；
    Runtime 的会话内容在旁边的状态表里——消息历史、
    AG-UI 事件、上下文都由 Runtime 后台回写过来（见
    :mod:`~app_spark_api.agent.conversations.state_models`）。Runtime 自己的状态目录是可丢弃的
    本地缓冲，不是权威副本。

    Runtime 的 workspace 与状态目录也不落库，而是由 provider 的配置按 project_id 与
    conversation_id 确定性推导出来。等到 provisioning 不再确定性（比如换成远程沙箱，地址由
    沙箱侧分配）时，再把地址落到这张表上。
    """

    # 同时就是 AG-UI 的 threadId 和 Agent Runtime 的 conversation_id：一个会话在三处是同一个
    # 标识，中间没有映射表。
    id = models.UUIDField(verbose_name="会话 ID", primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        "projects.Project",
        verbose_name="所属项目",
        on_delete=models.CASCADE,
        related_name="conversations",
    )
    # 对外露出的是它而不是上面的 UUID：URL 里 `/conversations/3/` 比一串 36 位的十六进制好认、
    # 好念、也好在日志和工单里对齐。UUID 仍然是这个会话的身份，只是不必让人去读它。
    number = models.PositiveIntegerField(verbose_name="会话序号")

    # Runtime 回写状态用的 token 里带着这个值，吊销就 +1，于是之前签发的全部作废。
    # token 本身没有过期时间——一个 Runtime 可能在两轮对话之间空转很久，让 token 自己过期只会把
    # 「暂停的会话」变成「丢掉的会话」——所以吊销必须是显式的，这个字段就是那个开关。它存在的
    # 理由是本服务并不能真的保证「一个会话只有一个 Runtime 在写」：进程句柄只在内存里，重启之后
    # 上一代残留的 Runtime 手里那张 token 依然有效。
    state_epoch = models.PositiveIntegerField(verbose_name="状态回写授权代次", default=1)

    # 会话的生命周期就这一个字段：null 表示还活着（live），有值表示已经结束。
    #
    # 之所以落库，而不是拿「当前有没有 Runtime 在跑」当作 live：Runtime 是可丢弃的，进程句柄
    # 只在内存里（见 local provider 的注释），本服务一重启就全没了。用它当 live 的话，同一个
    # 会话会因为一次无关的重启从 live 变成非 live，而下一轮对话又会把它变回来——这种会自己反复
    # 翻转的状态没法当契约用，也没法回答「这个会话是不是已经被用户结束了」。
    closed_at = models.DateTimeField(verbose_name="结束时间", null=True, default=None)

    tenant_id = tenant_id_field_factory(db_index=False)

    objects = ConversationManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "number"], name="uniq_conversation_number_per_project"),
        ]
        indexes = [models.Index(fields=["project", "-created_at"])]

    @property
    def is_live(self) -> bool:
        """这个会话是否还活着，也就是还能不能继续推进。"""
        return self.closed_at is None


class ConversationUserMessageQuerySet(models.QuerySet["ConversationUserMessage"]):
    """ConversationUserMessage 的纯查询集。"""

    def latest_first(self, conversation_id: UUID) -> ConversationUserMessageQuerySet:
        """按写入先后倒序返回指定会话的用户消息，最新一条在前。"""
        return self.filter(conversation_id=conversation_id).order_by("-id")


class ConversationUserMessageManager(models.Manager["ConversationUserMessage"]):
    """保存用户输入及创建时的 UI event 游标。"""

    def get_queryset(self) -> ConversationUserMessageQuerySet:
        return ConversationUserMessageQuerySet(self.model, using=self._db)

    def latest_first(self, conversation_id: UUID) -> ConversationUserMessageQuerySet:
        """按写入先后倒序返回指定会话的用户消息，最新一条在前。"""
        return self.get_queryset().latest_first(conversation_id)

    def create_for_conversation(
        self,
        conversation: Conversation,
        *,
        content: str,
        run_id: str | None = None,
        attachment_ids: Sequence[uuid.UUID] = (),
        pending_delivery: bool = False,
    ) -> ConversationUserMessage:
        """在同一个事务里固定用户输入的位置、保存原文，并把附件绑定到这条输入上。

        :param conversation: 输入所属的会话。
        :param content: 用户输入原文，只带附件时可以为空串。
        :param run_id: 即将用来提交这条输入的 run，由调用方在请求 Runtime 之前生成。
        :param attachment_ids: 本轮引用的附件，必须属于这个会话且尚未被任何一轮使用。
        :param pending_delivery: 是否等待服务端后台异步发送给 Runtime；仅后台创建的消息为 ``True``。
        :return: 带租户、所有者和 after_seq 的消息；空事件频道使用游标 0。
        :raises APIError: ATTACHMENT_NOT_FOUND 或 ATTACHMENT_ALREADY_USED，见 select_unsent。
        """
        with transaction.atomic():
            # 与 state.append_records 使用同一把会话行锁，避免读游标和创建消息之间插入事件。
            locked = Conversation.objects.select_for_update().get(pk=conversation.pk)

            # 调用方在拉起 Runtime 之前已经查过一遍，这里在锁下复查：两轮并发抢同一个附件时，
            # 只有先拿到行锁的那一轮能绑上，另一轮在这里看到它已被占用。
            ConversationAttachment.objects.select_for_update().select_unsent(locked, attachment_ids)

            # 按联合索引的顺序取第一条即可得到最大 seq，无需取回完整事件内容。
            after_seq = (
                ConversationUiEvent.objects.filter(conversation=locked)
                .order_by("-seq")
                .values_list("seq", flat=True)
                .first()
            )
            message = self.create(
                conversation=locked,
                content=content,
                run_id=run_id,
                after_seq=after_seq or 0,
                pending_delivery=pending_delivery,
                tenant_id=locked.tenant_id,
                owner=locked.owner,
            )
            # 逐个记下它在本轮里的位置：模型按 attachment_ids 的顺序看附件，历史也得按这个顺序展示，
            # 上传先后可能因为并发上传而与之不同。一轮最多几个，逐行更新的开销可以忽略。
            for position, attachment_id in enumerate(attachment_ids):
                ConversationAttachment.objects.filter(id=attachment_id).update(user_message=message, position=position)

            return message


class ConversationUserMessage(OwnerTimestampedModel):
    """用户提交的原始输入，独立于模型内部记录；普通消息被 Runtime 明确拒绝时删除，后台消息保留并记录失败原因。"""

    DELIVERY_ERROR_MAX_LENGTH = 2000
    DEFAULT_DELIVERY_FAILED_MESSAGE = "Failed to send the message to the Agent Runtime."

    conversation = models.ForeignKey(
        Conversation,
        verbose_name="所属会话",
        on_delete=models.CASCADE,
        related_name="user_messages",
    )
    # 发送前随消息一起写入，普通消息被 Runtime 拒绝时连同消息删除。不参与历史定位，但它是「这一轮属于这个会话」
    # 的凭据：stop_run 靠它校验客户端传来的 run_id 的归属，所以不能删，也不能改成可由客户端补写。
    run_id = models.CharField(verbose_name="接受该输入的 run", max_length=64, null=True, default=None)
    content = models.TextField(verbose_name="用户输入原文")
    after_seq = models.PositiveIntegerField(verbose_name="插入位置之前的 UI event 序号", default=0)
    # 仅「从一句话创建项目」等服务端后台发送场景初始为 True；接受、放弃或明确失败后置为 False。
    # 业务语义上仅同一会话最新一条消息的 pending_delivery 有效：被新消息取代或结果不确定的旧行
    # 可能保留 True，读路径（delivery.hint / delivery.state）一律只检查最新一条消息。
    pending_delivery = models.BooleanField(verbose_name="是否等待服务端后台发送", default=False)
    delivery_error = models.TextField(verbose_name="后台发送失败原因", blank=True, default="")
    tenant_id = tenant_id_field_factory(db_index=False)

    objects = ConversationUserMessageManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["conversation", "run_id"], name="uniq_conversation_user_run"),
        ]
        indexes = [models.Index(fields=["conversation", "after_seq", "id"])]

    async def clear_pending_delivery(self) -> bool:
        """Clear ``pending_delivery`` on this message without touching its content or history order.

        Used both when the Runtime accepts the turn and when delivery is abandoned (e.g. the
        conversation was closed or the project was deleted). Uses a conditional update so a
        message that already reached a terminal delivery state is never overwritten.

        :return: ``True`` if this call transitioned the row out of ``pending_delivery``.
        """
        changed = (
            await type(self)
            .objects.filter(pk=self.pk, pending_delivery=True)
            .aupdate(pending_delivery=False, delivery_error="", updated_at=timezone.now())
        )
        if changed:
            self.pending_delivery = False
            self.delivery_error = ""
        return bool(changed)

    async def mark_delivery_failed(self, error: str = DEFAULT_DELIVERY_FAILED_MESSAGE) -> bool:
        """Clear ``pending_delivery`` and store a user-safe failure reason if still pending.

        :param error: User-safe failure description; truncated to :attr:`DELIVERY_ERROR_MAX_LENGTH`.
        :return: ``True`` if this call transitioned the row out of ``pending_delivery``.
        """
        truncated = error[: self.DELIVERY_ERROR_MAX_LENGTH]
        changed = (
            await type(self)
            .objects.filter(pk=self.pk, pending_delivery=True)
            .aupdate(
                pending_delivery=False,
                delivery_error=truncated,
                updated_at=timezone.now(),
            )
        )
        if changed:
            self.pending_delivery = False
            self.delivery_error = truncated
        return bool(changed)

    async def record_delivery_failure(self, error: str = DEFAULT_DELIVERY_FAILED_MESSAGE) -> None:
        """Best-effort variant of :meth:`mark_delivery_failed` that logs DB errors instead of raising.

        Intended for exception or cancellation handlers so a secondary database error never masks
        the original failure or aborts outer cleanup.

        :param error: User-safe failure description.
        """
        try:
            await self.mark_delivery_failed(error)
        except Exception:
            logger.exception("Recording delivery failure for user message %s failed", self.pk)


class ConversationAttachmentQuerySet(models.QuerySet["ConversationAttachment"]):
    """会话附件的查询。"""

    def in_input_order(self) -> ConversationAttachmentQuerySet:
        """Order attachments the way they were sent with their turn."""
        return self.order_by("position")

    def select_unsent(
        self, conversation: Conversation, attachment_ids: Sequence[uuid.UUID]
    ) -> list[ConversationAttachment]:
        """Return the attachments a turn refers to, in order, having checked they can be sent with it.

        :raises APIError: ATTACHMENT_NOT_FOUND if one is not the conversation's,
            ATTACHMENT_ALREADY_USED if one was already sent with another turn.
        """
        found: dict[uuid.UUID, ConversationAttachment] = {
            attachment.id: attachment for attachment in self.filter(conversation=conversation, id__in=attachment_ids)
        }
        if any(attachment_id not in found for attachment_id in attachment_ids):
            raise error_codes.ATTACHMENT_NOT_FOUND

        attachments = [found[attachment_id] for attachment_id in attachment_ids]

        # 一个附件只随一轮发出：再发一次，同一份内容会以两条用户输入的身份进上下文。
        if any(attachment.user_message_id is not None for attachment in attachments):
            raise error_codes.ATTACHMENT_ALREADY_USED

        return attachments


class ConversationAttachment(OwnerTimestampedModel):
    """用户在会话里上传的一个文件：字节在 blob 存储里，这里只记元数据和它放在哪。

    上传和发送是两步：前端粘贴即上传，拿到 ID，发起一轮对话时再引用。还没被引用的附件
    user_message 为空。

    backend 与 config 记在行上而不是每次从配置推，理由同 ConversationContextVersion：部署改了
    存储配置之后，已经写出去的附件还找得回来。
    """

    id = models.UUIDField(verbose_name="附件 ID", primary_key=True, default=uuid.uuid4, editable=False)
    conversation = models.ForeignKey(
        Conversation,
        verbose_name="所属会话",
        on_delete=models.CASCADE,
        related_name="attachments",
    )
    # SET_NULL 而不是 CASCADE：Runtime 拒绝一轮时会删掉那条输入，附件应当回到未使用状态，
    # 让用户原样重发，而不是跟着消失。
    user_message = models.ForeignKey(
        ConversationUserMessage,
        verbose_name="引用它的用户输入",
        on_delete=models.SET_NULL,
        null=True,
        default=None,
        related_name="attachments",
    )
    position = models.PositiveSmallIntegerField(verbose_name="在所属输入中的位置", default=0)
    filename = models.CharField(verbose_name="原始文件名", max_length=255)
    # 小写、带点，如 ".csv"；文件名没有可用扩展名时为空串。存储路径也带着它，一眼能看出是什么文件。
    extension = models.CharField(verbose_name="原始扩展名", max_length=17, default="")
    # 按内容识别为主、扩展名为辅，不取客户端声明的 Content-Type。
    mime_type = models.CharField(verbose_name="文件类型", max_length=128)
    size = models.PositiveIntegerField(verbose_name="字节数")
    sha256 = models.CharField(verbose_name="内容摘要", max_length=64)
    # 当前支持 host_tmp_path 与 bk_repo，实际取值校验由 make_blob_store 负责。
    backend = models.CharField(verbose_name="存储引擎", max_length=32)
    config = models.JSONField(verbose_name="存储引擎配置", default=dict)
    tenant_id = tenant_id_field_factory(db_index=False)

    objects = ConversationAttachmentQuerySet.as_manager()

    class Meta:
        indexes = [models.Index(fields=["conversation", "created_at"])]

    def get_blob_store(self) -> BlobStore:
        """构造这张附件实际存放位置的 blob 存储。

        :return: 已校验的 blob 存储。
        :raises StorageConfigurationError: 引擎未知或配置结构不对。
        """
        return make_blob_store(self.backend, self.config)
