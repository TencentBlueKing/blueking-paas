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
from http import HTTPStatus
from io import StringIO
from pathlib import Path
from typing import Dict, List
from unittest import mock

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from paasng.infras.iam import utils
from paasng.infras.iam.base.dto import UserGroup
from paasng.infras.iam.constants import APP_DEFAULT_ROLES
from paasng.infras.iam.exceptions import BKIAMApiHTTPError
from paasng.infras.iam.members.models import ApplicationGradeManager, ApplicationUserGroup
from paasng.platform.applications.constants import ApplicationRole
from paasng.platform.applications.models import Application
from tests.utils.helpers import create_app

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])

COMMAND = "migrate_perm_to_iam_v4"
COMMAND_MODULE = "paasng.infras.iam.members.management.commands.migrate_perm_to_iam_v4"

# V3 侧的 ID，由 setup 时写进本地表
V3_SPACE_ID = 101
V3_GROUP_IDS = {ApplicationRole.ADMINISTRATOR: 201, ApplicationRole.DEVELOPER: 202, ApplicationRole.OPERATOR: 203}

# V4 侧的 ID，由 mock 的 V4 backend 返回
V4_SPACE_ID = 901
V4_GROUP_IDS = {ApplicationRole.ADMINISTRATOR: 902, ApplicationRole.DEVELOPER: 903, ApplicationRole.OPERATOR: 904}

# V3 侧各角色的存量成员
V3_MEMBERS = {
    ApplicationRole.ADMINISTRATOR: ["admin1"],
    ApplicationRole.DEVELOPER: ["dev1", "dev2"],
    ApplicationRole.OPERATOR: ["ops1"],
}


def _missing_members_error(usernames: List[str]) -> BKIAMApiHTTPError:
    """V4 对不存在的用户返回 400 INVALID_REQUEST，并整批拒绝"""
    return BKIAMApiHTTPError(
        f"request bkiam api failed, detail: INVALID_REQUEST: some users or departments not found {usernames}",
        status_code=HTTPStatus.BAD_REQUEST,
    )


def _create_app_with_v3_perm(settings) -> Application:
    """造一个已在 V3 侧注册过权限的应用

    应用先在 v3 配置下创建（走 stub 的 V3 客户端），再把环境切回 v4，模拟迁移窗口的状态。
    创建时信号已写过一批 stub ID，这里换成固定值，便于断言迁移前后的变化。
    """
    settings.BK_IAM_VERSION = "v3"
    application = create_app()

    ApplicationGradeManager.objects.filter(app_code=application.code).delete()
    ApplicationUserGroup.objects.filter(app_code=application.code).delete()

    ApplicationGradeManager.objects.create(
        app_code=application.code, grade_manager_id=V3_SPACE_ID, tenant_id=application.tenant_id
    )
    for role, group_id in V3_GROUP_IDS.items():
        ApplicationUserGroup.objects.create(
            app_code=application.code, role=int(role), user_group_id=group_id, tenant_id=application.tenant_id
        )

    settings.BK_IAM_VERSION = "v4"
    return application


class MigrateRunner:
    """调用命令，三份产物统一落在临时目录"""

    def __init__(self, mapping_file: Path):
        self.mapping_file = mapping_file
        self.stdout = StringIO()
        self.stderr = StringIO()

    def __call__(self, *args) -> str:
        call_command(COMMAND, *args, mapping_file=str(self.mapping_file), stdout=self.stdout, stderr=self.stderr)
        return self.output

    @property
    def output(self) -> str:
        return self.stdout.getvalue()

    def read_json(self, filename: str) -> List[Dict]:
        return json.loads((self.mapping_file.parent / filename).read_text())


@pytest.fixture()
def migrate(tmp_path) -> MigrateRunner:
    return MigrateRunner(tmp_path / "mapping.json")


@pytest.fixture()
def bk_app_with_v3_perm(settings) -> Application:
    return _create_app_with_v3_perm(settings)


@pytest.fixture()
def v3_backend() -> mock.Mock:
    by_group_id = {V3_GROUP_IDS[role]: usernames for role, usernames in V3_MEMBERS.items()}

    backend = mock.Mock()
    # admin 拥有全量权限，不该被迁移，命令需要把它过滤掉
    backend.fetch_management_space_members.return_value = ["admin1", "admin"]
    backend.fetch_user_group_members.side_effect = lambda group_id: list(by_group_id.get(group_id, []))
    return backend


@pytest.fixture()
def v4_backend(bk_app_with_v3_perm) -> mock.Mock:
    backend = mock.Mock()
    backend.create_management_space.return_value = V4_SPACE_ID
    backend.create_builtin_user_groups.return_value = [
        UserGroup(
            id=V4_GROUP_IDS[role],
            name=utils.gen_user_group_name(bk_app_with_v3_perm.code, role),
            role=int(role),
            description=utils.gen_user_group_desc(bk_app_with_v3_perm.code, role),
        )
        for role in APP_DEFAULT_ROLES
    ]
    return backend


@pytest.fixture()
def _mock_backends(v3_backend, v4_backend):
    """把命令内部构造的两个 backend 与监控空间查询换成 mock"""
    with (
        mock.patch(f"{COMMAND_MODULE}.BKIAMV3ManagementBackend", return_value=v3_backend),
        mock.patch(f"{COMMAND_MODULE}.BKIAMV4ManagementBackend", return_value=v4_backend),
        mock.patch(
            f"{COMMAND_MODULE}.get_or_create_bk_monitor_space",
            return_value=(mock.Mock(iam_resource_id="-100"), False),
        ),
    ):
        yield


def _added_members(v4_backend: mock.Mock) -> Dict[int, List[str]]:
    return {call.args[0]: call.args[1] for call in v4_backend.add_user_group_members.call_args_list}


@pytest.mark.usefixtures("_mock_backends")
class TestMigrate:
    def test_migrates_members_and_rewrites_local_ids(self, migrate, bk_app_with_v3_perm, v4_backend):
        app_code = bk_app_with_v3_perm.code

        migrate()

        # 管理空间的管理员只能在创建时写齐
        kwargs = v4_backend.create_management_space.call_args.kwargs
        assert kwargs["init_members"] == ["admin1"]
        assert kwargs["bk_space_id"] == "-100"

        assert _added_members(v4_backend) == {
            V4_GROUP_IDS[ApplicationRole.ADMINISTRATOR]: ["admin1"],
            V4_GROUP_IDS[ApplicationRole.DEVELOPER]: ["dev1", "dev2"],
            V4_GROUP_IDS[ApplicationRole.OPERATOR]: ["ops1"],
        }

        # 本地记录换成 V4 的 ID，否则 V4 环境下所有成员操作都会指向不存在的用户组
        assert ApplicationGradeManager.objects.get(app_code=app_code).grade_manager_id == V4_SPACE_ID
        assert {
            ApplicationRole(group.role): group.user_group_id
            for group in ApplicationUserGroup.objects.filter(app_code=app_code)
        } == V4_GROUP_IDS

    def test_mapping_file_keeps_both_ids(self, migrate, bk_app_with_v3_perm):
        migrate()

        records = migrate.read_json("mapping.json")
        assert len(records) == 1

        record = records[0]
        assert record["app_code"] == bk_app_with_v3_perm.code
        assert record["grade_manager"] == {"v3_id": V3_SPACE_ID, "v4_id": V4_SPACE_ID}
        assert {group["role_name"]: (group["v3_id"], group["v4_id"]) for group in record["user_groups"]} == {
            role.name: (V3_GROUP_IDS[role], V4_GROUP_IDS[role]) for role in APP_DEFAULT_ROLES
        }

    def test_rerun_reads_v3_ids_from_mapping_file(self, migrate, bk_app_with_v3_perm, v3_backend):
        """重跑时本地表存的已是 V4 ID，V3 ID 只能从映射文件取"""
        migrate()
        v3_backend.reset_mock()

        migrate()

        v3_backend.fetch_management_space_members.assert_called_once_with(V3_SPACE_ID)
        assert {call.args[0] for call in v3_backend.fetch_user_group_members.call_args_list} == set(
            V3_GROUP_IDS.values()
        )

    def test_only_migrates_specified_apps(self, migrate, settings, bk_app_with_v3_perm):
        other = _create_app_with_v3_perm(settings)

        migrate("--apps", bk_app_with_v3_perm.code)

        assert ApplicationGradeManager.objects.get(app_code=bk_app_with_v3_perm.code).grade_manager_id == V4_SPACE_ID
        # 未指定的应用不受影响，本地 ID 仍是 V3 的值
        assert ApplicationGradeManager.objects.get(app_code=other.code).grade_manager_id == V3_SPACE_ID

    def test_grants_observability_permissions_with_v4_group_ids(self, migrate, bk_app_with_v3_perm, v4_backend):
        with mock.patch(
            f"{COMMAND_MODULE}.get_or_create_bk_monitor_space",
            return_value=(mock.Mock(iam_resource_id="-100"), True),
        ) as get_space:
            migrate()

        # 迁移时本地仍是 V3 的 ID，不能交给按本地 ID 授权的异步任务
        assert get_space.call_args.kwargs["grant_iam_permission"] is False
        user_groups = v4_backend.create_builtin_user_groups.return_value
        for method in ["grant_user_group_policies_in_bk_monitor", "grant_user_group_policies_in_bk_log"]:
            getattr(v4_backend, method).assert_called_once_with("-100", bk_app_with_v3_perm.name, user_groups)

    def test_writes_space_scopes_before_granting(self, migrate, bk_app_with_v3_perm, v4_backend):
        """同名空间已存在时创建请求里的范围不会生效，授权前必须先把监控、日志写进空间范围"""
        with mock.patch(
            f"{COMMAND_MODULE}.get_or_create_bk_monitor_space",
            return_value=(mock.Mock(iam_resource_id="-100"), False),
        ):
            migrate("--operator", "someone")

        v4_backend.update_management_space_scopes.assert_called_once_with(
            V4_SPACE_ID, bk_app_with_v3_perm.code, bk_app_with_v3_perm.name, "-100", operator="someone"
        )
        called = [name for name, _, _ in v4_backend.mock_calls]
        assert called.index("update_management_space_scopes") < called.index("grant_user_group_policies_in_bk_monitor")
        assert called.index("update_management_space_scopes") < called.index("grant_user_group_policies_in_bk_log")

    def test_skip_observability_scope(self, migrate, bk_app_with_v3_perm, v4_backend):
        migrate("--skip-observability-scope")

        assert v4_backend.create_management_space.call_args.kwargs["bk_space_id"] is None
        v4_backend.update_management_space_scopes.assert_not_called()
        v4_backend.grant_user_group_policies_in_bk_monitor.assert_not_called()
        v4_backend.grant_user_group_policies_in_bk_log.assert_not_called()

    def test_exclude_users_are_not_migrated(self, migrate, bk_app_with_v3_perm, v4_backend):
        migrate("--exclude-users", "dev2")

        assert _added_members(v4_backend)[V4_GROUP_IDS[ApplicationRole.DEVELOPER]] == ["dev1"]


@pytest.mark.usefixtures("_mock_backends")
class TestDryRun:
    def test_makes_no_write_at_all(self, migrate, bk_app_with_v3_perm, v4_backend):
        output = migrate("--dry-run")

        v4_backend.create_management_space.assert_not_called()
        v4_backend.create_builtin_user_groups.assert_not_called()
        v4_backend.add_user_group_members.assert_not_called()

        assert ApplicationGradeManager.objects.get(app_code=bk_app_with_v3_perm.code).grade_manager_id == V3_SPACE_ID
        assert not migrate.mapping_file.exists()
        assert "[dry-run]" in output

    def test_allowed_when_env_still_runs_v3(self, migrate, settings, bk_app_with_v3_perm):
        settings.BK_IAM_VERSION = "v3"

        migrate("--dry-run")

    def test_refuses_to_rewrite_ids_when_env_still_runs_v3(self, migrate, settings, bk_app_with_v3_perm):
        settings.BK_IAM_VERSION = "v3"

        with pytest.raises(CommandError, match="BK_IAM_VERSION"):
            migrate()

        assert ApplicationGradeManager.objects.get(app_code=bk_app_with_v3_perm.code).grade_manager_id == V3_SPACE_ID


@pytest.mark.usefixtures("_mock_backends")
class TestMemberFailureTolerance:
    def test_falls_back_to_adding_one_by_one(self, migrate, bk_app_with_v3_perm, v4_backend):
        """批量加成员失败时逐人重试，把影响收敛到单个失效账号"""

        def add_members(group_id, usernames, expired_after_days, operator=None):
            if "dev2" in usernames:
                raise _missing_members_error(["dev2"])

        v4_backend.add_user_group_members.side_effect = add_members

        migrate()

        # dev1 单独重试成功，只有 dev2 被记为失败
        retried = [call.args[1] for call in v4_backend.add_user_group_members.call_args_list]
        assert ["dev1"] in retried
        assert ["dev2"] in retried

        failures = migrate.read_json("migrate_iam_v4_success_records.json")[0]["member_failures"]
        assert [item["username"] for item in failures] == ["dev2"]

        # 单个成员失败不影响本地 ID 改写
        assert ApplicationGradeManager.objects.get(app_code=bk_app_with_v3_perm.code).grade_manager_id == V4_SPACE_ID

    def test_other_bad_request_aborts_without_one_by_one_retry(self, migrate, bk_app_with_v3_perm, v4_backend):
        """非账号缺失导致的 400 视为系统性错误，不逐人重试，避免全部成员被记为失败却把应用记为成功"""
        v4_backend.add_user_group_members.side_effect = BKIAMApiHTTPError(
            "INVALID_REQUEST: invalid members", status_code=HTTPStatus.BAD_REQUEST
        )

        with pytest.raises(CommandError, match="迁移失败"):
            migrate()

        assert v4_backend.add_user_group_members.call_count == 1
        assert ApplicationGradeManager.objects.get(app_code=bk_app_with_v3_perm.code).grade_manager_id == V3_SPACE_ID


@pytest.mark.usefixtures("_mock_backends")
class TestVerifyOnly:
    def test_reports_identical(self, migrate, bk_app_with_v3_perm, v4_backend):
        migrate()

        v4_backend.fetch_management_space_members.return_value = ["admin1"]
        v4_backend.fetch_user_group_members.side_effect = lambda group_id: {
            V4_GROUP_IDS[role]: list(members) for role, members in V3_MEMBERS.items()
        }[group_id]

        assert "一致" in migrate("--verify-only")

    def test_reports_missing_members(self, migrate, bk_app_with_v3_perm, v4_backend):
        migrate()

        v4_backend.fetch_management_space_members.return_value = ["admin1"]
        # V4 的开发者组少了 dev2
        v4_backend.fetch_user_group_members.side_effect = lambda group_id: (
            ["dev1"] if group_id == V4_GROUP_IDS[ApplicationRole.DEVELOPER] else []
        )

        with pytest.raises(CommandError, match="有差异"):
            migrate("--verify-only")

        assert "DEVELOPER" in migrate.output
        assert "dev2" in migrate.output

    def test_app_without_migration_record_is_not_silently_passed(self, migrate, bk_app_with_v3_perm):
        with pytest.raises(CommandError, match="无迁移记录"):
            migrate("--verify-only")

        assert "没有迁移记录" in migrate.output

    def test_unmigrated_snapshot_record_is_not_treated_as_migrated(self, migrate, bk_app_with_v3_perm, v4_backend):
        """只写入了 V3 预快照但尚未完成迁移（v4_id 为 None）的应用，对账时须按无迁移记录报错"""
        migrate.mapping_file.write_text(
            json.dumps(
                [
                    {
                        "app_code": bk_app_with_v3_perm.code,
                        "grade_manager": {"v3_id": V3_SPACE_ID, "v4_id": None},
                        "user_groups": [],
                    }
                ]
            )
        )

        with pytest.raises(CommandError, match="无迁移记录"):
            migrate("--verify-only")

        v4_backend.fetch_management_space_members.assert_not_called()


@pytest.mark.usefixtures("_mock_backends")
class TestMappingSnapshotAndCrashRecovery:
    def test_snapshots_before_v4_writes_and_recovers_after_midway_interrupt(
        self, migrate, settings, bk_app_with_v3_perm, v3_backend, v4_backend
    ):
        """发起任何 V4 写操作前先落盘 V3 快照；中途异常中断后重跑仍能取回原始 V3 ID"""
        second_app = _create_app_with_v3_perm(settings)
        apps = sorted([bk_app_with_v3_perm.code, second_app.code])
        first_code, second_code = apps[0], apps[1]

        snapshot_observed_before_write = False

        def create_space(app_code, app_name, bk_space_id=None, init_members=None):
            nonlocal snapshot_observed_before_write
            if app_code == first_code:
                # 第一次调 V4 写接口时，磁盘上必须已经有全部待迁移应用的 V3 ID 快照
                disk_records = {item["app_code"]: item for item in migrate.read_json("mapping.json")}
                assert set(disk_records) == {first_code, second_code}
                assert disk_records[first_code]["grade_manager"] == {"v3_id": V3_SPACE_ID, "v4_id": None}
                assert disk_records[second_code]["grade_manager"] == {"v3_id": V3_SPACE_ID, "v4_id": None}
                snapshot_observed_before_write = True
                return V4_SPACE_ID
            raise KeyboardInterrupt("simulated interrupt")

        v4_backend.create_management_space.side_effect = create_space

        with pytest.raises(KeyboardInterrupt):
            migrate("--apps", first_code, second_code)

        assert snapshot_observed_before_write is True
        # 第一个应用本地 ID 已改写为 V4，且 finally 已将其 v4_id 刷盘；第二个应用仍保留预快照的 v3_id
        assert ApplicationGradeManager.objects.get(app_code=first_code).grade_manager_id == V4_SPACE_ID
        disk_records = {item["app_code"]: item for item in migrate.read_json("mapping.json")}
        assert disk_records[first_code]["grade_manager"] == {"v3_id": V3_SPACE_ID, "v4_id": V4_SPACE_ID}
        assert disk_records[second_code]["grade_manager"] == {"v3_id": V3_SPACE_ID, "v4_id": None}

        # 恢复正常后重跑：两个应用都必须从映射文件读取 V3_SPACE_ID，绝不能拿本地表的 V4_SPACE_ID 查 V3
        v3_backend.reset_mock()
        v4_backend.create_management_space.side_effect = None
        v4_backend.create_management_space.return_value = V4_SPACE_ID

        migrate("--apps", first_code, second_code)

        assert [call.args[0] for call in v3_backend.fetch_management_space_members.call_args_list] == [
            V3_SPACE_ID,
            V3_SPACE_ID,
        ]


@pytest.mark.usefixtures("_mock_backends")
class TestManagerFailureTolerance:
    def test_falls_back_to_adding_managers_one_by_one(self, migrate, bk_app_with_v3_perm, v3_backend, v4_backend):
        """管理空间含离职管理员时，降级逐人创建并补加其余有效管理员"""
        v3_backend.fetch_management_space_members.return_value = ["admin_left", "admin_ok1", "admin_ok2"]

        def create_space(app_code, app_name, bk_space_id=None, init_members=None):
            if "admin_left" in init_members:
                raise _missing_members_error(["admin_left"])
            return V4_SPACE_ID

        v4_backend.create_management_space.side_effect = create_space

        migrate("--operator", "op_user")

        # 首次批量失败 -> admin_left 单人失败 -> admin_ok1 单人创建成功 -> admin_ok2 通过 add_management_space_members 补加
        init_members_calls = [
            call.kwargs["init_members"] for call in v4_backend.create_management_space.call_args_list
        ]
        assert init_members_calls == [["admin_left", "admin_ok1", "admin_ok2"], ["admin_left"], ["admin_ok1"]]
        v4_backend.add_management_space_members.assert_called_once_with(V4_SPACE_ID, ["admin_ok2"], operator="op_user")

        record = migrate.read_json("migrate_iam_v4_success_records.json")[0]
        assert record["managers"] == ["admin_ok1", "admin_ok2"]
        assert [item["username"] for item in record["member_failures"]] == ["admin_left"]

    @pytest.mark.parametrize(
        (
            "valid_users",
            "cli_args",
            "expected_calls",
            "expected_manager",
            "expected_failures",
        ),
        [
            # 创建者在职：回退到 creator 即成功
            (
                {"creator_user"},
                (),
                [["admin_left"], ["creator_user"]],
                "creator_user",
                ["admin_left"],
            ),
            # 创建者也已离职：继续回退到 --fallback-manager
            (
                {"paas_fallback"},
                ("--fallback-manager", "paas_fallback"),
                [["admin_left"], ["creator_user"], ["paas_fallback"]],
                "paas_fallback",
                ["admin_left", "creator_user"],
            ),
        ],
    )
    def test_falls_back_chain_when_all_v3_managers_left(
        self,
        migrate,
        bk_app_with_v3_perm,
        v3_backend,
        v4_backend,
        valid_users,
        cli_args,
        expected_calls,
        expected_manager,
        expected_failures,
    ):
        """V3 分级管理员全部离职（400）时，按 创建者 -> --fallback-manager 顺序依次回退"""
        v3_backend.fetch_management_space_members.return_value = ["admin_left"]

        def create_space(app_code, app_name, bk_space_id=None, init_members=None):
            if not set(init_members).issubset(valid_users):
                raise _missing_members_error(init_members)
            return V4_SPACE_ID

        v4_backend.create_management_space.side_effect = create_space

        with mock.patch(f"{COMMAND_MODULE}.get_username_by_bkpaas_user_id", return_value="creator_user"):
            migrate(*cli_args)

        init_members_calls = [
            call.kwargs["init_members"] for call in v4_backend.create_management_space.call_args_list
        ]
        assert init_members_calls == expected_calls
        record = migrate.read_json("migrate_iam_v4_success_records.json")[0]
        assert record["managers"] == [expected_manager]
        assert [item["username"] for item in record["member_failures"]] == expected_failures

    def test_uses_fallback_manager_when_no_v3_managers_and_creator_excluded(
        self, migrate, bk_app_with_v3_perm, v3_backend, v4_backend
    ):
        """V3 无分级管理员且创建者在排除名单中时，直接使用 --fallback-manager"""
        v3_backend.fetch_management_space_members.return_value = []

        with mock.patch(f"{COMMAND_MODULE}.get_username_by_bkpaas_user_id", return_value="creator_left"):
            migrate("--exclude-users", "creator_left", "--fallback-manager", "paas_fallback")

        assert v4_backend.create_management_space.call_args.kwargs["init_members"] == ["paas_fallback"]
        record = migrate.read_json("migrate_iam_v4_success_records.json")[0]
        assert record["managers"] == ["paas_fallback"]

    @pytest.mark.parametrize(
        "status_code",
        [HTTPStatus.FORBIDDEN, HTTPStatus.TOO_MANY_REQUESTS, HTTPStatus.INTERNAL_SERVER_ERROR],
    )
    def test_systemic_http_error_aborts_without_fallback_replacement(
        self, migrate, bk_app_with_v3_perm, v3_backend, v4_backend, status_code
    ):
        """首次返回 403/429/500 等系统性错误时（即使后续恢复），不得触发逐人重试或静默替换为兜底管理员"""
        v3_backend.fetch_management_space_members.return_value = ["admin1", "admin2"]
        # 模拟间歇性系统故障：第一次抛系统错误，后续若被调用则会成功返回 V4_SPACE_ID
        v4_backend.create_management_space.side_effect = [
            BKIAMApiHTTPError("systemic error", status_code=status_code),
            V4_SPACE_ID,
        ]

        with pytest.raises(CommandError, match="迁移失败"):
            migrate("--fallback-manager", "paas_fallback")

        # 第一次报错即中止，绝不多发重试请求，也不替换管理员或改写本地 ID
        assert v4_backend.create_management_space.call_count == 1
        assert ApplicationGradeManager.objects.get(app_code=bk_app_with_v3_perm.code).grade_manager_id == V3_SPACE_ID

    def test_systemic_error_during_one_by_one_retry_aborts_app(
        self, migrate, bk_app_with_v3_perm, v3_backend, v4_backend
    ):
        """逐人重试阶段遇到 500 等系统性错误时须立即中止，防止漏加有效管理员却将应用记为成功"""
        v3_backend.fetch_management_space_members.return_value = ["admin_left", "admin_ok1", "admin_ok2"]

        def create_space(app_code, app_name, bk_space_id=None, init_members=None):
            if "admin_left" in init_members:
                raise _missing_members_error(["admin_left"])
            return V4_SPACE_ID

        v4_backend.create_management_space.side_effect = create_space
        v4_backend.add_management_space_members.side_effect = BKIAMApiHTTPError(
            "iam internal error", status_code=HTTPStatus.INTERNAL_SERVER_ERROR
        )

        with pytest.raises(CommandError, match="迁移失败"):
            migrate()

        assert ApplicationGradeManager.objects.get(app_code=bk_app_with_v3_perm.code).grade_manager_id == V3_SPACE_ID

    def test_fails_when_all_candidates_invalid_and_no_fallback_manager(
        self, migrate, bk_app_with_v3_perm, v3_backend, v4_backend
    ):
        """所有候选管理员均不可用且未传 --fallback-manager 时，迁移报错记录失败"""
        v3_backend.fetch_management_space_members.return_value = ["admin_left"]
        v4_backend.create_management_space.side_effect = _missing_members_error(["admin_left"])

        with (
            mock.patch(f"{COMMAND_MODULE}.get_username_by_bkpaas_user_id", return_value="creator_left"),
            pytest.raises(CommandError, match="迁移失败"),
        ):
            migrate()

        failed = migrate.read_json("migrate_iam_v4_failed_records.json")
        assert len(failed) == 1
        assert "--fallback-manager" in failed[0]["exception"]

    def test_rejects_excluded_fallback_manager(self, migrate, bk_app_with_v3_perm):
        with pytest.raises(CommandError, match="--fallback-manager"):
            migrate("--exclude-users", "user_x", "--fallback-manager", "user_x")
