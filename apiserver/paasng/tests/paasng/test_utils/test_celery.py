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

import pytest
from celery.signals import worker_process_init
from django.apps import apps
from django.test import override_settings

from paas_wl.workloads import tracing as wl_tracing_pkg
from paas_wl.workloads.tracing import apps as wl_tracing_apps
from paasng.misc import tracing as tracing_pkg
from paasng.misc.audit import apps as audit_apps
from paasng.misc.tracing import apps as tracing_apps
from paasng.platform.scheduler import apps as scheduler_apps
from paasng.platform.scheduler import jobs
from paasng.utils import celery as celery_utils
from paasng.utils.monitoring import sentry as sentry_mod


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["celery", "-A", "paasng", "worker", "-l", "info"], True),
        (["/usr/local/bin/celery", "-A", "paasng", "worker", "-P", "prefork"], True),
        (["celery", "-A", "paasng", "worker", "--pool=solo"], False),
        (["celery", "-A", "paasng", "worker", "-P", "threads"], False),
        (["celery", "-A", "paasng", "worker", "-Pgevent"], False),
        (["python", "manage.py", "runserver"], False),
    ],
)
def test_is_in_celery_prefork_worker(argv, expected):
    assert celery_utils.is_in_celery_prefork_worker(argv) is expected


def test_celery_worker_defers_fork_unsafe_app_init(monkeypatch):
    called = []
    fake_sentry = lambda: called.append("sentry")  # noqa: E731
    fake_audit = lambda: called.append("audit")  # noqa: E731
    fake_tracing = lambda: called.append("tracing")  # noqa: E731
    fake_wl_tracing = lambda: called.append("wl_tracing")  # noqa: E731

    monkeypatch.setattr(sentry_mod, "init_sentry_sdk", fake_sentry)
    monkeypatch.setattr(audit_apps, "setup_bk_audit", fake_audit)
    monkeypatch.setattr(tracing_apps, "setup_by_settings", fake_tracing)
    monkeypatch.setattr(wl_tracing_apps, "setup_by_settings", fake_wl_tracing)
    monkeypatch.setattr(jobs.scheduler, "start", lambda: called.append("scheduler"))

    tracing_cfg = tracing_apps.TracingConfig("paasng.misc.tracing", tracing_pkg)
    wl_tracing_cfg = wl_tracing_apps.TracingConfig("paas_wl.workloads.tracing", wl_tracing_pkg)

    with override_settings(DISABLE_PERIODICAL_JOBS=False):
        # 非 prefork 池（如 solo）不会触发 worker_process_init，必须立刻执行，仅跳过 APScheduler。
        monkeypatch.setattr(celery_utils, "is_in_celery_prefork_worker", lambda: False)
        monkeypatch.setattr(scheduler_apps, "is_in_celery_worker", lambda: True)
        apps.get_app_config("applications").ready()
        apps.get_app_config("audit").ready()
        tracing_cfg.ready()
        wl_tracing_cfg.ready()
        apps.get_app_config("scheduler").ready()
        assert called == ["sentry", "audit", "tracing", "wl_tracing"]

        called.clear()
        # prefork worker 父进程 ready() 不提前初始化，且重复调用 ready() 不会重复绑定同一回调。
        monkeypatch.setattr(celery_utils, "is_in_celery_prefork_worker", lambda: True)
        try:
            for _ in range(2):
                apps.get_app_config("applications").ready()
                apps.get_app_config("audit").ready()
                tracing_cfg.ready()
                wl_tracing_cfg.ready()
                apps.get_app_config("scheduler").ready()

            assert called == []

            worker_process_init.send(sender=None)
            assert called == ["sentry", "audit", "tracing", "wl_tracing"]
        finally:
            for fn in (fake_sentry, fake_audit, fake_tracing, fake_wl_tracing):
                worker_process_init.disconnect(dispatch_uid=fn)


def test_init_sentry_sdk_rebuilds_task_tracers_in_prefork_worker(monkeypatch):
    rebuilt = []
    monkeypatch.setattr(sentry_mod.sentry_sdk, "init", lambda **kwargs: None)
    monkeypatch.setattr(sentry_mod, "_rebuild_celery_task_tracers", lambda: rebuilt.append(True))

    with override_settings(SENTRY_CONFIG={"dsn": "http://public@127.0.0.1/1"}):
        monkeypatch.setattr(sentry_mod, "is_in_celery_prefork_worker", lambda: False)
        sentry_mod.init_sentry_sdk()
        assert rebuilt == []

        monkeypatch.setattr(sentry_mod, "is_in_celery_prefork_worker", lambda: True)
        sentry_mod.init_sentry_sdk()
        assert rebuilt == [True]
