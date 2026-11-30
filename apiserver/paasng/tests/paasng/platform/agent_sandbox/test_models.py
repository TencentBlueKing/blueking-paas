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

from datetime import timedelta
from unittest import mock

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from paas_wl.infras.cluster.constants import ClusterUsage
from paas_wl.infras.cluster.entities import AllocationContext
from paasng.platform.agent_sandbox.constants import (
    SANDBOX_ACTIVE_TOUCH_INTERVAL_SECONDS,
    SANDBOX_DEFAULT_TTL_SECONDS,
    SandboxStatus,
    SandboxWorkloadType,
)
from paasng.platform.agent_sandbox.exceptions import SandboxAlreadyExists, SandboxNoClusterError
from paasng.platform.agent_sandbox.models import Sandbox

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])


class TestSandboxModel:
    """Test Sandbox model."""

    def test_sandbox_create_basic(self, bk_app, bk_user):
        """Test basic sandbox creation."""

        ttl_seconds = 2 * 60 * 60
        sandbox = Sandbox.objects.new(
            application=bk_app,
            creator=bk_user.pk,
            snapshot="python:3.11-alpine",
            name="test-sandbox",
            ttl_seconds=ttl_seconds,
        )

        assert sandbox.name == "test-sandbox"
        assert sandbox.snapshot == "python:3.11-alpine"
        assert sandbox.status == SandboxStatus.PENDING.value
        assert sandbox.workload_type == SandboxWorkloadType.DEFAULT.value
        assert sandbox.daemon_token is not None
        assert len(sandbox.daemon_token) == 32
        # 时间比较允许少量误差
        assert abs(sandbox.expired_at - (timezone.now() + timedelta(seconds=ttl_seconds))) < timedelta(seconds=1)

        # 显式传入 workload_type 时应落库
        si_sandbox = Sandbox.objects.new(
            application=bk_app,
            creator=bk_user.pk,
            snapshot="python:3.11-alpine",
            name="si-sandbox",
            workload_type=SandboxWorkloadType.SANDBOX_INSTANCE.value,
        )
        assert si_sandbox.workload_type == SandboxWorkloadType.SANDBOX_INSTANCE.value

    def test_raises_when_no_cluster(self, bk_app, bk_user):
        """No available cube cluster surfaces as SandboxNoClusterError."""
        with (
            mock.patch(
                "paasng.platform.agent_sandbox.models.ClusterAllocator.get_default",
                side_effect=ValueError("no cluster found"),
            ),
            pytest.raises(SandboxNoClusterError, match="no available cluster"),
        ):
            Sandbox.objects.new(
                application=bk_app,
                creator=bk_user.pk,
                snapshot="python:3.11-alpine",
                name="no-cluster",
                workload_type=SandboxWorkloadType.SANDBOX_INSTANCE.value,
            )

    def test_sandbox_create_duplicate_name(self, bk_app, bk_user):
        """Test that creating sandbox with duplicate name raises error."""
        Sandbox.objects.new(
            application=bk_app,
            creator=bk_user.pk,
            snapshot="python:3.11-alpine",
            name="duplicate-name",
        )

        with pytest.raises(SandboxAlreadyExists):
            Sandbox.objects.new(
                application=bk_app,
                creator=bk_user.pk,
                snapshot="python:3.11-alpine",
                name="duplicate-name",
            )


class TestSandboxLifetime:
    """固定 TTL 与闲置回收两种生命周期模式"""

    def test_default_ttl(self, bk_app, bk_user):
        sandbox = Sandbox.objects.new(application=bk_app, creator=bk_user.pk, snapshot="python:3.11-alpine")

        assert sandbox.idle_timeout_seconds is None
        assert sandbox.last_active_at is not None
        assert sandbox.expired_at == sandbox.last_active_at + timedelta(seconds=SANDBOX_DEFAULT_TTL_SECONDS)

    def test_idle_mode(self, bk_app, bk_user):
        sandbox = Sandbox.objects.new(
            application=bk_app, creator=bk_user.pk, snapshot="python:3.11-alpine", idle_timeout_seconds=3600
        )

        assert sandbox.idle_timeout_seconds == 3600
        assert sandbox.expired_at == sandbox.last_active_at + timedelta(seconds=3600)

    def test_ttl_and_idle_are_mutually_exclusive(self, bk_app, bk_user):
        with pytest.raises(ValueError, match="mutually exclusive"):
            Sandbox.objects.new(
                application=bk_app,
                creator=bk_user.pk,
                snapshot="python:3.11-alpine",
                ttl_seconds=60,
                idle_timeout_seconds=3600,
            )


class TestSandboxTouchActive:
    """last_active_at 的记录与节流"""

    @staticmethod
    def _make_stale(sandbox: Sandbox, seconds: int) -> None:
        """把沙箱的最后活跃时间拨回到 seconds 秒前，模拟时间流逝"""
        sandbox.last_active_at = timezone.now() - timedelta(seconds=seconds)
        sandbox.save(update_fields=["last_active_at"])

    def test_throttled_within_interval(self, bk_app, bk_user):
        """节流窗口内的重复调用不写库"""
        sandbox = Sandbox.objects.new(application=bk_app, creator=bk_user.pk, snapshot="python:3.11-alpine")
        self._make_stale(sandbox, SANDBOX_ACTIVE_TOUCH_INTERVAL_SECONDS + 1)

        with CaptureQueriesContext(connection) as ctx:
            for _ in range(100):
                Sandbox.objects.get(pk=sandbox.pk).touch_active()

        updates = [q for q in ctx.captured_queries if q["sql"].lstrip().upper().startswith("UPDATE")]
        assert len(updates) == 1

    def test_concurrent_touch_writes_once(self, bk_app, bk_user):
        """多个请求同时拿到过期的旧值时，只有一个能写入"""
        sandbox = Sandbox.objects.new(application=bk_app, creator=bk_user.pk, snapshot="python:3.11-alpine")
        self._make_stale(sandbox, SANDBOX_ACTIVE_TOUCH_INTERVAL_SECONDS + 1)
        first, second = Sandbox.objects.get(pk=sandbox.pk), Sandbox.objects.get(pk=sandbox.pk)

        first.touch_active()
        written = first.last_active_at
        second.touch_active()

        sandbox.refresh_from_db()
        assert sandbox.last_active_at == written

    def test_ttl_mode_keeps_expired_at(self, bk_app, bk_user):
        sandbox = Sandbox.objects.new(application=bk_app, creator=bk_user.pk, snapshot="python:3.11-alpine")
        expired_at = sandbox.expired_at
        self._make_stale(sandbox, SANDBOX_ACTIVE_TOUCH_INTERVAL_SECONDS + 1)

        sandbox.touch_active()

        sandbox.refresh_from_db()
        assert abs(sandbox.last_active_at - timezone.now()) < timedelta(seconds=5)
        assert sandbox.expired_at == expired_at

    def test_idle_mode_extends_expired_at(self, bk_app, bk_user):
        idle_timeout = 90 * 24 * 3600
        sandbox = Sandbox.objects.new(
            application=bk_app, creator=bk_user.pk, snapshot="python:3.11-alpine", idle_timeout_seconds=idle_timeout
        )
        # 闲置 30 天后发起一次调用
        self._make_stale(sandbox, 30 * 24 * 3600)

        sandbox.touch_active()

        sandbox.refresh_from_db()
        assert abs(sandbox.last_active_at - timezone.now()) < timedelta(seconds=5)
        assert sandbox.expired_at == sandbox.last_active_at + timedelta(seconds=idle_timeout)


def test_create_for_agent_sandbox_default_usage():
    assert AllocationContext.create_for_agent_sandbox("tenant-1").usage == ClusterUsage.AGENT_SANDBOX


@pytest.mark.parametrize(
    ("workload_type", "expected_usage"),
    [
        (SandboxWorkloadType.DEFAULT.value, ClusterUsage.AGENT_SANDBOX),
        (SandboxWorkloadType.SANDBOX_INSTANCE.value, ClusterUsage.AGENT_SANDBOX_ISOLATED),
    ],
)
def test_new_allocates_cluster_by_workload_type(bk_app, bk_user, workload_type, expected_usage):
    """SandboxInstance 沙箱使用 AGENT_SANDBOX_ISOLATED，不与 E2B 沙箱共用用途。"""
    with mock.patch("paasng.platform.agent_sandbox.models.ClusterAllocator") as mock_allocator:
        mock_allocator.return_value.get_default.return_value.name = "allocated-cluster"
        sandbox = Sandbox.objects.new(
            application=bk_app,
            creator=bk_user.pk,
            snapshot="python:3.11-alpine",
            workload_type=workload_type,
        )

    assert mock_allocator.call_args.args[0].usage == expected_usage
    assert sandbox.target == "allocated-cluster"
