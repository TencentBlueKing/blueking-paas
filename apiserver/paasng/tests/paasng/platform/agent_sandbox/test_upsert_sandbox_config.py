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

from decimal import Decimal
from unittest import mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from paas_wl.infras.cluster.models import Cluster, ClusterE2BConfig
from paasng.core.tenant.user import DEFAULT_TENANT_ID
from paasng.platform.agent_sandbox.management.commands import upsert_sandbox_config
from paasng.platform.agent_sandbox.models import SandboxAppSettings
from tests.utils.cluster import CLUSTER_NAME_FOR_TESTING

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])


class TestUpsertSandboxConfigCommand:
    """Test the upsert_sandbox_config management command."""

    def test_create_config(self, bk_app):
        call_command("upsert_sandbox_config", app_code=bk_app.code, cpu="4", memory="2")

        config = SandboxAppSettings.objects.get(application=bk_app)
        assert config.cpu == Decimal(4)
        assert config.memory == Decimal(2)
        assert config.tenant_id == bk_app.tenant_id

    def test_create_with_cpu_only(self, bk_app):
        # 只传 cpu 时，memory 保持为空（创建沙箱时回退默认）
        call_command("upsert_sandbox_config", app_code=bk_app.code, cpu="4")

        config = SandboxAppSettings.objects.get(application=bk_app)
        assert config.cpu == Decimal(4)
        assert config.memory is None

    def test_create_with_max_active_sandbox_count_only(self, bk_app):
        # 只传 max_active_sandbox_count 时, cpu/memory 保持为空 (创建沙箱时回退默认)
        call_command("upsert_sandbox_config", app_code=bk_app.code, max_active_sandbox_count=10)

        config = SandboxAppSettings.objects.get(application=bk_app)
        assert config.max_active_sandbox_count == 10
        assert config.cpu is None
        assert config.memory is None

    def test_invalid_max_active_sandbox_count(self, bk_app):
        with pytest.raises(CommandError, match="must not be negative"):
            call_command("upsert_sandbox_config", app_code=bk_app.code, max_active_sandbox_count=-1)

    def test_partial_update_keeps_other_field(self, bk_app):
        SandboxAppSettings.objects.create(
            application=bk_app, cpu=Decimal(2), memory=Decimal(1), tenant_id=bk_app.tenant_id
        )
        # 只更新 memory，cpu 应保持原值不被覆盖
        call_command("upsert_sandbox_config", app_code=bk_app.code, memory="3")

        config = SandboxAppSettings.objects.get(application=bk_app)
        assert config.cpu == Decimal(2)
        assert config.memory == Decimal(3)

    def test_update_existing_config(self, bk_app):
        SandboxAppSettings.objects.create(
            application=bk_app, cpu=Decimal(2), memory=Decimal(1), tenant_id=bk_app.tenant_id
        )
        call_command("upsert_sandbox_config", app_code=bk_app.code, cpu="3", memory="2")

        config = SandboxAppSettings.objects.get(application=bk_app)
        assert config.cpu == Decimal(3)
        assert config.memory == Decimal(2)

    def test_reset_config(self, bk_app):
        SandboxAppSettings.objects.create(
            application=bk_app, cpu=Decimal(4), memory=Decimal(2), tenant_id=bk_app.tenant_id
        )
        call_command("upsert_sandbox_config", app_code=bk_app.code, reset=True)

        assert not SandboxAppSettings.objects.filter(application=bk_app).exists()

    def test_reset_on_missing_config_is_noop(self, bk_app):
        # 未配置时 reset 不报错
        call_command("upsert_sandbox_config", app_code=bk_app.code, reset=True)
        assert not SandboxAppSettings.objects.filter(application=bk_app).exists()

    def test_app_not_found(self):
        with pytest.raises(CommandError, match="does not exist"):
            call_command("upsert_sandbox_config", app_code="not-exist-app", cpu="2", memory="1")

    def test_missing_cpu_memory(self, bk_app):
        with pytest.raises(CommandError, match="required"):
            call_command("upsert_sandbox_config", app_code=bk_app.code)

    def test_invalid_cpu_value(self, bk_app):
        with pytest.raises(CommandError, match="Invalid cpu"):
            call_command("upsert_sandbox_config", app_code=bk_app.code, cpu="abc", memory="1")

    @pytest.mark.parametrize(
        ("kwargs", "match"),
        [
            ({"cpu": "0.04"}, "Invalid cpu.*must not be less than"),
            ({"memory": "0.19"}, "Invalid memory.*must not be less than"),
            ({"memory": "NaN"}, "Invalid memory.*must be a number"),
        ],
    )
    def test_reject_invalid_resources(self, bk_app, kwargs, match):
        """低于沙箱 Pod 固定 requests 或非有限数值的配置会被拒绝"""
        with pytest.raises(CommandError, match=match):
            call_command("upsert_sandbox_config", app_code=bk_app.code, **kwargs)
        assert not SandboxAppSettings.objects.filter(application=bk_app).exists()


class TestUpsertE2BCluster:
    """Test pinning the e2b cluster via the upsert_sandbox_config command."""

    @pytest.fixture()
    def e2b_config(self) -> ClusterE2BConfig:
        """给测试集群登记一份启用的 e2b 配置。"""
        return ClusterE2BConfig.objects.create(
            cluster=Cluster.objects.get(name=CLUSTER_NAME_FOR_TESTING),
            control_plane_url="http://e2b-gateway.bcs-system:8080",
            data_plane_address="e2b.example.com",
            api_key="key",
            tenant_id=DEFAULT_TENANT_ID,
        )

    @pytest.fixture()
    def resync(self):
        with mock.patch.object(upsert_sandbox_config, "resync_custom_templates_of") as resync:
            yield resync

    @pytest.mark.usefixtures("e2b_config")
    def test_pin_cluster(self, bk_app, resync):
        call_command("upsert_sandbox_config", app_code=bk_app.code, e2b_cluster=CLUSTER_NAME_FOR_TESTING)

        config = SandboxAppSettings.objects.get(application=bk_app)
        assert config.e2b_cluster_name == CLUSTER_NAME_FOR_TESTING
        assert config.cpu is None
        resync.assert_called_once_with(bk_app)

    def test_other_fields_keep_pinned_cluster(self, bk_app, resync):
        SandboxAppSettings.objects.create(
            application=bk_app, e2b_cluster_name=CLUSTER_NAME_FOR_TESTING, tenant_id=bk_app.tenant_id
        )

        call_command("upsert_sandbox_config", app_code=bk_app.code, cpu="2")

        assert SandboxAppSettings.objects.get(application=bk_app).e2b_cluster_name == CLUSTER_NAME_FOR_TESTING
        resync.assert_not_called()

    def test_reject_cluster_without_e2b(self, bk_app, resync):
        with pytest.raises(CommandError, match="Invalid e2b cluster"):
            call_command("upsert_sandbox_config", app_code=bk_app.code, e2b_cluster=CLUSTER_NAME_FOR_TESTING)
        assert not SandboxAppSettings.objects.filter(application=bk_app).exists()
        resync.assert_not_called()

    def test_clear_cluster(self, bk_app, resync):
        SandboxAppSettings.objects.create(
            application=bk_app, cpu=Decimal(2), e2b_cluster_name=CLUSTER_NAME_FOR_TESTING, tenant_id=bk_app.tenant_id
        )

        call_command("upsert_sandbox_config", app_code=bk_app.code, clear_e2b_cluster=True)

        config = SandboxAppSettings.objects.get(application=bk_app)
        assert config.e2b_cluster_name is None
        assert config.cpu == Decimal(2)
        resync.assert_called_once_with(bk_app)

    def test_reset_with_pinned_cluster_resyncs(self, bk_app, resync):
        SandboxAppSettings.objects.create(
            application=bk_app, e2b_cluster_name=CLUSTER_NAME_FOR_TESTING, tenant_id=bk_app.tenant_id
        )

        call_command("upsert_sandbox_config", app_code=bk_app.code, reset=True)

        assert not SandboxAppSettings.objects.filter(application=bk_app).exists()
        resync.assert_called_once_with(bk_app)

    def test_reset_without_pinned_cluster_skips_resync(self, bk_app, resync):
        SandboxAppSettings.objects.create(application=bk_app, cpu=Decimal(2), tenant_id=bk_app.tenant_id)

        call_command("upsert_sandbox_config", app_code=bk_app.code, reset=True)

        resync.assert_not_called()
