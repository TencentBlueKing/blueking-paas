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

from typing import Callable

from celery.signals import worker_process_init

from paasng.settings.utils import is_in_celery_worker


def run_on_ready_or_worker_fork(func: Callable[[], None], *, dispatch_uid: str | None = None) -> None:
    """在普通进程立即执行；在 Celery prefork worker 中延后到每个子进程 fork 后再执行。"""

    if not is_in_celery_worker():
        func()
        return

    # 避免在 prefork 父进程提前拉起后台线程或连接，子进程 fork 完成后再由信号触发。
    def _on_worker_process_init(*args, **kwargs) -> None:
        func()

    # dispatch_uid 用函数本身（或调用方指定值），重复调用 ready() 不会重复绑定同一回调。
    worker_process_init.connect(_on_worker_process_init, weak=False, dispatch_uid=dispatch_uid or func)
