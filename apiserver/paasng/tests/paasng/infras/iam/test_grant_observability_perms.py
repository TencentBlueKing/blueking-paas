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

from io import StringIO
from unittest import mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from paasng.infras.iam.members.models import ApplicationGradeManager
from tests.utils.helpers import create_app

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])

COMMAND = "grant_observability_perms"
COMMAND_MODULE = "paasng.infras.iam.members.management.commands.grant_observability_perms"


@pytest.fixture()
def output():
    return StringIO()


@pytest.fixture()
def run(output):
    def _run(*args):
        call_command(COMMAND, *args, stdout=output, stderr=output)

    return _run


@pytest.fixture()
def bk_app_with_space(bk_app):
    ApplicationGradeManager.objects.update_or_create(app_code=bk_app.code, defaults={"grade_manager_id": 42})
    return bk_app


@pytest.fixture()
def get_space():
    with mock.patch(
        f"{COMMAND_MODULE}.get_or_create_bk_monitor_space",
        return_value=(mock.Mock(iam_resource_id="-100"), False),
    ) as m:
        yield m


@pytest.fixture()
def grant():
    with mock.patch(f"{COMMAND_MODULE}.add_monitoring_space_permission") as m:
        yield m


def test_grants_synchronously_without_async_task(run, bk_app_with_space, get_space, grant):
    run("--apps", bk_app_with_space.code)

    # 监控空间已存在时 get_or_create 不会触发授权，必须关闭异步授权并由命令同步补授
    get_space.assert_called_once_with(bk_app_with_space, grant_iam_permission=False)
    grant.assert_called_once_with(bk_app_with_space.code, bk_app_with_space.name, "-100")


def test_dry_run_makes_no_write(run, output, bk_app_with_space, get_space, grant):
    run("--apps", bk_app_with_space.code, "--dry-run")

    assert "不存在，将新建" in output.getvalue()
    get_space.assert_not_called()
    grant.assert_not_called()


def test_continues_after_failure_and_prints_failed_apps(run, output, bk_app_with_space, get_space, grant):
    other_app = create_app()
    ApplicationGradeManager.objects.update_or_create(app_code=other_app.code, defaults={"grade_manager_id": 43})

    def grant_or_fail(app_code, app_name, bk_space_id):
        if app_code == bk_app_with_space.code:
            raise RuntimeError("iam error")

    grant.side_effect = grant_or_fail

    with pytest.raises(CommandError, match="1 个应用授权失败"):
        run("--apps", bk_app_with_space.code, other_app.code)

    assert grant.call_count == 2
    assert "iam error" in output.getvalue()
    assert f"失败的应用: {bk_app_with_space.code}\n" in output.getvalue()


def test_skips_app_without_management_space(run, output, bk_app, get_space, grant):
    ApplicationGradeManager.objects.filter(app_code=bk_app.code).delete()

    with pytest.raises(CommandError):
        run("--apps", bk_app.code)

    # 无管理空间的应用不应白建监控空间
    get_space.assert_not_called()
    grant.assert_not_called()
    assert f"失败的应用: {bk_app.code}\n" in output.getvalue()
