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

"""检查点：一个会话推到 Project 仓库里的提交，冷启动时据此把工作区文件放回去。

Runtime 把 commit 和钉住它的 tag 都推到远端之后才上报，所以一行检查点存在，就说明那份代码在
远端可达，可以直接用来恢复。

检查点和会话上下文是脱钩的。工作区属于 Project，会被多个会话接着开发，远端分支又只能快进，
所以冷启动时工作区最终落在远端分支的最新提交上。没改文件的轮次不产生检查点，
context_version 只记录这次提交在会话中的位置。可发布版本就是仍保留的完整检查点，
回收后不能再发布，远端 tag 仍保留。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import attrs
from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import transaction

from app_spark_api.agent.conversations.models import Conversation
from app_spark_api.agent.conversations.state_models import (
    ConversationCheckpoint,
    ConversationContextVersion,
    SummaryStatus,
)

if TYPE_CHECKING:
    from uuid import UUID

logger = logging.getLogger(__name__)


@attrs.frozen
class Reclaimed:
    """一次回收各拿走了多少东西。

    :param checkpoints: 删掉的检查点数。
    :param versions: 删掉的上下文版本数。
    """

    checkpoints: int = 0
    versions: int = 0


def versions_kept() -> int:
    """一个会话保留多少个最近的上下文版本。"""
    # 至少保留 1 个作为冷启动所使用的上下文
    return max(1, int(settings.AGENT_CONTEXT_VERSIONS_KEPT))


def checkpoints_kept() -> int:
    """一个会话保留多少个最近的检查点。

    同样抬到至少 1：一个检查点都不留，等于关掉工作区恢复。
    """
    return max(1, int(settings.AGENT_CHECKPOINTS_KEPT))


def record(
    conversation_id: UUID,
    *,
    run_id: str,
    commit: str,
    tag: str,
    context_version: int,
    completed: bool,
    log_seq: int,
    ui_event_seq: int,
    state_epoch: int,
    summary_status: str = SummaryStatus.UNAVAILABLE,
) -> None:
    """登记一个已经到达远端的检查点。同一个 commit 重复上报时更新原行。"""

    # 和回收拿同一把会话锁：回收要按顺序挑出最老的几个删掉，不能和这里的写入交错。
    with transaction.atomic():
        _lock_conversation(conversation_id)
        defaults = {
            "run_id": run_id,
            "tag": tag,
            "context_version": context_version,
            "completed": completed,
            "log_seq": log_seq,
            "ui_event_seq": ui_event_seq,
            "state_epoch": state_epoch,
        }
        # 只有新版本才进入生成中。重复登记不能重置已完成的摘要，也不能给旧版本补发任务。
        initial_status = summary_status if completed else SummaryStatus.UNAVAILABLE
        ConversationCheckpoint.objects.update_or_create(
            conversation_id=conversation_id,
            commit=commit,
            defaults=defaults,
            create_defaults={**defaults, "summary_status": initial_status},
        )
        # 归档和登记没有先后保证。登记后立刻裁到保留数，避免先归档再登记时多留一条。
        _reclaim_checkpoints(conversation_id)


async def afinish_summary(conversation_id: UUID, commit: str, summary: str | None) -> None:
    """只接收本会话指定提交的首份摘要结果，生成失败时记为无摘要。"""

    # 不按最新版本查找，也不重建已回收的检查点。条件更新让乱序和重复回写都不影响其他版本。
    updated = await ConversationCheckpoint.objects.filter(
        conversation_id=conversation_id,
        commit=commit,
        completed=True,
        summary_status=SummaryStatus.GENERATING,
    ).aupdate(
        summary=summary or "",
        summary_status=SummaryStatus.READY if summary else SummaryStatus.UNAVAILABLE,
    )

    # 摘要生成失败回写为空时打一条 warning，方便直接从 API 日志看到。
    if updated and not summary:
        logger.warning("Checkpoint summary unavailable for conversation %s commit %s", conversation_id, commit)


def latest(conversation_id: Any) -> ConversationCheckpoint | None:
    """返回这个会话最新的检查点，也就是冷启动时用来恢复工作区的那一个。

    「最新」指最后登记的那个，见 :meth:`ConversationCheckpointQuerySet.newest_first`。

    :param conversation_id: 要恢复的会话。
    :return: 检查点行，没有则 ``None``。
    """
    return ConversationCheckpoint.objects.newest_first(conversation_id).first()


def reclaim(conversation_id: Any) -> Reclaimed:
    """把一个会话攒下的历史裁回保留策略允许的范围。

    检查点和上下文版本各自只留最近 N 个，互不牵制：检查点不引用上下文版本，冷启动也只读最新一版
    上下文。

    :param conversation_id: 要回收的会话。
    :return: 这次各删掉了多少。
    """
    with transaction.atomic():
        _lock_conversation(conversation_id)
        return Reclaimed(
            checkpoints=_reclaim_checkpoints(conversation_id),
            versions=_reclaim_versions(conversation_id),
        )


def _lock_conversation(conversation_id: Any) -> None:
    """锁住会话，避免同一会话的检查点登记和回收同时进行。"""

    Conversation.objects.select_for_update().only("pk").get(pk=conversation_id)


def _reclaim_checkpoints(conversation_id: Any) -> int:
    """删掉排在最近 N 个之外的检查点。

    排序和 :func:`latest` 一致，所以留下的永远是最后登记的那几个，冷启动要用的那一个必然在内。

    :param conversation_id: 要回收的会话。
    :return: 删掉的检查点数。
    """
    doomed = list(
        ConversationCheckpoint.objects.newest_first(conversation_id).values_list("pk", flat=True)[checkpoints_kept() :]
    )
    if not doomed:
        return 0

    ConversationCheckpoint.objects.filter(pk__in=doomed).delete()
    logger.info("Reclaimed %d checkpoint(s) of conversation %s", len(doomed), conversation_id)
    return len(doomed)


def _reclaim_versions(conversation_id: Any) -> int:
    """删掉不在最近 N 版之内的上下文版本。

    先删行再删 blob。反过来的话，一次失败的远端删除会留下一行指向已经不存在的文档，而那正好是
    冷启动最没法处理的状态——行说有，读出来没有。孤儿 blob 只是占空间。

    :param conversation_id: 要回收的会话。
    :return: 删掉的版本数。
    """
    # 版本号降序取前 N 个，所以 recent 的第一个就是最新那一版，也就是 load_context 会读的那一
    # 版。versions_kept() 被抬到至少 1，它必然落在这个集合里——「最新版永远不会被回收」这个不变
    # 量就是这么来的，不需要再额外挡一道。
    recent = set(
        ConversationContextVersion.objects.filter(conversation_id=conversation_id)
        .order_by("-context_version")
        .values_list("context_version", flat=True)[: versions_kept()]
    )
    doomed = list(
        ConversationContextVersion.objects.filter(conversation_id=conversation_id).exclude(context_version__in=recent)
    )
    if not doomed:
        return 0

    ConversationContextVersion.objects.filter(pk__in=[row.pk for row in doomed]).delete()
    for row in doomed:
        try:
            row.get_blob_store().delete()
        except Exception:
            # 每种失败的处理都一样：行已经没了，没人能再够到这个 blob；留着只是占空间。
            logger.exception(
                "Could not delete the blob of context version %d of conversation %s",
                row.context_version,
                conversation_id,
            )
    logger.info("Reclaimed %d context version(s) of conversation %s", len(doomed), conversation_id)
    return len(doomed)


def reclaim_quietly(conversation_id: Any) -> None:
    """回收过期的检查点与上下文版本，失败只记日志。

    给归档路径用：上下文这时已经写完了，把清理的失败变成这次写入的失败，只会让 Runtime 去重推一
    份已经存好的文档。

    挂在归档路径上，是因为「又推了一版上下文」正是历史开始变长的那一刻，也是唯一一个每轮都必然
    经过、又不在 SSE 流上的位置。

    :param conversation_id: 要回收的会话。
    """
    try:
        reclaim(conversation_id)
    except Exception:
        # 清理的任何失败都不该让一次成功的归档变成失败。
        logger.exception("Could not reclaim the old state of conversation %s", conversation_id)


arecord = sync_to_async(record)
alatest = sync_to_async(latest)
