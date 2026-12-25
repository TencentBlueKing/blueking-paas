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

"""
ASGI config for app_spark_api project.

It exposes the ASGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/6.1/howto/deployment/asgi/
"""

from __future__ import annotations

import logging
import os
from typing import TYPE_CHECKING, Any

from django.core.asgi import get_asgi_application

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "app_spark_api.settings")

logger = logging.getLogger(__name__)

# uvicorn 停机顺序为：先等 HTTP 请求（--timeout-graceful-shutdown 40s），再发 lifespan.shutdown；
# lifespan 自身没有超时上限，这里必须设有限预算，确保 40s + 15s = 55s 远小于 K8s 的
# terminationGracePeriodSeconds（75s），为 local_process 的 atexit 回收留出余量。
DELIVERY_SHUTDOWN_DRAIN_SECONDS = 15.0

_django_application = get_asgi_application()


async def _handle_lifespan(
    receive: Callable[[], Awaitable[Mapping[str, Any]]],
    send: Callable[[Mapping[str, Any]], Awaitable[None]],
) -> None:
    """Handle ASGI lifespan events, draining in-process message deliveries on shutdown."""
    from app_spark_api.agent.conversations.delivery.deliverer import drain_message_deliveries

    while True:
        message = await receive()
        msg_type = message["type"]
        if msg_type == "lifespan.startup":
            await send({"type": "lifespan.startup.complete"})
        elif msg_type == "lifespan.shutdown":
            try:
                await drain_message_deliveries(grace_seconds=DELIVERY_SHUTDOWN_DRAIN_SECONDS)
            except Exception:
                logger.exception("Draining in-process message deliveries during ASGI shutdown failed")
            await send({"type": "lifespan.shutdown.complete"})
            return


async def application(
    scope: dict[str, Any],
    receive: Callable[[], Awaitable[Mapping[str, Any]]],
    send: Callable[[Mapping[str, Any]], Awaitable[None]],
) -> None:
    """ASGI entrypoint wrapping Django's HTTP handler with bounded lifespan shutdown draining."""
    if scope["type"] == "lifespan":
        await _handle_lifespan(receive, send)
        return
    await _django_application(scope, receive, send)
