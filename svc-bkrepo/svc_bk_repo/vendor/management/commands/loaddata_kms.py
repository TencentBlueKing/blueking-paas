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

"""Chart 开启 KMS 后不再把方案密码和 TLS 私钥写入 fixture。

初始化时若信封中提供 service_plans，则只在内存中替换 fixture 的完整 config，
再沿用 loaddata 和 Plan.config 的加密字段保存；若信封中未配置 service_plans（或缺少对应方案），
则跳过该方案导入，仅导入服务本身，由运维后续在平台管理页面手动创建方案。
三个服务独立构建镜像，因此各自提供同名命令，与 Chart 初始化 Job 配套发布。"""

import json
from collections.abc import Mapping

from django.core.management.base import CommandError
from django.core.management.commands.loaddata import Command as LoadDataCommand

from svc_bk_repo.settings.kms import _decrypt_envelope, is_kms_enabled


class KMSFixtureError(CommandError):
    """只携带安全的方案标识和字段名。"""


class Command(LoadDataCommand):
    help = "从 fixture 导入服务；若 KMS 信封包含 service_plans，则一并导入完整方案配置，否则跳过方案导入"

    def handle(self, *fixture_labels, **options):
        self._kms_enabled = is_kms_enabled()
        self.plan_configs = {}
        # 未开启 KMS 时完全沿用原 loaddata 流程，不要求信封或额外方案配置。
        if not self._kms_enabled:
            return super().handle(*fixture_labels, **options)

        # 各服务的信封可选提供 service_plans，以方案 UUID 为键保存完整配置。
        # 未提供时跳过方案导入，避免把去掉密码的 fixture 写入数据库；运维可后续在页面创建。
        raw_plans = _decrypt_envelope().get("service_plans")
        if raw_plans is None or raw_plans == "":
            self.stderr.write(
                self.style.WARNING(
                    "KMS envelope does not provide service_plans; skipping plan fixtures "
                    "(create plans manually in platform management UI)."
                )
            )
        elif not isinstance(raw_plans, Mapping):
            raise KMSFixtureError("KMS requires service_plans to be a JSON object")
        else:
            self.plan_configs = raw_plans

        try:
            return super().handle(*fixture_labels, **options)
        except KMSFixtureError:
            raise
        except Exception:  # noqa: BLE001
            # Django 的 fixture/数据库异常可能包含字段值；不能将这些值输出到 Job 日志。
            raise CommandError("Unable to import KMS fixtures; transaction rolled back") from None

    def save_obj(self, obj):
        if self._kms_enabled and obj.object._meta.label_lower == "paas_service.plan":
            plan_id = str(obj.object.pk)
            config = self.plan_configs.get(plan_id)
            if config is None or config == "" or (isinstance(config, Mapping) and not config):
                self.stderr.write(
                    self.style.WARNING(
                        f"Skipping plan fixture {plan_id}: not configured in KMS service_plans; "
                        "create it manually in platform management UI."
                    )
                )
                return False
            if not isinstance(config, Mapping):
                raise KMSFixtureError(f"KMS requires a JSON object for service_plans.{plan_id}")
            self._check_passwords(config, plan_id)
            obj.object.config = json.dumps(config, ensure_ascii=False)
        return super().save_obj(obj)

    @staticmethod
    def _check_passwords(config, plan_id):
        # MySQL/RabbitMQ 多服务器配置的每个服务器都需要密码；单服务器与 bkrepo 使用顶层密码。
        entries = config.get("servers") or config.get("clusters") or [config]
        if not isinstance(entries, list) or any(
            not isinstance(entry, Mapping)
            or not isinstance(entry.get("password"), str)
            or not entry["password"].strip()
            for entry in entries
        ):
            raise KMSFixtureError(f"KMS requires passwords for service_plans.{plan_id}")
