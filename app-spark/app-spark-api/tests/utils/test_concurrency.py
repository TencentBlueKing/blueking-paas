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

import asyncio
import inspect
import warnings

import pytest
from ninja import NinjaAPI, Schema
from ninja.signature.utils import get_typed_signature
from ninja.testing import TestAsyncClient

from app_spark_api.utils import concurrency
from app_spark_api.utils.concurrency import complete_even_if_cancelled, uninterruptible


class _SampleNinjaPayload(Schema):
    count: int


class TestCompleteEvenIfCancelled:
    """Tests for :func:`complete_even_if_cancelled`, from basic invocation to cancellation edge cases."""

    async def test_runs_single_coroutine_and_returns_result(self):
        async def produce() -> int:
            await asyncio.sleep(0)
            return 42

        assert await complete_even_if_cancelled(produce()) == 42

    async def test_runs_multiple_coroutines_in_order_and_returns_tuple(self):
        order: list[str] = []

        async def first() -> str:
            order.append("first")
            await asyncio.sleep(0)
            return "a"

        async def second() -> int:
            order.append("second")
            return 2

        assert await complete_even_if_cancelled(first(), second()) == ("a", 2)
        assert order == ["first", "second"]

    async def test_propagates_error_and_closes_remaining_coroutines(self):
        async def boom() -> None:
            raise RuntimeError("step one failed")

        async def never_runs() -> str:
            return "unreachable"

        second = never_runs()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with pytest.raises(RuntimeError, match="step one failed"):
                await complete_even_if_cancelled(boom(), second)

        # Confirm the unstarted coroutine was closed without triggering a RuntimeWarning.
        assert second.cr_frame is None
        assert not any(issubclass(w.category, RuntimeWarning) for w in caught)

    async def test_completes_single_coroutine_when_caller_is_cancelled(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        finished = False

        async def critical_write() -> str:
            nonlocal finished
            entered.set()
            await release.wait()
            finished = True
            return "done"

        outer = asyncio.create_task(complete_even_if_cancelled(critical_write()))
        await entered.wait()
        outer.cancel()
        await asyncio.sleep(0)
        release.set()

        with pytest.raises(asyncio.CancelledError):
            await outer

        assert finished is True

    async def test_completes_all_coroutines_in_order_when_caller_is_cancelled(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        order: list[str] = []

        async def step_one() -> str:
            order.append("one-start")
            entered.set()
            await release.wait()
            order.append("one-end")
            return "first"

        async def step_two() -> str:
            order.append("two-start")
            await asyncio.sleep(0)
            order.append("two-end")
            return "second"

        outer = asyncio.create_task(complete_even_if_cancelled(step_one(), step_two()))
        await entered.wait()
        outer.cancel()
        await asyncio.sleep(0)
        release.set()

        with pytest.raises(asyncio.CancelledError):
            await outer

        assert order == ["one-start", "one-end", "two-start", "two-end"]

    async def test_logs_inner_exception_when_it_fails_after_caller_cancellation(
        self, caplog: pytest.LogCaptureFixture
    ):
        entered = asyncio.Event()
        release = asyncio.Event()

        async def fail_after_release() -> None:
            entered.set()
            await release.wait()
            raise RuntimeError("background write exploded")

        outer = asyncio.create_task(complete_even_if_cancelled(fail_after_release(), name="test.write"))
        await entered.wait()
        outer.cancel()
        await asyncio.sleep(0)
        release.set()

        with caplog.at_level("ERROR", logger=concurrency.__name__), pytest.raises(asyncio.CancelledError):
            await outer

        assert any(
            "test.write" in rec.message and "failed after caller cancellation" in rec.message for rec in caplog.records
        )

    async def test_cancels_inner_task_when_grace_seconds_expires(self, caplog: pytest.LogCaptureFixture):
        entered = asyncio.Event()
        inner_cancelled = False

        async def hang_forever() -> None:
            nonlocal inner_cancelled
            entered.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                inner_cancelled = True
                raise

        outer = asyncio.create_task(complete_even_if_cancelled(hang_forever(), grace_seconds=0.05, name="test.hang"))
        await entered.wait()
        outer.cancel()

        with caplog.at_level("ERROR", logger=concurrency.__name__), pytest.raises(asyncio.CancelledError):
            await outer

        assert inner_cancelled is True
        assert any("test.hang" in rec.message and "did not finish within" in rec.message for rec in caplog.records)

    async def test_waits_for_brief_cooperative_cleanup_after_grace_cancellation(
        self, caplog: pytest.LogCaptureFixture
    ):
        entered = asyncio.Event()
        cleanup_finished = False

        async def brief_cleanup() -> None:
            nonlocal cleanup_finished
            entered.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                await asyncio.sleep(0.01)
                cleanup_finished = True
                raise

        outer = asyncio.create_task(
            complete_even_if_cancelled(brief_cleanup(), grace_seconds=0.05, name="test.brief_cleanup")
        )
        await entered.wait()
        outer.cancel()

        with caplog.at_level("ERROR", logger=concurrency.__name__), pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(outer, timeout=1.0)

        assert cleanup_finished is True
        assert not any("detaching it" in rec.message for rec in caplog.records)
        assert not concurrency._DETACHED_TASKS

    async def test_detaches_inner_task_when_it_swallows_cancellation_and_blocks_in_cleanup(
        self, caplog: pytest.LogCaptureFixture
    ):
        entered = asyncio.Event()
        swallowed = asyncio.Event()
        release_cleanup = asyncio.Event()
        cleanup_exited = asyncio.Event()

        async def stubborn_cleanup() -> None:
            entered.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                # 模拟内部协程吞掉取消后仍长时间阻塞清理，外层必须按上限放弃等待而非无限挂起。
                swallowed.set()
                await release_cleanup.wait()
                cleanup_exited.set()
                raise RuntimeError("late cleanup exploded") from None

        outer = asyncio.create_task(
            complete_even_if_cancelled(stubborn_cleanup(), grace_seconds=0.05, name="test.stubborn")
        )
        await entered.wait()
        outer.cancel()

        with caplog.at_level("ERROR", logger=concurrency.__name__):
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(outer, timeout=1.0)

            assert swallowed.is_set()
            assert len(concurrency._DETACHED_TASKS) == 1
            assert any(
                "test.stubborn" in rec.message and "did not finish within" in rec.message for rec in caplog.records
            )
            assert any(
                "test.stubborn" in rec.message and "did not exit within" in rec.message for rec in caplog.records
            )

            # 释放已脱离的清理任务，验证完成回调仍能取回并记录其后续异常，同时释放强引用。
            release_cleanup.set()
            await asyncio.wait_for(cleanup_exited.wait(), timeout=1.0)
            # 让事件循环多跑几轮，确保内部任务结束并触发 add_done_callback。
            for _ in range(3):
                await asyncio.sleep(0)

        assert not concurrency._DETACHED_TASKS
        assert any(
            "test.stubborn" in rec.message and "failed after caller cancellation" in rec.message
            for rec in caplog.records
        )

    async def test_cancels_inner_task_on_second_cancellation(self):
        entered = asyncio.Event()
        inner_cancelled = asyncio.Event()

        async def slow_work() -> None:
            entered.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                inner_cancelled.set()
                raise

        outer = asyncio.create_task(complete_even_if_cancelled(slow_work(), grace_seconds=10.0))
        await entered.wait()
        # First cancel moves outer into the grace-drain wait; second cancel simulates forced shutdown.
        outer.cancel()
        await asyncio.sleep(0)
        outer.cancel()

        with pytest.raises(asyncio.CancelledError):
            await outer

        await asyncio.wait_for(inner_cancelled.wait(), timeout=1.0)

    async def test_propagates_inner_self_cancellation_without_error_log(self, caplog: pytest.LogCaptureFixture):
        async def self_cancel() -> None:
            raise asyncio.CancelledError

        with caplog.at_level("ERROR", logger=concurrency.__name__), pytest.raises(asyncio.CancelledError):
            await complete_even_if_cancelled(self_cancel(), name="test.self_cancel")

        assert caplog.records == []

    async def test_rejects_empty_coroutines_and_invalid_grace_seconds(self):
        with pytest.raises(TypeError, match="at least one coroutine"):
            await complete_even_if_cancelled()  # type: ignore[call-overload]

        async def noop() -> None:
            return None

        coro = noop()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with pytest.raises(ValueError, match="positive or None"):
                await complete_even_if_cancelled(coro, grace_seconds=0)

        assert inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED
        assert not any(issubclass(w.category, RuntimeWarning) for w in caught)


class TestUninterruptible:
    """Tests for :func:`uninterruptible` decorator usage, cancellation shielding, and metadata preservation."""

    async def test_bare_and_parameterized_forms_return_result_and_preserve_metadata(self):
        @uninterruptible
        async def bare(x: int) -> int:
            """Bare docstring."""
            await asyncio.sleep(0)
            return x * 2

        @uninterruptible(grace_seconds=5.0)
        async def parameterized(a: int, b: int) -> int:
            """Parameterized docstring."""
            await asyncio.sleep(0)
            return a + b

        assert await bare(21) == 42
        assert bare.__name__ == "bare"
        assert bare.__doc__ == "Bare docstring."

        assert await parameterized(2, 3) == 5
        assert parameterized.__name__ == "parameterized"
        assert parameterized.__doc__ == "Parameterized docstring."

    async def test_completes_wrapped_function_when_caller_is_cancelled(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        steps: list[str] = []

        @uninterruptible
        async def multi_step(label: str) -> str:
            steps.append(f"{label}-1")
            entered.set()
            await release.wait()
            steps.append(f"{label}-2")
            return label

        outer = asyncio.create_task(multi_step("create"))
        await entered.wait()
        outer.cancel()
        await asyncio.sleep(0)
        release.set()

        with pytest.raises(asyncio.CancelledError):
            await outer

        assert steps == ["create-1", "create-2"]

    async def test_enforces_grace_seconds_after_caller_cancellation(self, caplog: pytest.LogCaptureFixture):
        entered = asyncio.Event()
        inner_cancelled = False

        @uninterruptible(grace_seconds=0.05)
        async def stalled_view() -> None:
            nonlocal inner_cancelled
            entered.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                inner_cancelled = True
                raise

        outer = asyncio.create_task(stalled_view())
        await entered.wait()
        outer.cancel()

        with caplog.at_level("ERROR", logger=concurrency.__name__), pytest.raises(asyncio.CancelledError):
            await outer

        assert inner_cancelled is True
        assert any("stalled_view" in rec.message and "did not finish within" in rec.message for rec in caplog.records)

    def test_preserves_target_globals_and_signature_for_forward_ref_resolution(self):
        """Wrapped functions keep the caller module's __globals__ so django-ninja resolves PEP 563 annotations."""

        @uninterruptible
        async def endpoint(value: int, payload: _SampleNinjaPayload, *, flag: bool = False) -> int:
            return value if flag else payload.count

        @uninterruptible(grace_seconds=5.0)
        async def parameterized_endpoint(value: int, payload: _SampleNinjaPayload) -> int:
            return value + payload.count

        for wrapped in (endpoint, parameterized_endpoint):
            assert wrapped.__globals__ is globals()
            typed_sig = get_typed_signature(wrapped)
            assert typed_sig.parameters["payload"].annotation is _SampleNinjaPayload
            assert issubclass(typed_sig.parameters["payload"].annotation, Schema)
        assert list(inspect.signature(endpoint).parameters) == ["value", "payload", "flag"]

    async def test_django_ninja_registers_openapi_and_parses_schema_for_decorated_views(self):
        """End-to-end regression test against NinjaAPI routing, OpenAPI generation, and body parsing."""
        api = NinjaAPI()

        @api.post("/bare/{item_id}/")
        @uninterruptible
        async def bare_view(request, item_id: int, payload: _SampleNinjaPayload, scale: int = 1):
            return {"item_id": item_id, "total": payload.count * scale}

        @api.post("/bounded/{item_id}/")
        @uninterruptible(grace_seconds=5.0)
        async def bounded_view(request, item_id: int, payload: _SampleNinjaPayload):
            return {"item_id": item_id, "count": payload.count}

        schema = api.get_openapi_schema(path_prefix="/")
        assert "/bare/{item_id}/" in schema["paths"]
        assert "/bounded/{item_id}/" in schema["paths"]
        assert "_SampleNinjaPayload" in schema["components"]["schemas"]

        client = TestAsyncClient(api)
        bare_resp = await client.post("/bare/7/?scale=3", json={"count": 4})
        assert bare_resp.status_code == 200
        assert bare_resp.json() == {"item_id": 7, "total": 12}

        bounded_resp = await client.post("/bounded/9/", json={"count": 5})
        assert bounded_resp.status_code == 200
        assert bounded_resp.json() == {"item_id": 9, "count": 5}

    def test_rejects_sync_function_and_invalid_grace_seconds(self):
        with pytest.raises(TypeError, match="only supports async functions"):

            @uninterruptible
            def sync_fn() -> int:  # type: ignore[arg-type]
                return 1

        with pytest.raises(ValueError, match="positive or None"):
            uninterruptible(grace_seconds=-1)

    async def test_nested_shield_respects_outer_grace_seconds_without_doubling(self, caplog: pytest.LogCaptureFixture):
        entered = asyncio.Event()
        inner_cancelled = False

        async def stalled_service_step() -> None:
            nonlocal inner_cancelled
            entered.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                inner_cancelled = True
                raise

        @uninterruptible(grace_seconds=0.05)
        async def view_calling_shielded_service() -> None:
            await complete_even_if_cancelled(stalled_service_step(), grace_seconds=10.0, name="inner.service")

        outer = asyncio.create_task(view_calling_shielded_service())
        await entered.wait()
        outer.cancel()

        with caplog.at_level("ERROR", logger=concurrency.__name__), pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(outer, timeout=1.0)

        assert inner_cancelled is True
        assert any("did not finish within" in rec.message for rec in caplog.records)

    async def test_nested_shield_cancels_immediately_on_second_cancellation(self):
        entered = asyncio.Event()
        inner_cancelled = asyncio.Event()

        async def slow_service_step() -> None:
            entered.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                inner_cancelled.set()
                raise

        @uninterruptible(grace_seconds=10.0)
        async def view_calling_shielded_service() -> None:
            await complete_even_if_cancelled(slow_service_step(), grace_seconds=10.0, name="inner.service")

        outer = asyncio.create_task(view_calling_shielded_service())
        await entered.wait()
        outer.cancel()
        await asyncio.sleep(0)
        outer.cancel()

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(outer, timeout=1.0)

        await asyncio.wait_for(inner_cancelled.wait(), timeout=1.0)

    async def test_child_task_spawned_inside_uninterruptible_still_gets_its_own_shield(self):
        """A spawned child task inherits ContextVar but has an independent cancellation boundary."""
        entered = asyncio.Event()
        release = asyncio.Event()
        finished = False

        async def child_critical_step() -> None:
            nonlocal finished
            entered.set()
            await release.wait()
            finished = True

        async def child_worker() -> None:
            await complete_even_if_cancelled(child_critical_step())

        @uninterruptible
        async def parent_view() -> None:
            child = asyncio.create_task(child_worker())
            await entered.wait()
            child.cancel()
            await asyncio.sleep(0)
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await child

        await parent_view()
        assert finished is True
