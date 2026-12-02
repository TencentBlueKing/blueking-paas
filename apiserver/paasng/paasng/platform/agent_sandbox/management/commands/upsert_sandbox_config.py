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
from paasng.platform.agent_sandbox.models import SandboxAppSettings
from paasng.platform.applications.models import Application


class Command(BaseCommand):
    """Create or update the per-app sandbox settings.

    Fields left unset fall back to the platform defaults when a sandbox is created.
    ``--cpu`` / ``--memory`` are both the default and the max users may request when creating
    a sandbox; when unset, the default and the max fall back to separate platform values.

    Example:
        python manage.py upsert_sandbox_config --app_code ai-agent-prod --cpu 4 --memory 2
        python manage.py upsert_sandbox_config --app_code ai-agent-prod --cpu 4
        python manage.py upsert_sandbox_config --app_code ai-agent-prod --max-active-sandbox-count 50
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
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Remove the app's config so it falls back to the platform default",
        )

    def handle(self, app_code, cpu, memory, max_active_sandbox_count, reset, *args, **options):
        try:
            application = Application.objects.get(code=app_code)
        except Application.DoesNotExist:
            raise CommandError(f"Application '{app_code}' does not exist")

        if reset:
            deleted, _ = SandboxAppSettings.objects.filter(application=application).delete()
            self.stdout.write(
                self.style.SUCCESS(
                    f"Reset sandbox settings for '{app_code}' "
                    f"(removed={deleted}), now using platform default: "
                    f"cpu={DEFAULT_SANDBOX_CPU} core, memory={DEFAULT_SANDBOX_MEMORY} GB, "
                    f"max_active_sandbox_count={DEFAULT_MAX_ACTIVE_SANDBOX_COUNT}"
                )
            )
            return

        if cpu is None and memory is None and max_active_sandbox_count is None:
            raise CommandError(
                "at least one of --cpu / --memory / --max_active_sandbox_count is required unless --reset is used"
            )

        # 只更新本次显式传入的字段，未传入的字段保持原值（新建时则保持为空，创建沙箱时回退默认）。
        update_fields: dict = {"tenant_id": application.tenant_id}
        if cpu is not None:
            update_fields["cpu"] = self._parse_decimal("cpu", cpu, MIN_SANDBOX_CPU)
        if memory is not None:
            update_fields["memory"] = self._parse_decimal("memory", memory, MIN_SANDBOX_MEMORY)
        if max_active_sandbox_count is not None:
            if max_active_sandbox_count < 0:
                raise CommandError(
                    f"Invalid max_active_sandbox_count value: {max_active_sandbox_count!r}, must not be negative"
                )
            update_fields["max_active_sandbox_count"] = max_active_sandbox_count

        config, created = SandboxAppSettings.objects.update_or_create(
            application=application,
            defaults=update_fields,
        )
        action = "Created" if created else "Updated"
        self.stdout.write(
            self.style.SUCCESS(
                f"{action} sandbox settings for '{app_code}': "
                f"cpu={config.cpu} core, memory={config.memory} GB, "
                f"max_active_sandbox_count={config.max_active_sandbox_count}"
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
