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
import logging

from django.apps import AppConfig
from django.conf import settings

from paasng.utils.celery import run_on_ready_or_worker_fork

logger = logging.getLogger(__name__)


def setup_bk_audit() -> None:
    """按配置注册 bk_audit 的 OTel 日志导出器。"""

    if not settings.BK_AUDIT_DATA_TOKEN or not settings.BK_AUDIT_ENDPOINT:
        logger.info("No bkaudit related config is provided, skip registering")
        return

    # TODO bk_audit SDK 默认的注册方法中要求必须定一个 APP_CODE\SECRET 这两个变量，
    # 并代表应用 ID 和 应用密钥，与开发者中心的定义冲突
    # 故先手动处理，SDK 短期内无法处理这个问题
    from bk_audit.contrib.bk_audit.settings import bk_audit_settings
    from bk_audit.contrib.opentelemetry.setup import setup

    from paasng.misc.audit.client import bk_audit_client

    setup(
        bk_audit_client,
        bk_data_id=bk_audit_settings.bk_data_id,
        bk_data_token=bk_audit_settings.bk_data_token,
        endpoint=bk_audit_settings.ot_endpoint,
    )


class AuditConfig(AppConfig):
    name = "paasng.misc.audit"
    verbose_name = "audit"

    def ready(self):
        from . import handlers  # noqa: F401

        # bk_audit 底层会起 OTel 批量导出和 gRPC 线程，Celery worker 等子进程 fork 后再初始化。
        run_on_ready_or_worker_fork(setup_bk_audit)
