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

"""In-memory Agent Runtime provider, client, and run fakes shared by unit tests."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from app_spark_api.agent.conversations import services
from app_spark_api.agent.runtime import AgentRuntimeHandle, RuntimeHealth

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence

    import pytest

HANDLE = AgentRuntimeHandle(conversation_id="c", base_url="http://127.0.0.1:1", runtime_token="t")
HEALTH = RuntimeHealth(
    model="fake:write-file",
    conversation_id=None,
    context_version=0,
    log_seq=0,
    ui_event_seq=0,
    running=True,
    dev_server_status="ready",
)


class FakeRun:
    """In-memory stand-in for :class:`~app_spark_api.agent.runtime.AgentRun`."""

    def __init__(
        self,
        chunks: list[bytes] | None = None,
        error: Exception | None = None,
        pause: float = 0,
        *,
        run_id: str = "run-1",
        close_error: Exception | None = None,
    ) -> None:
        self.run_id = run_id
        self.chunks = chunks or []
        self.error = error
        # How long the Agent stays silent before each chunk, like a long tool call.
        self.pause = pause
        self._close_error = close_error
        self.closed = False
        self.close_count = 0

    async def aiter_bytes(self) -> AsyncGenerator[bytes]:
        try:
            for chunk in self.chunks:
                await asyncio.sleep(self.pause)
                yield chunk
            if self.error is not None:
                raise self.error
        finally:
            await self.aclose()

    async def aclose(self) -> None:
        self.closed = True
        self.close_count += 1
        if self._close_error is not None:
            raise self._close_error


class FakeProvider:
    """In-memory stand-in for an Agent Runtime provider that records every call."""

    def __init__(self, *, handle: AgentRuntimeHandle | None = HANDLE) -> None:
        self.handle: AgentRuntimeHandle | None = handle
        self.replacing: bool = False
        self.peek_calls: list[str] = []
        self.on_peek: Callable[[str], Awaitable[None]] | None = None
        self.ensure_calls: list[dict[str, Any]] = []
        self.extended: list[str] = []
        self.extend_error: Exception | None = None
        self.terminated: list[str] = []

    async def peek(self, conversation_id: str) -> AgentRuntimeHandle | None:
        self.peek_calls.append(conversation_id)
        if self.on_peek is not None:
            await self.on_peek(conversation_id)
        return self.handle

    async def ensure(self, **kwargs: Any) -> AgentRuntimeHandle:
        self.ensure_calls.append(kwargs)
        if self.handle is not None:
            return self.handle
        return AgentRuntimeHandle(
            conversation_id=kwargs["conversation_id"],
            base_url="http://127.0.0.1:1",
            runtime_token="t",
        )

    async def needs_replacement(self, conversation_id: str) -> bool:
        return self.replacing

    async def extend_lifetime(self, conversation_id: str) -> None:
        if self.extend_error is not None:
            raise self.extend_error
        self.extended.append(conversation_id)

    async def terminate(self, conversation_id: str) -> None:
        self.terminated.append(conversation_id)


class FakeClient:
    """Stand-in for ``AgentRuntimeClient``; supports class-level config or a bound :class:`FakeAgentRuntime`."""

    health_error: Exception | None = None
    answer: RuntimeHealth = HEALTH
    # What POST /runs/{id}/stop answers, and the run ids it was asked to stop.
    stop_accepted: bool = True
    stopped: list[str] = []
    # What GET /runs/{id}/stream answers, and the run ids it was asked to attach to.
    attached_run: FakeRun | None = None
    attached: list[str] = []

    def __init__(
        self,
        handle: AgentRuntimeHandle,
        *,
        runtime: FakeAgentRuntime | None = None,
        **_kwargs: Any,
    ) -> None:
        self.handle = handle
        self._runtime = runtime

    async def health(self) -> RuntimeHealth:
        if self._runtime is not None:
            return self._runtime.next_health()
        if self.health_error is not None:
            raise self.health_error
        return self.answer

    async def stop_run(self, run_id: str) -> bool:
        if self._runtime is not None:
            self._runtime.stopped.append(run_id)
            return self._runtime.stop_accepted
        self.stopped.append(run_id)
        return self.stop_accepted

    async def attach_run(self, run_id: str) -> FakeRun | None:
        if self._runtime is not None:
            self._runtime.attached.append(run_id)
            return self._runtime.attached_run
        self.attached.append(run_id)
        return self.attached_run


class FakeAgentRuntime:
    """Isolated per-test Agent Runtime fake combining :class:`FakeProvider` and :class:`FakeClient`.

    Use via the ``fake_agent_runtime`` fixture in ``tests/conftest.py``::

        async def test_example(conversation, fake_agent_runtime):
            fake_agent_runtime.set_cold()
            state = await services.get_state(conversation)
            assert state.running is False
    """

    def __init__(
        self,
        *,
        handle: AgentRuntimeHandle | None = HANDLE,
        health: RuntimeHealth = HEALTH,
    ) -> None:
        self.provider = FakeProvider(handle=handle)
        self.health: RuntimeHealth = health
        self.health_error: Exception | None = None
        self.health_outcomes: list[RuntimeHealth | Exception] = []
        self.health_calls: int = 0
        self.stop_accepted: bool = True
        self.stopped: list[str] = []
        self.attached_run: FakeRun | None = FakeRun([b'data: {"type":"RUN_FINISHED"}\n\n'])
        self.attached: list[str] = []

    def set_cold(self) -> None:
        """Simulate no live Runtime (``provider.peek`` returns ``None``)."""
        self.provider.handle = None

    def set_health(
        self,
        health: RuntimeHealth | Exception,
        *,
        handle: AgentRuntimeHandle | None = HANDLE,
    ) -> None:
        """Configure a live Runtime handle and a static ``/health`` answer or error."""
        self.provider.handle = handle
        self.health_outcomes.clear()
        self.health_calls = 0
        if isinstance(health, Exception):
            self.health_error = health
        else:
            self.health_error = None
            self.health = health

    def set_health_sequence(
        self,
        outcomes: Sequence[RuntimeHealth | Exception],
        *,
        handle: AgentRuntimeHandle | None = HANDLE,
    ) -> None:
        """Configure sequential ``/health`` responses/errors (for retry and degradation tests)."""
        self.provider.handle = handle
        self.health_error = None
        self.health_outcomes = list(outcomes)
        self.health_calls = 0

    def next_health(self) -> RuntimeHealth:
        """Return the next configured health outcome or raise the configured error."""
        idx = self.health_calls
        self.health_calls += 1
        if self.health_outcomes:
            outcome = self.health_outcomes[idx]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        if self.health_error is not None:
            raise self.health_error
        return self.health

    def make_client(self, handle: AgentRuntimeHandle, **kwargs: Any) -> FakeClient:
        """Build a :class:`FakeClient` bound to this isolated runtime fake."""
        return FakeClient(handle, runtime=self, **kwargs)

    @classmethod
    def install(cls, monkeypatch: pytest.MonkeyPatch) -> FakeAgentRuntime:
        """Patch ``services`` to use a fresh :class:`FakeAgentRuntime` for the current test."""
        runtime = cls()
        monkeypatch.setattr(services, "get_agent_runtime_provider", lambda: runtime.provider)
        monkeypatch.setattr(services, "AgentRuntimeClient", runtime.make_client)
        return runtime


def install_fake_provider(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    """Point the conversation service at a fresh FakeProvider and class-configured FakeClient."""
    fake = FakeProvider()
    monkeypatch.setattr(services, "get_agent_runtime_provider", lambda: fake)
    monkeypatch.setattr(services, "AgentRuntimeClient", FakeClient)
    monkeypatch.setattr(FakeClient, "health_error", None)
    monkeypatch.setattr(FakeClient, "answer", HEALTH)
    monkeypatch.setattr(FakeClient, "stop_accepted", True)
    monkeypatch.setattr(FakeClient, "stopped", [])
    monkeypatch.setattr(FakeClient, "attached_run", FakeRun([b'data: {"type":"RUN_FINISHED"}\n\n']))
    monkeypatch.setattr(FakeClient, "attached", [])
    return fake
