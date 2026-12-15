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

import argparse
import json

import yaml
from django.core.management.base import BaseCommand, CommandError

from paasng.plat_admin.initialization.tenant_resources.applier import (
    Action,
    ApplyError,
    Record,
    TenantResourcesApplier,
)
from paasng.plat_admin.initialization.tenant_resources.serializers import TenantResourcesSLZ
from paasng.utils.validators import str2bool


class Command(BaseCommand):
    help = (
        "新增租户时，按 YAML 文件批量写入集群、增强服务方案 / 资源池、绑定策略与日志配置"
        "（只新建缺失数据，已存在则跳过），配置格式参考 paasng/plat_admin/initialization/tenant_resources/example.yaml"
    )

    def add_arguments(self, parser):
        parser.add_argument("--tenant-id", dest="tenant_id", required=True, help="目标租户 ID")
        parser.add_argument(
            "-f", "--file", dest="file_", required=True, type=argparse.FileType(), help="租户资源 YAML 文件路径"
        )
        parser.add_argument(
            "--dry-run", dest="dry_run", default=True, type=str2bool, help="默认只预览变更，传 --dry-run=false 才写入"
        )

    def handle(self, tenant_id: str, file_, dry_run: bool, *args, **options):
        with file_ as fh:
            raw = yaml.safe_load(fh) or {}

        slz = TenantResourcesSLZ(data=raw, context={"tenant_id": tenant_id})
        if not slz.is_valid():
            raise CommandError(f"invalid config: {json.dumps(slz.errors, ensure_ascii=False)}")

        if dry_run:
            self.stdout.write(self.style.WARNING("DRY-RUN: no data will be written, use --dry-run=false to apply"))

        applier = TenantResourcesApplier(tenant_id, slz.validated_data)
        try:
            records = applier.run(dry_run=dry_run, on_record=self._print_record)
        except ApplyError as e:
            raise CommandError(f"preflight check failed, nothing written: {e}")

        if failed := [r for r in records if r.action == Action.FAILED]:
            raise CommandError(
                f"{len(failed)} service(s) failed: {', '.join(r.target for r in failed)}, fix and rerun to complete"
            )
        if dry_run:
            self.stdout.write(self.style.WARNING("DRY-RUN finished, no data written"))
            return
        self.stdout.write(self.style.SUCCESS(f"tenant {tenant_id} resources applied"))

    def _print_record(self, record: Record) -> None:
        msg = f"[{record.kind}] {record.target}: {record.action}"
        if record.detail:
            msg += f" ({record.detail})"

        if record.action == Action.FAILED:
            self.stderr.write(self.style.ERROR(msg))
        elif record.action == Action.SKIP:
            self.stdout.write(msg)
        else:
            self.stdout.write(self.style.SUCCESS(msg))
