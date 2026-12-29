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

"""Unit tests for the ASGI lifespan shutdown wrapper in :mod:`app_spark_api.asgi`."""

from __future__ import annotations

from typing import Any

from app_spark_api import asgi
from app_spark_api.agent.conversations.delivery import deliverer as delivery


async def test_asgi_lifespan_startup_and_shutdown_drains_message_deliveries(monkeypatch):
    drained_grace_seconds: list[float | None] = []

    async def fake_drain(*, grace_seconds: float | None = None) -> None:
        drained_grace_seconds.append(grace_seconds)

    monkeypatch.setattr(delivery, "drain_message_deliveries", fake_drain)

    incoming = iter([{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}])
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return next(incoming)

    async def send(event: dict[str, Any]) -> None:
        sent.append(event)

    await asgi.application({"type": "lifespan"}, receive, send)

    assert drained_grace_seconds == [asgi.DELIVERY_SHUTDOWN_DRAIN_SECONDS]
    assert sent == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]


async def test_asgi_lifespan_shutdown_completes_even_if_drain_raises(monkeypatch, caplog):
    async def broken_drain(*, grace_seconds: float | None = None) -> None:
        raise RuntimeError("drain boom")

    monkeypatch.setattr(delivery, "drain_message_deliveries", broken_drain)

    incoming = iter([{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}])
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return next(incoming)

    async def send(event: dict[str, Any]) -> None:
        sent.append(event)

    with caplog.at_level("ERROR", logger=asgi.__name__):
        await asgi.application({"type": "lifespan"}, receive, send)

    assert sent == [
        {"type": "lifespan.startup.complete"},
        {"type": "lifespan.shutdown.complete"},
    ]
    assert any("Draining in-process message deliveries" in rec.message for rec in caplog.records)


async def test_asgi_forwards_non_lifespan_scopes_to_django(monkeypatch):
    forwarded: list[dict[str, Any]] = []

    async def fake_django(scope: dict[str, Any], receive: Any, send: Any) -> None:
        forwarded.append(scope)

    monkeypatch.setattr(asgi, "_django_application", fake_django)

    scope = {"type": "http", "path": "/api/projects/"}

    async def noop_receive() -> dict[str, Any]:
        return {}

    async def noop_send(_event: dict[str, Any]) -> None:
        return None

    await asgi.application(scope, noop_receive, noop_send)

    assert forwarded == [scope]
