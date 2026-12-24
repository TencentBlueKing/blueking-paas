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

import sentry_sdk
from sentry_sdk.integrations.celery import CeleryIntegration
from sentry_sdk.integrations.django import DjangoIntegration
from sentry_sdk.integrations.redis import RedisIntegration
from sentry_sdk.integrations.sqlalchemy import SqlalchemyIntegration

from paasng.utils.celery import is_in_celery_prefork_worker


def init_sentry_sdk():
    """Register celery error events to sentry"""
    from django.conf import settings

    if settings.SENTRY_CONFIG:
        # Remove type ignore when sentry-sdk was upgraded, ref: https://github.com/getsentry/sentry-python/issues/1415
        sentry_sdk.init(  # type: ignore
            dsn=settings.SENTRY_CONFIG["dsn"],
            integrations=[DjangoIntegration(), CeleryIntegration(), SqlalchemyIntegration(), RedisIntegration()],
            # Set traces_sample_rate to 1.0 to capture 100%
            # of transactions for performance monitoring.
            traces_sample_rate=settings.SENTRY_CONFIG.get("traces_sample_rate", 1.0),
            # If you wish to associate users to errors (assuming you are using
            # django.contrib.auth) you may enable sending PII data.
            send_default_pii=True,
        )

        # worker_process_init 晚于 prefork 子进程首次构建 task.__trace__，需重建让 CeleryIntegration 生效。
        if is_in_celery_prefork_worker():
            _rebuild_celery_task_tracers()


def _rebuild_celery_task_tracers() -> None:
    """在 CeleryIntegration 接管 build_tracer 后，重建已缓存的任务执行器。"""
    from celery.app.trace import build_tracer

    from paasng.celery import app

    for name, task in app.tasks.items():
        task.__trace__ = build_tracer(name, task, app.loader, app=app)
