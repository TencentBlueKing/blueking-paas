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

import sys
from typing import Callable, List, Optional

from celery.signals import worker_process_init

from paasng.settings.utils import is_in_celery_worker


def _get_celery_pool_from_argv(argv: List[str]) -> Optional[str]:
    """从 Celery 启动参数里解析 -P / --pool 指定的并发池类型，未显式指定时返回 None。"""

    for idx, arg in enumerate(argv):
        if arg in ("-P", "--pool") and idx + 1 < len(argv):
            return argv[idx + 1].lower()

        if arg.startswith("--pool="):
            return arg.split("=", 1)[1].lower()

        # 兼容短参数紧贴值写法，如 -Psolo / -Pgevent。
        if arg.startswith("-P") and len(arg) > 2:
            return arg[2:].lower()

    return None


def is_in_celery_prefork_worker(argv: Optional[List[str]] = None) -> bool:
    """判断当前是否运行在 Celery prefork worker 中（未指定 -P/--pool 时 Celery 默认使用 prefork）。"""

    resolved_argv = argv if argv is not None else sys.argv
    if not is_in_celery_worker(resolved_argv):
        return False

    pool = _get_celery_pool_from_argv(resolved_argv)
    return pool is None or pool == "prefork"


def run_on_ready_or_worker_fork(func: Callable[[], None]) -> None:
    """普通进程及非 prefork 池立即执行；Celery prefork worker 延后到每个子进程 fork 后再执行。"""

    # solo/threads/gevent 等非 prefork 池不会触发 worker_process_init，必须立刻执行。
    if not is_in_celery_prefork_worker():
        func()
        return

    # 避免在 prefork 父进程提前拉起后台线程或连接，等子进程 fork 完成后由信号触发。
    def _on_worker_process_init(*args, **kwargs) -> None:
        func()

    worker_process_init.connect(_on_worker_process_init, weak=False, dispatch_uid=func)
