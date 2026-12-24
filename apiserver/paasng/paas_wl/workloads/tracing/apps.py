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

from django.apps import AppConfig

from paasng.utils.celery import run_on_ready_or_worker_fork

from .setup import setup_by_settings


class TracingConfig(AppConfig):
    name = "paas_wl.workloads.tracing"

    def ready(self):
        # OTel gRPC exporter 会起后台线程，Celery worker 需等子进程 fork 完成后再初始化。
        run_on_ready_or_worker_fork(setup_by_settings)
