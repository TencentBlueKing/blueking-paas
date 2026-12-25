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

"""Async concurrency helpers shared across API and service layers."""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import logging
from typing import TYPE_CHECKING, Any

import attrs
from asgiref.sync import SyncToAsync, ThreadSensitiveContext, sync_to_async
from django.db import InterfaceError, connections

if TYPE_CHECKING:
    from collections.abc import Coroutine

logger = logging.getLogger(__name__)

DEFAULT_CANCEL_GRACE_SECONDS = 60.0
DEFAULT_CANCEL_CLEANUP_SECONDS = 5.0

# 同一任务内嵌套调用共用宽限期；脱离请求的任务也要持有强引用，直到它退出。
_PROTECTED_TASKS: set[asyncio.Task[Any]] = set()


@attrs.frozen
class IsolatedTaskRunner[T]:
    """在独立上下文与专属 ``ThreadSensitiveContext`` 中调度并清理后台协程。

    :param coro: 要在后台执行的协程。
    :param name: 可选任务名，透传给 :func:`asyncio.create_task`。
    """

    coro: Coroutine[Any, Any, T]
    name: str | None = None

    def start(self) -> asyncio.Task[T]:
        """在全新 ``contextvars.Context`` 中创建并启动后台任务。"""
        wrapper = self._run()
        try:
            task = asyncio.create_task(wrapper, name=self.name, context=contextvars.Context())
        except BaseException:
            wrapper.close()
            self._close_if_unstarted()
            raise
        # 若任务在事件循环首次调度前即被 cancel()，wrapper 不会执行到 await self.coro，
        # 需在完成回调里显式关闭未启动的协程。
        task.add_done_callback(self._on_task_done)
        return task

    async def _run(self) -> T:
        async with ThreadSensitiveContext() as ctx:
            try:
                return await self.coro
            finally:
                # 仅当任务期间确实触发过 thread-sensitive 同步调用（如 Django ORM）创建了专属线程时，
                # 才回到该线程关闭其初始化过的 DB 连接，避免纯异步后台任务白白拉起一条清理线程。
                if self._has_worker_thread(ctx):
                    await sync_to_async(self._close_thread_db_connections)()

    def _on_task_done(self, _finished: asyncio.Task[T]) -> None:
        self._close_if_unstarted()

    def _close_if_unstarted(self) -> None:
        if inspect.getcoroutinestate(self.coro) == inspect.CORO_CREATED:
            self.coro.close()

    @staticmethod
    def _has_worker_thread(ctx: ThreadSensitiveContext) -> bool:
        executors = getattr(SyncToAsync, "context_to_thread_executor", None)
        return executors is None or ctx in executors

    @staticmethod
    def _close_thread_db_connections() -> None:
        # 这里刻意不用 close_old_connections()：该 worker 线程会随 ThreadSensitiveContext 退出而销毁、
        # 不会复用；若未来配置了 CONN_MAX_AGE > 0 / None，close_old_connections() 会跳过关闭导致连接泄漏。
        for conn in connections.all(initialized_only=True):
            try:
                conn.close()
            except InterfaceError:
                pass
            except Exception:
                logger.warning("Closing DB connection %r after isolated task failed", conn.alias, exc_info=True)


def create_isolated_task[T](
    coro: Coroutine[Any, Any, T],
    *,
    name: str | None = None,
) -> asyncio.Task[T]:
    """创建与当前请求上下文及数据库连接隔离的后台 ``asyncio.Task``。

    在全新 ``contextvars.Context`` 和专属 ``ThreadSensitiveContext`` 中执行 ``coro``，
    并在任务退出前无条件关闭该线程初始化过的 Django DB 连接，避免继承已退出的请求线程、
    退化到全局单线程串行，或因长驻连接空闲超时导致后续查询持续失败。

    调用方仍需自行持有返回任务的强引用并处理异常。

    :param coro: 要在后台执行的协程。
    :param name: 可选任务名，透传给 :func:`asyncio.create_task`。
    :return: 新创建的 :class:`asyncio.Task`。
    """
    return IsolatedTaskRunner(coro, name=name).start()


async def defer_cancellation[T](
    coro: Coroutine[Any, Any, T],
    /,
    *,
    grace_seconds: float | None = DEFAULT_CANCEL_GRACE_SECONDS,
) -> T:
    """调用方取消时先等关键操作收尾，再向调用方抛出取消。

    Django ASGI 在客户端断连时取消请求任务。将需要一起完成的写入和派发放在同一个协程里，
    例如 ``await defer_cancellation(create_and_schedule())``。

    :param coro: 受保护的协程。清理超时或二次取消后，请求可能先退出，不能再依赖请求资源。
    :param grace_seconds: 从调用方取消起等待的秒数，超时后取消内部任务。None 表示不限时。
    :return: 正常完成时协程的返回值。
    """
    if grace_seconds is not None and grace_seconds <= 0:
        coro.close()
        raise ValueError("grace_seconds must be positive or None")

    if asyncio.current_task() in _PROTECTED_TASKS:
        return await coro

    # 先登记再运行，否则立即启动的协程可能在登记前就嵌套调用。
    task = asyncio.create_task(coro, name=getattr(coro, "__qualname__", None), eager_start=False)
    _PROTECTED_TASKS.add(task)
    task.add_done_callback(_PROTECTED_TASKS.discard)
    try:
        # wait 不向内部任务传递取消，断连后的异常由我们统一记录。
        await asyncio.wait({task})
    except asyncio.CancelledError:
        # 请求取消后异常不再经过接口层，即使任务脱离也要记录。
        task.add_done_callback(_log_failure)
        await _drain_after_cancellation(task, grace_seconds)
        raise
    return task.result()


async def _drain_after_cancellation(task: asyncio.Task[Any], grace_seconds: float | None) -> None:
    try:
        done, _ = await asyncio.wait({task}, timeout=grace_seconds)
    except asyncio.CancelledError:
        # 再次取消（如强制停机）时立即放弃等待。
        task.cancel()
        raise

    if done or grace_seconds is None:
        return

    logger.error(
        "Shielded operation %s did not finish within %.1fs after caller cancellation",
        task.get_name(),
        grace_seconds,
    )
    task.cancel()
    # 允许 finally 中的异步清理完成，但不能让吞掉取消的协程一直拖住请求。
    cleanup_timeout = min(grace_seconds, DEFAULT_CANCEL_CLEANUP_SECONDS)
    done, _ = await asyncio.wait({task}, timeout=cleanup_timeout)
    if not done:
        logger.error(
            "Shielded operation %s did not exit within %.1fs after cancellation; detaching it",
            task.get_name(),
            cleanup_timeout,
        )


def _log_failure(task: asyncio.Task[Any]) -> None:
    if not task.cancelled() and (exc := task.exception()) is not None:
        logger.error("Shielded operation %s failed after caller cancellation", task.get_name(), exc_info=exc)
