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

"""Command to upsert the per-app sandbox settings (resource limits, etc.)."""

from decimal import Decimal, InvalidOperation
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from paasng.platform.agent_sandbox.constants import (
    DEFAULT_MAX_ACTIVE_SANDBOX_COUNT,
    DEFAULT_SANDBOX_CPU,
    DEFAULT_SANDBOX_MEMORY,
    MAX_SANDBOX_CPU,
    MAX_SANDBOX_MEMORY,
    MIN_SANDBOX_CPU,
    MIN_SANDBOX_MEMORY,
)
from paasng.platform.agent_sandbox.e2b.clusters import filter_assignable_e2b_cluster, get_pinned_e2b_cluster_name
from paasng.platform.agent_sandbox.e2b.templates import resync_custom_templates_of
from paasng.platform.agent_sandbox.models import SandboxAppSettings
from paasng.platform.applications.models import Application


class Command(BaseCommand):
    """Create or update the per-app sandbox settings.

    Fields left unset fall back to the platform defaults when a sandbox is created.
    ``--cpu`` / ``--memory`` are both the default and the max users may request when creating
    a sandbox; when unset, the default and the max fall back to separate platform values.
    ``--e2b-cluster`` pins new e2b sandboxes of the app to the given cluster; creation fails
    instead of falling back to the allocation policy when that cluster becomes unavailable.

    Example:
        python manage.py upsert_sandbox_config --app_code ai-agent-prod --cpu 4 --memory 2
        python manage.py upsert_sandbox_config --app_code ai-agent-prod --cpu 4
        python manage.py upsert_sandbox_config --app_code ai-agent-prod --max-active-sandbox-count 50
        python manage.py upsert_sandbox_config --app_code ai-agent-prod --e2b-cluster e2b-cluster-1
        python manage.py upsert_sandbox_config --app_code ai-agent-prod --clear-e2b-cluster
        python manage.py upsert_sandbox_config --app_code ai-agent-prod --reset
    """

    help = "Create, update or reset the sandbox settings for an application"

    def add_arguments(self, parser):
        parser.add_argument("--app_code", type=str, required=True, help="Application code")
        parser.add_argument(
            "--cpu",
            type=str,
            help=(
                f"CPU in cores, used as both the default and the max users may request, e.g. 4 "
                f"(when unset: default {DEFAULT_SANDBOX_CPU}, max {MAX_SANDBOX_CPU})"
            ),
        )
        parser.add_argument(
            "--memory",
            type=str,
            help=(
                f"Memory in GB, used as both the default and the max users may request, e.g. 2 "
                f"(when unset: default {DEFAULT_SANDBOX_MEMORY}, max {MAX_SANDBOX_MEMORY})"
            ),
        )
        parser.add_argument(
            "--max-active-sandbox-count",
            dest="max_active_sandbox_count",
            type=int,
            help=f"Max sandboxes the app may keep at the same time, e.g. 100 (platform default: {DEFAULT_MAX_ACTIVE_SANDBOX_COUNT})",
        )
        e2b_cluster_group = parser.add_mutually_exclusive_group()
        e2b_cluster_group.add_argument(
            "--e2b-cluster",
            dest="e2b_cluster",
            type=str,
            help="Pin new e2b sandboxes to this cluster, which must be available to the app's tenant with e2b enabled",
        )
        e2b_cluster_group.add_argument(
            "--clear-e2b-cluster",
            dest="clear_e2b_cluster",
            action="store_true",
            help="Remove the pinned e2b cluster so new e2b sandboxes follow the cluster allocation policy",
        )
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Remove the app's config so it falls back to the platform default",
        )

    def handle(
        self,
        app_code,
        cpu,
        memory,
        max_active_sandbox_count,
        e2b_cluster,
        clear_e2b_cluster,
        reset,
        *args,
        **options,
    ):
        try:
            application = Application.objects.get(code=app_code)
        except Application.DoesNotExist:
            raise CommandError(f"Application '{app_code}' does not exist")

        if reset:
            self._reset(application)
            return

        # 只更新本次显式传入的字段，未传入的字段保持原值（新建时则保持为空，创建沙箱时回退默认）。
        # 两部分都校验通过后再一次性写库，避免只改了一半
        resource_fields = self._parse_resource_fields(cpu, memory, max_active_sandbox_count)
        e2b_cluster_fields = self._parse_e2b_cluster_fields(application, e2b_cluster, clear_e2b_cluster)
        if not resource_fields and not e2b_cluster_fields:
            raise CommandError(
                "at least one of --cpu / --memory / --max_active_sandbox_count / --e2b-cluster / "
                "--clear-e2b-cluster is required unless --reset is used"
            )

        pinned_before = get_pinned_e2b_cluster_name(application)
        config, created = SandboxAppSettings.objects.update_or_create(
            application=application,
            defaults={"tenant_id": application.tenant_id, **resource_fields, **e2b_cluster_fields},
        )
        # 自定义模板只下发到应用可调度的集群，指定集群变了要重新下发，否则新集群上的模板一直不可用
        if config.e2b_cluster_name != pinned_before:
            resync_custom_templates_of(application)

        action = "Created" if created else "Updated"
        self.stdout.write(
            self.style.SUCCESS(
                f"{action} sandbox settings for '{app_code}': "
                f"cpu={config.cpu} core, memory={config.memory} GB, "
                f"max_active_sandbox_count={config.max_active_sandbox_count}, "
                f"e2b_cluster={config.e2b_cluster_name}"
            )
        )

    def _parse_resource_fields(
        self, cpu: str | None, memory: str | None, max_active_sandbox_count: int | None
    ) -> dict[str, Any]:
        """解析资源相关参数，返回本次要更新的字段"""
        fields: dict[str, Any] = {}
        if cpu is not None:
            fields["cpu"] = self._parse_decimal("cpu", cpu, MIN_SANDBOX_CPU)
        if memory is not None:
            fields["memory"] = self._parse_decimal("memory", memory, MIN_SANDBOX_MEMORY)
        if max_active_sandbox_count is not None:
            if max_active_sandbox_count < 0:
                raise CommandError(
                    f"Invalid max_active_sandbox_count value: {max_active_sandbox_count!r}, must not be negative"
                )
            fields["max_active_sandbox_count"] = max_active_sandbox_count
        return fields

    def _parse_e2b_cluster_fields(
        self, application: Application, e2b_cluster: str | None, clear_e2b_cluster: bool
    ) -> dict[str, Any]:
        """解析指定 e2b 集群相关参数，返回本次要更新的字段"""
        if e2b_cluster is not None:
            if not filter_assignable_e2b_cluster(application.tenant_id, e2b_cluster).exists():
                raise CommandError(
                    f"Invalid e2b cluster: {e2b_cluster!r}, it must exist, be available to tenant "
                    f"'{application.tenant_id}' and have e2b enabled"
                )
            return {"e2b_cluster_name": e2b_cluster}
        if clear_e2b_cluster:
            return {"e2b_cluster_name": None}
        return {}

    def _reset(self, application: Application):
        pinned_before = get_pinned_e2b_cluster_name(application)
        deleted, _ = SandboxAppSettings.objects.filter(application=application).delete()
        if pinned_before:
            resync_custom_templates_of(application)
        self.stdout.write(
            self.style.SUCCESS(
                f"Reset sandbox settings for '{application.code}' "
                f"(removed={deleted}), now using platform default: "
                f"cpu={DEFAULT_SANDBOX_CPU} core, memory={DEFAULT_SANDBOX_MEMORY} GB, "
                f"max_active_sandbox_count={DEFAULT_MAX_ACTIVE_SANDBOX_COUNT}, "
                "e2b cluster follows the allocation policy"
            )
        )

    @staticmethod
    def _parse_decimal(field: str, raw: str, min_value: Decimal) -> Decimal:
        try:
            value = Decimal(raw)
        except (InvalidOperation, ValueError):
            raise CommandError(f"Invalid {field} value: {raw!r}, must be a number")
        if not value.is_finite():
            raise CommandError(f"Invalid {field} value: {raw!r}, must be a number")
        if value < min_value:
            raise CommandError(f"Invalid {field} value: {raw!r}, must not be less than {min_value}")
        return value
