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

"""Read-only delivery state queries and guards shared by conversation API and lifecycle."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.utils import timezone

from app_spark_api.agent.conversations import services
from app_spark_api.agent.conversations.delivery.hint import resolve_delivery_hint
from app_spark_api.agent.conversations.entities import DeliveryHint
from app_spark_api.agent.conversations.models import ConversationUserMessage
from app_spark_api.agent.conversations.state_models import ConversationCheckpoint, ConversationUiEvent

if TYPE_CHECKING:
    from app_spark_api.agent.conversations.models import Conversation


async def is_delivery_pending(conversation: Conversation) -> bool:
    """Return whether ``conversation`` has a background message delivery still within its sending window.

    Purely read-only and shares the exact resolution logic with
    :func:`~app_spark_api.agent.conversations.services.get_state`, while short-circuiting without
    touching the Runtime when the latest user message is not pending.

    :param conversation: Conversation to check.
    :return: ``True`` only when the resolved ``delivery_hint`` is ``DeliveryHint.SENDING``.
    """
    if not conversation.is_live:
        return False

    latest_message = await ConversationUserMessage.objects.latest_first(conversation.id).afirst()
    if latest_message is None or not latest_message.pending_delivery:
        return False

    health = await services.inspect_runtime(conversation)
    hint = await resolve_delivery_hint(
        conversation,
        latest_message,
        health=health,
        now=timezone.now(),
    )
    return hint == DeliveryHint.SENDING


async def is_awaiting_initial_workspace_delivery(conversation: Conversation) -> bool:
    """Return whether ``conversation`` is still waiting on the first delivery of an empty project.

    Used by :func:`~app_spark_api.agent.conversations.lifecycle.start.start_preview` to answer
    ``no_project`` without racing the background task that is booting the project's first Runtime.
    Projects that already have a saved checkpoint, or conversations that have already produced
    replicated UI events, are never intercepted here even if another background delivery is in
    flight.

    :param conversation: Live conversation whose workspace preview is being requested.
    :return: ``True`` only when a background delivery is still ``sending`` and neither the project
        nor this conversation has any workspace history yet.
    """
    if not await is_delivery_pending(conversation):
        return False

    if await ConversationCheckpoint.objects.for_project(conversation.project_id).aexists():
        return False

    return not await ConversationUiEvent.objects.for_conversation(conversation.id).aexists()
