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

import pytest

from app_spark_api.utils import concurrency
from app_spark_api.utils.concurrency import defer_cancellation


class TestDeferCancellation:
    async def test_grace_period_does_not_limit_normal_execution(self):
        assert await defer_cancellation(asyncio.sleep(0.02, result=42), grace_seconds=0.001) == 42

    async def test_propagates_business_error(self):
        async def boom() -> None:
            raise RuntimeError("write failed")

        with pytest.raises(RuntimeError, match="write failed"):
            await defer_cancellation(boom())

    async def test_preserves_internal_timeout(self):
        async def work() -> None:
            async with asyncio.timeout(0):
                await asyncio.sleep(0)

        with pytest.raises(TimeoutError):
            await defer_cancellation(work())

    @pytest.mark.parametrize("grace_seconds", [None, 1.0])
    async def test_waits_before_propagating_cancellation(self, grace_seconds):
        entered = asyncio.Event()
        release = asyncio.Event()
        finished = False

        async def critical_write() -> str:
            nonlocal finished
            entered.set()
            await release.wait()
            finished = True
            return "done"

        outer = asyncio.create_task(defer_cancellation(critical_write(), grace_seconds=grace_seconds))
        await entered.wait()
        outer.cancel()
        await asyncio.sleep(0)
        assert not outer.done()
        release.set()

        with pytest.raises(asyncio.CancelledError):
            await outer

        assert finished is True

    async def test_logs_inner_exception_when_it_fails_after_caller_cancellation(
        self, caplog: pytest.LogCaptureFixture
    ):
        entered = asyncio.Event()
        release = asyncio.Event()

        async def fail_after_release() -> None:
            entered.set()
            await release.wait()
            raise RuntimeError("background write exploded")

        outer = asyncio.create_task(defer_cancellation(fail_after_release()))
        await entered.wait()
        outer.cancel()
        await asyncio.sleep(0)
        release.set()

        with caplog.at_level("ERROR", logger=concurrency.__name__), pytest.raises(asyncio.CancelledError):
            await outer

        # 同一个错误不应再由 asyncio 的异常处理器记录一遍。
        errors = [rec for rec in caplog.records if rec.exc_info]
        assert len(errors) == 1
        assert "fail_after_release" in errors[0].message
        assert "failed after caller cancellation" in errors[0].message

    @pytest.mark.parametrize("nested", [False, True])
    async def test_outer_grace_limits_wait_even_when_nested(self, nested, caplog: pytest.LogCaptureFixture):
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

        work = defer_cancellation(hang_forever(), grace_seconds=10) if nested else hang_forever()
        outer = asyncio.create_task(defer_cancellation(work, grace_seconds=0.05))
        await entered.wait()
        outer.cancel()

        with caplog.at_level("ERROR", logger=concurrency.__name__), pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(outer, timeout=1.0)

        assert inner_cancelled is True
        assert any("did not finish within" in rec.message for rec in caplog.records)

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

        outer = asyncio.create_task(defer_cancellation(brief_cleanup(), grace_seconds=0.05))
        await entered.wait()
        outer.cancel()

        with caplog.at_level("ERROR", logger=concurrency.__name__), pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(outer, timeout=1.0)

        assert cleanup_finished is True
        assert not any("detaching it" in rec.message for rec in caplog.records)
        assert not concurrency._PROTECTED_TASKS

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
                # 卡住清理，验证请求能先退出。
                swallowed.set()
                await release_cleanup.wait()
                cleanup_exited.set()
                raise RuntimeError("late cleanup exploded") from None

        outer = asyncio.create_task(defer_cancellation(stubborn_cleanup(), grace_seconds=0.05))
        await entered.wait()
        outer.cancel()

        with caplog.at_level("ERROR", logger=concurrency.__name__):
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(outer, timeout=1.0)

            assert swallowed.is_set()
            assert len(concurrency._PROTECTED_TASKS) == 1
            assert any(
                "stubborn_cleanup" in rec.message and "did not finish within" in rec.message for rec in caplog.records
            )
            assert any(
                "stubborn_cleanup" in rec.message and "did not exit within" in rec.message for rec in caplog.records
            )

            # 脱离后才抛出的异常也要记录。
            release_cleanup.set()
            await asyncio.wait_for(cleanup_exited.wait(), timeout=1.0)
            # 等任务的完成回调释放强引用。
            await asyncio.sleep(0)

        assert not concurrency._PROTECTED_TASKS
        assert any(
            "stubborn_cleanup" in rec.message and "failed after caller cancellation" in rec.message
            for rec in caplog.records
        )

    @pytest.mark.parametrize("nested", [False, True])
    async def test_cancels_inner_task_on_second_cancellation(self, nested):
        entered = asyncio.Event()
        inner_cancelled = asyncio.Event()

        async def slow_work() -> None:
            entered.set()
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                inner_cancelled.set()
                raise

        work = defer_cancellation(slow_work()) if nested else slow_work()
        outer = asyncio.create_task(defer_cancellation(work, grace_seconds=10.0))
        await entered.wait()
        # 第二次取消要落在宽限期内。
        outer.cancel()
        await asyncio.sleep(0)
        outer.cancel()

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(outer, timeout=1.0)

        await asyncio.wait_for(inner_cancelled.wait(), timeout=1.0)

    async def test_propagates_inner_self_cancellation_without_error_log(self, caplog: pytest.LogCaptureFixture):
        async def self_cancel() -> None:
            raise asyncio.CancelledError

        with caplog.at_level("ERROR", logger=concurrency.__name__), pytest.raises(asyncio.CancelledError):
            await defer_cancellation(self_cancel())

        assert caplog.records == []

    async def test_invalid_grace_closes_coroutine(self):
        coro = asyncio.sleep(0)
        with pytest.raises(ValueError, match="positive or None"):
            await defer_cancellation(coro, grace_seconds=0)
        assert inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED

    async def test_spawned_child_has_its_own_grace_period(self):
        """A spawned child task has an independent cancellation boundary."""
        entered = asyncio.Event()
        release = asyncio.Event()
        finished = False

        async def child_critical_step() -> None:
            nonlocal finished
            entered.set()
            await release.wait()
            finished = True

        async def child_worker() -> None:
            await defer_cancellation(child_critical_step())

        async def parent_view() -> None:
            child = asyncio.create_task(child_worker())
            await entered.wait()
            child.cancel()
            await asyncio.sleep(0)
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await child

        await defer_cancellation(parent_view())
        assert finished is True
