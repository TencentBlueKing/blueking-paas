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
import functools
import inspect
import logging
import types
from typing import TYPE_CHECKING, Any, cast, overload

import attrs
from asgiref.sync import SyncToAsync, ThreadSensitiveContext, sync_to_async
from django.db import InterfaceError, connections

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

logger = logging.getLogger(__name__)

# 客户端断开连接后，受保护的写操作最多继续收尾这么久；超出则主动取消内部任务，
# 防止下游永久挂起导致 worker 泄漏或阻塞优雅停机。
DEFAULT_CANCEL_GRACE_SECONDS = 60.0

# 宽限期满主动取消内部任务后，额外等待其响应取消、完成轻量清理的上限；
# 取消是协作式的，若内部协程吞掉 CancelledError 或长时间阻塞清理，超期后脱离等待并挂载异常回收回调，
# 防止一次客户端断连让请求任务无限挂起。
DEFAULT_CANCEL_CLEANUP_SECONDS = 5.0

# 标记当前执行链已处于外层 shield 保护中（保存外层被保护的任务句柄）。
# 嵌套调用（如视图加 @uninterruptible、服务内又调 complete_even_if_cancelled）时直接透传，
# 避免内层重新开一轮 60s 宽限期导致超时翻倍，或在二次取消（优雅停机）时吞掉取消形成孤儿任务。
_ACTIVE_SHIELD_TASK: contextvars.ContextVar[asyncio.Task[Any] | None] = contextvars.ContextVar(
    "_active_shield_task",
    default=None,
)

# 持有因清理超时或二次取消而脱离请求等待的内部任务强引用，避免仍在收尾的任务被事件循环弱引用 GC 掉。
_DETACHED_TASKS: set[asyncio.Future[Any]] = set()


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


@overload
async def complete_even_if_cancelled[T](
    coro: Coroutine[Any, Any, T],
    /,
    *,
    grace_seconds: float | None = DEFAULT_CANCEL_GRACE_SECONDS,
    name: str | None = None,
) -> T: ...


@overload
async def complete_even_if_cancelled(
    first: Coroutine[Any, Any, Any],
    second: Coroutine[Any, Any, Any],
    /,
    *rest: Coroutine[Any, Any, Any],
    grace_seconds: float | None = DEFAULT_CANCEL_GRACE_SECONDS,
    name: str | None = None,
) -> tuple[Any, ...]: ...


async def complete_even_if_cancelled(
    *coros: Coroutine[Any, Any, Any],
    grace_seconds: float | None = DEFAULT_CANCEL_GRACE_SECONDS,
    name: str | None = None,
) -> Any:
    """Run one or more coroutines sequentially to completion even if the caller is cancelled, then re-raise cancellation.

    Under ASGI, a client disconnect cancels the request task at the next ``await``. Wrapping
    critical post-commit steps (such as enqueueing background tasks) with this helper runs them
    inside a shielded inner task so all of them finish before unwinding the request.

    ``grace_seconds`` only bounds how long the shielded task may keep running *after* the caller is
    cancelled; normal non-cancelled requests keep their own internal timeouts untouched. When the
    grace window expires, the inner task is cancelled and given a short bounded cleanup window
    (capped by :data:`DEFAULT_CANCEL_CLEANUP_SECONDS`) before the caller detaches and re-raises
    ``CancelledError``. Shielded coroutines must handle ``CancelledError`` cooperatively and must
    not rely on request-scoped resources (such as Django's ``HttpRequest``, ``ThreadSensitiveContext``,
    or request DB connections) remaining open after detachment.

    Example::

        await complete_even_if_cancelled(
            dispatch_primary_task(record),
            dispatch_secondary_task(record),
        )

    :param coros: One or more coroutines to execute in order without being interrupted by caller cancellation.
    :param grace_seconds: Maximum seconds to wait for ``coros`` to finish after caller cancellation, or
        ``None`` to wait without a deadline. Defaults to :data:`DEFAULT_CANCEL_GRACE_SECONDS`.
    :param name: Optional operation label included in error logs when a shielded task fails or times
        out after caller cancellation.
    :return: The coroutine's return value when a single coroutine is given, or a tuple of return
        values in call order when multiple coroutines are given.
    """
    if not coros:
        raise TypeError("complete_even_if_cancelled() requires at least one coroutine")
    if grace_seconds is not None and grace_seconds <= 0:
        for coro in coros:
            coro.close()
        raise ValueError("grace_seconds must be positive or None")

    # 仅在同一受保护任务内的同步嵌套调用链中透传；通过 create_task / TaskGroup 派生的子任务虽然会继承
    # ContextVar，但拥有独立的取消边界，仍需独立 shield 保护。
    outer_shield = _ACTIVE_SHIELD_TASK.get()
    if outer_shield is not None and outer_shield is asyncio.current_task():
        return await coros[0] if len(coros) == 1 else await _run_sequentially(coros)

    op_name = name or (getattr(coros[0], "__qualname__", None) or repr(coros[0]))
    inner: asyncio.Future[Any] = asyncio.ensure_future(_run_in_shield(coros))
    try:
        return await asyncio.shield(inner)
    except asyncio.CancelledError:
        await _drain_after_cancellation(inner, grace_seconds=grace_seconds, op_name=op_name)
        raise


@overload
def uninterruptible[**P, T](
    func: Callable[P, Coroutine[Any, Any, T]],
    /,
) -> Callable[P, Coroutine[Any, Any, T]]: ...


@overload
def uninterruptible[**P, T](
    *,
    grace_seconds: float | None = DEFAULT_CANCEL_GRACE_SECONDS,
) -> Callable[[Callable[P, Coroutine[Any, Any, T]]], Callable[P, Coroutine[Any, Any, T]]]: ...


def uninterruptible(
    func: Callable[..., Coroutine[Any, Any, Any]] | None = None,
    /,
    *,
    grace_seconds: float | None = DEFAULT_CANCEL_GRACE_SECONDS,
) -> Any:
    """Protect an async view or service from being aborted mid-flight when a client disconnects.

    Under Django ASGI, ``http.disconnect`` cancels the view task at the next ``await``, which can
    split multi-step mutations across DB writes, remote APIs, and background task dispatch. Put
    this decorator directly under ``@router.post(...)`` (like ``@transaction.atomic``) so the
    entire operation finishes before the cancellation unwinds the request.

    Because Django's ``ASGIHandler`` awaits the cancelled view task before closing the
    ``ThreadSensitiveContext`` and firing ``request_finished``, waiting inside the decorator keeps
    Django ORM connections alive for the entire shielded execution within ``grace_seconds``. If the
    inner task ignores cancellation past the post-cancel cleanup window (or receives a second
    cancellation during forced shutdown) and gets detached, ``ASGIHandler`` will immediately fire
    ``request_finished``, close the request body stream and DB connections, and tear down the
    request's ``ThreadSensitiveContext`` — detached code must not assume those request resources or
    DB connections remain usable afterwards.

    Example::

        @router.post("/projects/-/create-from-prompt/")
        @uninterruptible
        async def create_project_from_prompt(request: HttpRequest, payload: ProjectFromPromptRequest):
            ...

        @router.delete("/projects/{project_id}/")
        @uninterruptible(grace_seconds=DELETE_PROJECT_TIMEOUT_SECONDS)
        async def delete_project(request: HttpRequest, project_id: str = PROJECT_ID):
            ...

    :param func: Async function to wrap when used without parentheses (``@uninterruptible``).
    :param grace_seconds: Maximum seconds to wait for the wrapped coroutine to finish *after* the
        caller is cancelled, or ``None`` for no post-cancellation deadline.
    :return: A wrapped coroutine function that preserves the original signature for Django Ninja.
    """
    if grace_seconds is not None and grace_seconds <= 0:
        raise ValueError("grace_seconds must be positive or None")

    def _decorate[**P, T](
        target: Callable[P, Coroutine[Any, Any, T]],
    ) -> Callable[P, Coroutine[Any, Any, T]]:
        if not inspect.iscoroutinefunction(target):
            raise TypeError(f"@uninterruptible only supports async functions, got {target!r}")

        # 通过闭包捕获 runner，使下面替换 __globals__ 后仍不依赖本模块命名空间。
        runner = complete_even_if_cancelled
        op_name = f"{target.__module__}.{target.__qualname__}"

        async def _wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
            return await runner(
                target(*args, **kwargs),
                grace_seconds=grace_seconds,
                name=op_name,
            )

        # 保留原函数的 __globals__：在 `from __future__ import annotations` 下，django-ninja 的
        # get_typed_signature 直接用包装函数的 __globals__ 解析参数注解，不会沿 __wrapped__ 回溯。
        target_globals = getattr(target, "__globals__", None)
        if isinstance(target_globals, dict):
            _wrapped = cast(
                "Callable[P, Coroutine[Any, Any, T]]",
                types.FunctionType(
                    _wrapped.__code__,
                    target_globals,
                    name=target.__name__,
                    argdefs=_wrapped.__defaults__,
                    closure=_wrapped.__closure__,
                ),
            )

        return functools.wraps(target)(_wrapped)

    if func is not None:
        return _decorate(func)
    return _decorate


async def _drain_after_cancellation(
    inner: asyncio.Future[Any],
    *,
    grace_seconds: float | None,
    op_name: str,
) -> None:
    """Wait for a shielded task to finish after caller cancellation, logging failures and enforcing a grace bound."""
    try:
        done, _pending = await asyncio.wait({inner}, timeout=grace_seconds)
    except asyncio.CancelledError:
        # 二次取消（例如优雅停机超时强杀）：取消内部任务并挂载回调取回异常，避免悬空或未取回告警。
        inner.cancel()
        _detach_task(inner, op_name=op_name)
        raise

    if not done:
        logger.error(
            "Shielded operation %s did not finish within %.1fs after caller cancellation; cancelling it",
            op_name,
            grace_seconds,
        )
        inner.cancel()
        cleanup_timeout = (
            DEFAULT_CANCEL_CLEANUP_SECONDS
            if grace_seconds is None
            else min(grace_seconds, DEFAULT_CANCEL_CLEANUP_SECONDS)
        )
        try:
            done, _pending = await asyncio.wait({inner}, timeout=cleanup_timeout)
        except asyncio.CancelledError:
            _detach_task(inner, op_name=op_name)
            raise

        if not done:
            # 取消后仍未在清理上限内退出：放弃继续阻塞请求任务，脱离后由完成回调回收异常。
            # 此时调用方会立即退栈，Django ASGIHandler 随后会关闭请求体、触发 request_finished
            # 并销毁请求的 ThreadSensitiveContext，脱离任务不能再依赖原请求上下文或 DB 连接。
            logger.error(
                "Shielded operation %s did not exit within %.1fs after cancellation; detaching it",
                op_name,
                cleanup_timeout,
            )
            _detach_task(inner, op_name=op_name)
            return

    # 取出并记录异常：客户端已断连，外层不会再走接口异常日志，直接丢弃会让后台失败彻底不可见。
    _log_detached_exception(inner, op_name=op_name)


def _detach_task(task: asyncio.Future[Any], *, op_name: str) -> None:
    """Keep a strong reference to a detached task until completion and log any non-cancellation error."""
    _DETACHED_TASKS.add(task)
    task.add_done_callback(functools.partial(_on_detached_done, op_name=op_name))


def _on_detached_done(task: asyncio.Future[Any], *, op_name: str) -> None:
    _DETACHED_TASKS.discard(task)
    _log_detached_exception(task, op_name=op_name)


def _log_detached_exception(task: asyncio.Future[Any], *, op_name: str) -> None:
    """Retrieve and log any non-cancellation exception from a completed shielded task."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("Shielded operation %s failed after caller cancellation", op_name, exc_info=exc)


async def _run_in_shield(coros: tuple[Coroutine[Any, Any, Any], ...]) -> Any:
    """Run ``coros`` inside a shielded task while marking nested calls as already protected."""
    token = _ACTIVE_SHIELD_TASK.set(asyncio.current_task())
    try:
        if len(coros) == 1:
            return await coros[0]
        return await _run_sequentially(coros)
    finally:
        _ACTIVE_SHIELD_TASK.reset(token)


async def _run_sequentially(coros: tuple[Coroutine[Any, Any, Any], ...]) -> tuple[Any, ...]:
    """Await coroutines in order, closing any remaining coroutines if an earlier one fails."""
    results: list[Any] = []
    remaining = iter(coros)
    try:
        for coro in remaining:
            results.append(await coro)
    except BaseException:
        # 前面的协程失败时关闭尚未开始执行的后续协程，避免触发 "coroutine was never awaited" 告警。
        for unstarted in remaining:
            unstarted.close()
        raise
    return tuple(results)
