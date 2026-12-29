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

"""Pure read-only ``delivery_hint`` resolution for a pre-persisted user message."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from app_spark_api.agent.conversations.entities import DeliveryHint
from app_spark_api.agent.conversations.state_models import ConversationUiEvent

if TYPE_CHECKING:
    from app_spark_api.agent.conversations.models import Conversation, ConversationUserMessage
    from app_spark_api.agent.runtime import RuntimeHealth

# 后台消息从创建到被 Runtime 确认接受的最长等待窗口；超期后读接口只读返回 unconfirmed。
DELIVERY_TIMEOUT = timedelta(minutes=6)


async def resolve_delivery_hint(
    conversation: Conversation,
    latest_message: ConversationUserMessage | None,
    *,
    health: RuntimeHealth | None,
    now: datetime,
) -> DeliveryHint | None:
    """Derive the read-only delivery hint for ``latest_message`` without writing to the database.

    :param conversation: Conversation being inspected.
    :param latest_message: Most recently persisted :class:`ConversationUserMessage`, if any.
    :param health: Snapshot from ``/health`` when a live Runtime was reachable, else ``None``.
    :param now: Reference timestamp for comparing against :data:`DELIVERY_TIMEOUT`.
    :return: ``DeliveryHint.SENDING``, ``DeliveryHint.UNCONFIRMED``, or ``None``.
    """
    if not conversation.is_live or latest_message is None or not latest_message.pending_delivery:
        return None

    # Runtime 已在跑这一轮，或者这一轮已有事件回写落库，说明消息已被接收，无需再展示待发送提示。
    if health is not None and health.running and health.run_id == latest_message.run_id:
        return None

    if (
        latest_message.run_id is not None
        and await ConversationUiEvent.objects.for_run(conversation.id, latest_message.run_id).aexists()
    ):
        return None

    if now - latest_message.created_at >= DELIVERY_TIMEOUT:
        return DeliveryHint.UNCONFIRMED
    return DeliveryHint.SENDING
