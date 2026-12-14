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

import json
from io import StringIO
from unittest.mock import MagicMock, patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from paas_service.base_vendor import InstanceData
from paas_service.models import Plan, Service, ServiceInstance, ServiceInstanceConfig
from svc_mysql.vendor.models import PlanMigration, PlanMigrationStatus

pytestmark = pytest.mark.django_db

APP_CODE = "cw-chaos"
OLD_PASSWORD = "old-secret"
NEW_PASSWORD = "new-secret"


@pytest.fixture
def service() -> Service:
    return Service.objects.create(
        name="gcs_mysql",
        category=1,
        display_name_zh_cn="MySQL",
        display_name_en="MySQL",
    )


@pytest.fixture
def source_plan(service) -> Plan:
    return Plan.objects.create(
        name="plan-a",
        service=service,
        properties={},
        config=json.dumps({"host": "10.0.0.1", "port": 3306, "user": "root", "password": "admin-a"}),
    )


@pytest.fixture
def target_plan(service) -> Plan:
    return Plan.objects.create(
        name="plan-b",
        service=service,
        properties={},
        config=json.dumps({"host": "10.0.0.2", "port": 3306, "user": "root", "password": "admin-b"}),
    )


@pytest.fixture
def other_plan(service) -> Plan:
    return Plan.objects.create(
        name="plan-c",
        service=service,
        properties={},
        config=json.dumps({"host": "10.0.0.3", "port": 3306, "user": "root", "password": "admin-c"}),
    )


def bind_instance(service, plan, module: str, environment: str, *, name: str) -> ServiceInstance:
    """创建一条已绑定到应用的 MySQL 实例。"""
    instance = ServiceInstance.objects.create(
        service=service,
        plan=plan,
        credentials=json.dumps(
            {
                "host": f"old-{environment}.db",
                "port": 10000,
                "name": name,
                "user": name,
                "password": OLD_PASSWORD,
            }
        ),
        config={"extra": "keep", "enable_tls": False},
        tenant_id=plan.tenant_id,
    )
    ServiceInstanceConfig.objects.create(
        instance=instance,
        tenant_id=instance.tenant_id,
        paas_app_info={
            "app_id": "1",
            "app_code": APP_CODE,
            "app_name": "chaos",
            "module": module,
            "environment": environment,
        },
    )
    return instance


def new_database(name: str) -> InstanceData:
    return InstanceData(
        credentials={
            "host": "new.db",
            "port": 10000,
            "name": name,
            "user": name,
            "password": NEW_PASSWORD,
        },
        config={"provider_name": "mysql", "enable_tls": True},
    )


def run_migrate(*args) -> tuple[str, str]:
    stdout, stderr = StringIO(), StringIO()
    call_command("migrate_plan", *args, stdout=stdout, stderr=stderr)
    return stdout.getvalue(), stderr.getvalue()


@pytest.fixture
def provider():
    """挡住真实建库，按调用顺序返回新库凭证。"""
    created = MagicMock()
    created.create.side_effect = [new_database("new-stag"), new_database("new-prod"), new_database("new-api")]
    provider_cls = MagicMock(return_value=created)
    with patch("svc_mysql.vendor.plan_migration.get_provider_cls", return_value=provider_cls):
        yield created


def test_prepare_keeps_instance_and_prints_copy_block(service, source_plan, target_plan, provider):
    """prepare 不改原实例，标准输出是不含密码的复制块，默认覆盖 stag 和 prod。"""
    stag = bind_instance(service, source_plan, "default", "stag", name="old-stag")
    bind_instance(service, source_plan, "default", "prod", name="old-prod")

    stdout, _stderr = run_migrate(
        "prepare", "--app-code", APP_CODE, "--target-plan", "plan-b", "--developer", "contact"
    )

    stag.refresh_from_db()
    assert stag.plan_id == source_plan.pk
    assert stag.get_credentials()["name"] == "old-stag"
    assert "appCode: cw-chaos" in stdout
    assert "envs: stag, prod" in stdout
    assert "developer: contact" in stdout
    assert "GCS_MYSQL_NAME: old-stag" in stdout
    assert "GCS_MYSQL_NAME: new-stag" in stdout
    assert "GCS_MYSQL_NAME: new-prod" in stdout
    assert OLD_PASSWORD not in stdout
    assert NEW_PASSWORD not in stdout
    assert "\033]52;" not in stdout
    assert PlanMigration.objects.filter(status=PlanMigrationStatus.PREPARED).count() == 2


@pytest.mark.parametrize(
    ("extra_args", "expected_ips"),
    [
        ([], ["%"]),
        (["--egress-ip", "10.0.0.8", "--egress-ip", "10.0.0.9"], ["10.0.0.8", "10.0.0.9"]),
    ],
)
def test_prepare_passes_egress_ips(service, source_plan, target_plan, provider, extra_args, expected_ips):
    """新库授权来源默认为 %，传 --egress-ip 时按传入的授权。"""
    bind_instance(service, source_plan, "default", "stag", name="old-stag")

    run_migrate("prepare", "--app-code", APP_CODE, "--target-plan", "plan-b", "--environment", "stag", *extra_args)

    params = provider.create.call_args.kwargs["params"]
    assert json.loads(params["egress_info"]) == {"egress_ips": expected_ips}


def test_prepare_rejects_service_mismatch_before_creating(service, source_plan, target_plan, provider):
    """任一实例所属服务与目标 plan 不同，整批在建库前拒绝。"""
    other_service = Service.objects.create(
        name="other_mysql", category=1, display_name_zh_cn="MySQL", display_name_en="MySQL"
    )
    other_source = Plan.objects.create(name="plan-x", service=other_service, properties={}, config="{}")
    bind_instance(service, source_plan, "default", "stag", name="old-stag")
    bind_instance(other_service, other_source, "default", "prod", name="old-prod")

    with pytest.raises(CommandError, match="所属服务与目标 plan 不一致"):
        run_migrate("prepare", "--app-code", APP_CODE, "--target-plan", "plan-b")

    provider.create.assert_not_called()
    assert not PlanMigration.objects.exists()


def test_prepare_drops_database_when_record_fails(service, source_plan, target_plan, provider):
    """建库之后写记录失败时删掉新库，不留下没有记录的库。"""
    bind_instance(service, source_plan, "default", "stag", name="old-stag")

    with (
        patch.object(PlanMigration.objects, "create", side_effect=RuntimeError("boom")),
        pytest.raises(CommandError, match="预分配失败"),
    ):
        run_migrate("prepare", "--app-code", APP_CODE, "--target-plan", "plan-b", "--environment", "stag")

    provider.delete.assert_called_once()
    assert provider.delete.call_args.args[0].credentials["name"] == "new-stag"
    assert not PlanMigration.objects.exists()


def test_prepare_again_reuses_database(service, source_plan, target_plan, provider):
    """同一目标 plan 再次 prepare 不新建库。"""
    bind_instance(service, source_plan, "default", "stag", name="old-stag")
    run_migrate("prepare", "--app-code", APP_CODE, "--target-plan", "plan-b", "--environment", "stag")

    run_migrate("prepare", "--app-code", APP_CODE, "--target-plan", "plan-b", "--environment", "stag")

    assert provider.create.call_count == 1
    assert PlanMigration.objects.count() == 1


def test_prepare_rejects_different_target_plan(service, source_plan, target_plan, other_plan, provider):
    """已有 prepared 且目标 plan 不同时拒绝，不再建库。"""
    bind_instance(service, source_plan, "default", "stag", name="old-stag")
    run_migrate("prepare", "--app-code", APP_CODE, "--target-plan", "plan-b", "--environment", "stag")

    with pytest.raises(CommandError, match="plan-b"):
        run_migrate("prepare", "--app-code", APP_CODE, "--target-plan", "plan-c", "--environment", "stag")

    assert provider.create.call_count == 1


def test_switch_then_revert_restores_old_credentials(service, source_plan, target_plan, provider):
    """switch 写回目标库且 uuid 不变；revert 恢复旧库，目标库记录还在。"""
    instance = bind_instance(service, source_plan, "default", "stag", name="old-stag")
    original_uuid = instance.uuid
    run_migrate("prepare", "--app-code", APP_CODE, "--target-plan", "plan-b", "--environment", "stag")

    run_migrate("switch", "--app-code", APP_CODE, "--environment", "stag")

    instance.refresh_from_db()
    assert instance.uuid == original_uuid
    assert instance.plan_id == target_plan.pk
    assert instance.get_credentials()["name"] == "new-stag"
    assert PlanMigration.objects.get().status == PlanMigrationStatus.SWITCHED

    run_migrate("revert", "--app-code", APP_CODE, "--environment", "stag")

    instance.refresh_from_db()
    record = PlanMigration.objects.get()
    assert instance.plan_id == source_plan.pk
    assert instance.get_credentials()["name"] == "old-stag"
    assert record.status == PlanMigrationStatus.PREPARED
    assert json.loads(record.target_credentials)["name"] == "new-stag"


def test_status_lists_progress_without_password(service, source_plan, target_plan, provider):
    """status 能区分中间态和已切换，并带上库名，不显示密码。"""
    bind_instance(service, source_plan, "default", "stag", name="old-stag")
    bind_instance(service, source_plan, "default", "prod", name="old-prod")
    run_migrate("prepare", "--app-code", APP_CODE, "--target-plan", "plan-b")
    run_migrate("switch", "--app-code", APP_CODE, "--environment", "prod")

    stdout, _stderr = run_migrate("status", "--app-code", APP_CODE)

    assert "status: prepared" in stdout
    assert "status: switched" in stdout
    assert "source: old-stag.db / old-stag" in stdout
    assert "target: new.db / new-prod" in stdout
    assert "switched_at: -" in stdout
    assert OLD_PASSWORD not in stdout
    assert NEW_PASSWORD not in stdout


def test_second_prepare_supersedes_previous_switched_record(service, source_plan, target_plan, other_plan, provider):
    """A→B 已切换后再 prepare B→C，旧记录变为 superseded，revert 不会把它切回 A。"""
    instance = bind_instance(service, source_plan, "default", "stag", name="old-stag")
    run_migrate("prepare", "--app-code", APP_CODE, "--target-plan", "plan-b", "--environment", "stag")
    run_migrate("switch", "--app-code", APP_CODE, "--environment", "stag")

    run_migrate("prepare", "--app-code", APP_CODE, "--target-plan", "plan-c", "--environment", "stag")

    superseded = PlanMigration.objects.get(source_plan=source_plan, target_plan=target_plan)
    prepared = PlanMigration.objects.get(status=PlanMigrationStatus.PREPARED)
    assert superseded.status == PlanMigrationStatus.SUPERSEDED
    assert prepared.target_plan_id == other_plan.pk

    with pytest.raises(CommandError, match="没有处于 switched"):
        run_migrate("revert", "--app-code", APP_CODE, "--environment", "stag")

    instance.refresh_from_db()
    assert instance.plan_id == target_plan.pk
    assert instance.get_credentials()["name"] == "new-stag"


def test_revert_rejects_when_instance_left_the_target_database(service, source_plan, target_plan, provider):
    """实例已经不在记录的目标库上时，revert 不改实例。"""
    instance = bind_instance(service, source_plan, "default", "stag", name="old-stag")
    run_migrate("prepare", "--app-code", APP_CODE, "--target-plan", "plan-b", "--environment", "stag")
    run_migrate("switch", "--app-code", APP_CODE, "--environment", "stag")
    credentials = instance.get_credentials()
    credentials["host"] = "moved.db"
    instance.credentials = json.dumps(credentials)
    instance.save(update_fields=["credentials"])

    with pytest.raises(CommandError, match="回切失败"):
        run_migrate("revert", "--app-code", APP_CODE, "--environment", "stag")

    instance.refresh_from_db()
    assert instance.get_credentials()["host"] == "moved.db"
    assert PlanMigration.objects.get().status == PlanMigrationStatus.SWITCHED


def test_prepare_preserve_credentials_passes_source_credentials(service, source_plan, target_plan, provider):
    """--preserve-credentials 把源库 name/user/password 与 host/port 透传给 provider.create。"""
    bind_instance(service, source_plan, "default", "stag", name="keep-db")

    run_migrate(
        "prepare",
        "--app-code",
        APP_CODE,
        "--target-plan",
        "plan-b",
        "--environment",
        "stag",
        "--preserve-credentials",
    )

    params = provider.create.call_args.kwargs["params"]
    assert params["preserve_credentials"] is True
    assert params["db_name"] == "keep-db"
    assert params["db_user"] == "keep-db"
    assert params["db_password"] == OLD_PASSWORD
    assert params["source_host"] == "old-stag.db"
    assert params["source_port"] == 10000
