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

"""为应用的内建用户组补授蓝鲸监控、日志平台的权限

适用于迁移到权限中心 V4 时加了 `--skip-observability-scope`，待监控、日志系统就绪后补授。
与应用创建监控空间后的异步授权走同一个任务：把监控空间纳入管理空间的权限范围，再给三个内建用户组授权。
只读写本地记录的管理空间与用户组 ID，不读 V3、不改成员，可重复执行。

Examples:

    # 预览待处理的应用及其监控空间是否已存在
    python manage.py grant_observability_perms --dry-run

    # 为全量应用补授
    python manage.py grant_observability_perms

    # 只处理指定应用，如重试上一轮失败的应用
    python manage.py grant_observability_perms --apps app-code-1 app-code-2
"""

from typing import List

from django.core.management.base import BaseCommand, CommandError

from paasng.infras.bkmonitorv3.models import BKMonitorSpace
from paasng.infras.bkmonitorv3.shim import get_or_create_bk_monitor_space
from paasng.infras.iam.members.models import ApplicationGradeManager
from paasng.infras.iam.tasks import add_monitoring_space_permission
from paasng.platform.applications.models import Application


class Command(BaseCommand):
    help = "为应用的内建用户组补授蓝鲸监控、日志平台的权限"

    def add_arguments(self, parser):
        parser.add_argument("--apps", dest="app_codes", nargs="*", help="指定应用 code 列表，缺省为全量应用")
        parser.add_argument("--dry-run", action="store_true", help="只打印待处理的应用，不发起任何写请求")

    def handle(self, app_codes: List[str] | None, dry_run: bool, *args, **options):
        applications = self._load_applications(app_codes)
        if not applications:
            self.stdout.write(self.style.WARNING("没有找到待处理的应用"))
            return

        prefix = "[dry-run] " if dry_run else ""
        total = len(applications)
        self.stdout.write(f"{prefix}开始为 {total} 个应用补授监控、日志平台权限")

        # 没有管理空间的应用无从授权，提前排除，避免为其白建监控空间
        app_codes_with_space = set(
            ApplicationGradeManager.objects.filter(app_code__in=[app.code for app in applications]).values_list(
                "app_code", flat=True
            )
        )

        failed_app_codes: List[str] = []
        for idx, application in enumerate(applications, start=1):
            position = f"{idx}/{total} {application.code}"
            if application.code not in app_codes_with_space:
                failed_app_codes.append(application.code)
                self.stderr.write(self.style.ERROR(f"{prefix}{position}: 本地没有管理空间记录，无法授权"))
                continue

            if dry_run:
                has_space = BKMonitorSpace.objects.filter(application=application).exists()
                self.stdout.write(f"{prefix}{position}: 监控空间{'已存在' if has_space else '不存在，将新建'}")
                continue

            try:
                summary = self._grant_single(application)
            except Exception as e:  # noqa: BLE001
                failed_app_codes.append(application.code)
                self.stderr.write(self.style.ERROR(f"{position}: 授权失败, {e}"))
                continue

            self.stdout.write(f"{position}: {summary}")

        self.stdout.write(
            self.style.NOTICE(
                f"{prefix}处理结束，共 {total} 个，成功 {total - len(failed_app_codes)} 个，"
                f"失败 {len(failed_app_codes)} 个"
            )
        )
        if not failed_app_codes:
            return

        # 以空格分隔输出，便于直接粘贴给 --apps 重试
        self.stderr.write(self.style.ERROR(f"{prefix}失败的应用: {' '.join(failed_app_codes)}"))
        if not dry_run:
            raise CommandError(f"{len(failed_app_codes)} 个应用授权失败")

    def _load_applications(self, app_codes: List[str] | None) -> List[Application]:
        applications = Application.objects.filter(is_deleted=False)
        if app_codes:
            applications = applications.filter(code__in=app_codes)

        applications = list(applications.order_by("code"))

        if app_codes:
            missing = set(app_codes) - {app.code for app in applications}
            if missing:
                self.stdout.write(self.style.WARNING(f"以下应用不存在或已删除，将被忽略: {sorted(missing)}"))

        return applications

    @staticmethod
    def _grant_single(application: Application) -> str:
        # 监控空间已存在时不会触发授权，因此关闭其异步授权，统一由下方同步执行
        space, created = get_or_create_bk_monitor_space(application, grant_iam_permission=False)
        add_monitoring_space_permission(application.code, application.name, space.iam_resource_id)
        return f"已授权，bk_space_id={space.iam_resource_id}{'，新建了监控空间' if created else ''}"
