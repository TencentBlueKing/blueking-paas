# -*- coding: utf-8 -*-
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

from concurrent.futures import Future
from datetime import timedelta
from typing import Iterator
from unittest import mock

import pytest
from django.core.management import call_command
from django.utils import timezone

from paasng.platform.agent_sandbox.constants import SandboxDeleteSource
from paasng.platform.agent_sandbox.management.commands import cleanup_expired_agent_sandboxes as cmd_module
from paasng.platform.agent_sandbox.models import Sandbox

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])


class _SyncExecutor:
    """在当前线程中同步执行任务，使其能看到测试事务中的数据"""

    def __init__(self, max_workers: int):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def submit(self, fn, *args) -> Future:
        future: Future = Future()
        future.set_result(fn(*args))
        return future


@pytest.fixture()
def mock_delete_sandbox() -> Iterator[mock.MagicMock]:
    """替换掉真实的沙箱删除与 K8s 相关调用，返回 delete_sandbox 的 mock"""
    with (
        mock.patch.object(cmd_module, "ThreadPoolExecutor", _SyncExecutor),
        mock.patch.object(cmd_module, "close_old_connections"),
        mock.patch.object(cmd_module, "_warmup_kube_discovery_cache"),
        mock.patch.object(cmd_module, "delete_sandbox") as mock_delete,
    ):
        yield mock_delete


def _new_sandbox(bk_app, name: str, *, idle_timeout_seconds: int | None = None, idle_for: timedelta) -> Sandbox:
    """创建一个最后活跃于 idle_for 之前的沙箱，过期时间按其生命周期模式推算"""
    sandbox = Sandbox.objects.new(
        application=bk_app,
        creator="test-user",
        name=name,
        snapshot="python:3.11-alpine",
        idle_timeout_seconds=idle_timeout_seconds,
    )
    last_active_at = timezone.now() - idle_for
    lifetime = timedelta(seconds=idle_timeout_seconds) if idle_timeout_seconds else timedelta(minutes=30)
    Sandbox.objects.filter(pk=sandbox.pk).update(last_active_at=last_active_at, expired_at=last_active_at + lifetime)
    return Sandbox.objects.get(pk=sandbox.pk)


def _deleted_names(mock_delete: mock.MagicMock) -> set[str]:
    return {c.args[0].name for c in mock_delete.call_args_list}


class TestCleanupExpiredSandboxes:
    def test_idle_mode(self, bk_app, mock_delete_sandbox):
        idle_timeout = 90 * 24 * 3600
        _new_sandbox(bk_app, "idle-expired", idle_timeout_seconds=idle_timeout, idle_for=timedelta(days=91))
        _new_sandbox(bk_app, "idle-active", idle_timeout_seconds=idle_timeout, idle_for=timedelta(days=30))

        call_command("cleanup_expired_agent_sandboxes")

        assert _deleted_names(mock_delete_sandbox) == {"idle-expired"}
        assert mock_delete_sandbox.call_args.kwargs["delete_source"] == SandboxDeleteSource.EXPIRED

    def test_ttl_mode_unchanged(self, bk_app, mock_delete_sandbox):
        _new_sandbox(bk_app, "ttl-expired", idle_for=timedelta(minutes=31))
        _new_sandbox(bk_app, "ttl-alive", idle_for=timedelta(minutes=10))

        call_command("cleanup_expired_agent_sandboxes")

        assert _deleted_names(mock_delete_sandbox) == {"ttl-expired"}
