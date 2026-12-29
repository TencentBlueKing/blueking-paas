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

"""Unit and DB lifecycle tests for :func:`app_spark_api.utils.concurrency.create_isolated_task`."""

from __future__ import annotations

import asyncio
import contextvars
import gc
import inspect
import threading
import time
import warnings

import pytest
from asgiref.sync import SyncToAsync, ThreadSensitiveContext, sync_to_async
from django.db import InterfaceError, OperationalError, connections

from app_spark_api.utils import concurrency
from app_spark_api.utils.concurrency import IsolatedTaskRunner, create_isolated_task


class _FakeConnection:
    def __init__(self, alias: str, *, close_error: Exception | None = None) -> None:
        self.alias = alias
        self.close_error = close_error
        self.closed_on_threads: list[int] = []

    def close(self) -> None:
        self.closed_on_threads.append(threading.get_ident())
        if self.close_error is not None:
            raise self.close_error


def _run_select_one() -> tuple[int, object, float | None]:
    conn = connections["default"]
    with conn.cursor() as cursor:
        cursor.execute("SELECT 1")
        row = cursor.fetchone()
    assert row == (1,)
    return threading.get_ident(), conn, conn.close_at


class TestCreateIsolatedTask:
    """Unit tests for :func:`create_isolated_task` isolation, concurrency, and error handling."""

    async def test_isolates_contextvars_and_survives_caller_thread_sensitive_context_exit(self):
        marker: contextvars.ContextVar[str] = contextvars.ContextVar("request_marker", default="clean")
        allow_sync_work = asyncio.Event()
        single_thread_id = SyncToAsync.single_thread_executor.submit(threading.get_ident).result()

        async def background_work() -> tuple[str, int]:
            observed_marker = marker.get()
            await allow_sync_work.wait()
            worker_thread_id = await sync_to_async(threading.get_ident)()
            return observed_marker, worker_thread_id

        async with ThreadSensitiveContext():
            caller_thread_id = await sync_to_async(threading.get_ident)()
            token = marker.set("request-scoped")
            try:
                task = create_isolated_task(background_work(), name="isolated-bg")
            finally:
                marker.reset(token)

        # Caller's ThreadSensitiveContext has already exited and shut down its executor.
        allow_sync_work.set()
        observed_marker, worker_thread_id = await asyncio.wait_for(task, timeout=2.0)

        assert task.get_name() == "isolated-bg"
        assert observed_marker == "clean"
        assert worker_thread_id != caller_thread_id
        assert worker_thread_id != single_thread_id

    async def test_concurrent_isolated_tasks_use_distinct_worker_threads(self):
        # A 2-party barrier inside sync_to_async would deadlock if tasks serialized on single_thread_executor.
        barrier = threading.Barrier(2, timeout=2.0)

        def sync_rendezvous() -> int:
            barrier.wait()
            return threading.get_ident()

        async def worker() -> int:
            return await sync_to_async(sync_rendezvous)()

        task1 = create_isolated_task(worker(), name="bg-1")
        task2 = create_isolated_task(worker(), name="bg-2")

        thread1, thread2 = await asyncio.wait_for(asyncio.gather(task1, task2), timeout=3.0)
        assert thread1 != thread2

    async def test_closes_only_initialized_connections_on_worker_thread_upon_completion(self, monkeypatch):
        fake_conn = _FakeConnection("default")
        seen_flags: list[bool] = []

        def fake_all(*, initialized_only: bool = False):
            seen_flags.append(initialized_only)
            return [fake_conn] if initialized_only else []

        monkeypatch.setattr(concurrency.connections, "all", fake_all)

        async def work() -> tuple[str, int]:
            tid = await sync_to_async(threading.get_ident)()
            return "ok", tid

        result, worker_thread_id = await create_isolated_task(work())

        assert result == "ok"
        assert seen_flags == [True]
        assert fake_conn.closed_on_threads == [worker_thread_id]

    async def test_closes_db_connections_on_failure_without_masking_original_exception(
        self, monkeypatch, caplog: pytest.LogCaptureFixture
    ):
        broken_conn = _FakeConnection("broken", close_error=RuntimeError("socket close boom"))
        dead_conn = _FakeConnection("dead", close_error=InterfaceError("already gone"))
        healthy_conn = _FakeConnection("default")
        monkeypatch.setattr(
            concurrency.connections,
            "all",
            lambda *, initialized_only=False: [broken_conn, dead_conn, healthy_conn],
        )
        worker_thread_ids: list[int] = []

        async def failing_work() -> None:
            worker_thread_ids.append(await sync_to_async(threading.get_ident)())
            raise ValueError("task exploded")

        with caplog.at_level("WARNING", logger=concurrency.__name__), pytest.raises(ValueError, match="task exploded"):
            await create_isolated_task(failing_work())

        assert len(worker_thread_ids) == 1
        assert broken_conn.closed_on_threads == worker_thread_ids
        assert dead_conn.closed_on_threads == worker_thread_ids
        assert healthy_conn.closed_on_threads == worker_thread_ids
        assert any("broken" in rec.message for rec in caplog.records)
        assert not any("dead" in rec.message for rec in caplog.records)

    async def test_closes_db_connections_when_isolated_task_is_cancelled(self, monkeypatch):
        fake_conn = _FakeConnection("default")
        monkeypatch.setattr(concurrency.connections, "all", lambda *, initialized_only=False: [fake_conn])
        ready = asyncio.Event()
        worker_thread_ids: list[int] = []

        async def cancellable_work() -> None:
            worker_thread_ids.append(await sync_to_async(threading.get_ident)())
            ready.set()
            await asyncio.sleep(60)

        task = create_isolated_task(cancellable_work())
        await ready.wait()
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2.0)

        assert len(worker_thread_ids) == 1
        assert fake_conn.closed_on_threads == worker_thread_ids

    async def test_cancelling_before_first_step_closes_inner_coroutine_without_warning(self):
        async def never_runs() -> None:
            await asyncio.sleep(0)

        coro = never_runs()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            task = create_isolated_task(coro)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            # Allow done callbacks to run before GC checks unawaited coroutines.
            await asyncio.sleep(0)
            gc.collect()

        assert inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED
        assert not any(issubclass(w.category, RuntimeWarning) for w in caught)

    async def test_skips_db_cleanup_thread_for_pure_async_task(self, monkeypatch):
        cleanup_calls: list[int] = []
        monkeypatch.setattr(
            IsolatedTaskRunner,
            "_close_thread_db_connections",
            staticmethod(lambda: cleanup_calls.append(threading.get_ident())),
        )

        async def pure_async() -> int:
            await asyncio.sleep(0)
            return 7

        assert await create_isolated_task(pure_async()) == 7
        assert cleanup_calls == []

    def test_closes_coroutines_without_warning_when_no_running_event_loop(self):
        async def never_started() -> None:
            return None

        coro = never_started()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with pytest.raises(RuntimeError, match="no running event loop"):
                create_isolated_task(coro)
            gc.collect()

        assert inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED
        assert not any(issubclass(w.category, RuntimeWarning) for w in caught)


@pytest.mark.django_db(transaction=True)
class TestCreateIsolatedTaskDatabaseLifecycle:
    """Real Django DB connection tests verifying lifecycle isolation and unconditional cleanup."""

    async def test_closes_real_db_connection_even_when_conn_max_age_is_nonzero(self, monkeypatch):
        # Verify unconditional close works regardless of CONN_MAX_AGE (close_old_connections would skip closing).
        monkeypatch.setitem(connections.settings["default"], "CONN_MAX_AGE", 60)

        async def db_work() -> tuple[int, object, float | None, bool]:
            tid, conn, close_at = await sync_to_async(_run_select_one)()
            return tid, conn, close_at, getattr(conn, "connection") is not None

        worker_thread_id, task_conn, close_at, was_open = await create_isolated_task(db_work())

        assert worker_thread_id != threading.get_ident()
        assert was_open is True
        assert close_at is not None
        assert close_at > time.monotonic()
        assert getattr(task_conn, "connection") is None

    async def test_isolated_task_does_not_close_callers_db_connection(self):
        async with ThreadSensitiveContext():
            try:
                caller_tid, caller_conn, _ = await sync_to_async(_run_select_one)()
                assert getattr(caller_conn, "connection") is not None

                async def bg_query() -> tuple[int, object]:
                    tid, conn, _ = await sync_to_async(_run_select_one)()
                    return tid, conn

                bg_tid, bg_conn = await create_isolated_task(bg_query())

                assert bg_tid != caller_tid
                assert bg_conn is not caller_conn
                assert getattr(bg_conn, "connection") is None
                # Caller's own DB connection remains live and usable on its ThreadSensitiveContext thread.
                assert getattr(caller_conn, "connection") is not None
                await sync_to_async(_run_select_one)()
            finally:
                await sync_to_async(connections.close_all)()

    async def test_broken_socket_in_one_task_does_not_poison_subsequent_isolated_tasks(self):
        task1_conns: list[object] = []

        def open_then_break_socket() -> None:
            _, conn, _ = _run_select_one()
            task1_conns.append(conn)
            raw_conn = getattr(conn, "connection")
            # Simulate MySQL wait_timeout / network drop where PyMySQL drops _sock while Django keeps wrapper.connection.
            raw_conn._force_close()
            with conn.cursor() as cursor:
                cursor.execute("SELECT 1")

        async def failing_task() -> None:
            await sync_to_async(open_then_break_socket)()

        with pytest.raises((InterfaceError, OperationalError)):
            await create_isolated_task(failing_task())

        assert len(task1_conns) == 1
        assert getattr(task1_conns[0], "connection") is None

        # Next isolated task gets a fresh worker thread and fresh MySQL connection, completely unpoisoned.
        async def healthy_task() -> object:
            _, conn, _ = await sync_to_async(_run_select_one)()
            return conn

        task2_conn = await create_isolated_task(healthy_task())
        assert task2_conn is not task1_conns[0]
        assert getattr(task2_conn, "connection") is None

    async def test_non_db_sync_work_does_not_initialize_any_db_connection(self, monkeypatch):
        initialized_after_cleanup: list[int] = []
        original_close = IsolatedTaskRunner._close_thread_db_connections

        def spy_close() -> None:
            original_close()
            initialized_after_cleanup.append(len(connections.all(initialized_only=True)))

        monkeypatch.setattr(IsolatedTaskRunner, "_close_thread_db_connections", staticmethod(spy_close))

        async def work() -> int:
            return await sync_to_async(lambda: 42)()

        assert await create_isolated_task(work()) == 42
        assert initialized_after_cleanup == [0]
