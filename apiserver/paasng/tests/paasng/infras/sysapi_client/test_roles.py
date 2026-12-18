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

from paasng.infras.sysapi_client.constants import ClientAction, ClientRole
from paasng.infras.sysapi_client.roles import ClientPermChecker


class TestClientPermChecker:
    def test_initialize(self):
        _ = ClientPermChecker()

    def test_role_can_do_misc(self):
        perm_checker = ClientPermChecker()
        # Test some role and actions randomly
        assert perm_checker.role_can_do(ClientRole.NOBODY, ClientAction.READ_APPLICATIONS) is False
        assert perm_checker.role_can_do(ClientRole.BASIC_READER, ClientAction.READ_APPLICATIONS) is True
        assert perm_checker.role_can_do(ClientRole.BASIC_READER, ClientAction.BIND_DB_SERVICE) is False
        assert perm_checker.role_can_do(ClientRole.LESSCODE, ClientAction.BIND_DB_SERVICE) is True
        assert perm_checker.role_can_do(ClientRole.AIDEV, ClientAction.CREATE_AI_AGENT_APP) is True
        assert perm_checker.role_can_do(ClientRole.BASIC_MAINTAINER, ClientAction.CREATE_AI_AGENT_APP) is False
        assert perm_checker.role_can_do(ClientRole.AIDEV, ClientAction.DEPLOY_APPLICATIONS) is True
        assert perm_checker.role_can_do(ClientRole.BASIC_MAINTAINER, ClientAction.DEPLOY_APPLICATIONS) is False
        assert perm_checker.role_can_do(ClientRole.LESSCODE, ClientAction.DEPLOY_APPLICATIONS) is False
        assert perm_checker.role_can_do(ClientRole.AIDEV, ClientAction.READ_AI_AGENT_APP) is True
        assert perm_checker.role_can_do(ClientRole.BASIC_MAINTAINER, ClientAction.READ_AI_AGENT_APP) is False
        assert perm_checker.role_can_do(ClientRole.LESSCODE, ClientAction.READ_AI_AGENT_APP) is False
        assert perm_checker.role_can_do(ClientRole.AIDEV, ClientAction.MANAGE_AI_AGENT_PROCESS) is True
        assert perm_checker.role_can_do(ClientRole.BASIC_MAINTAINER, ClientAction.MANAGE_AI_AGENT_PROCESS) is False
        assert perm_checker.role_can_do(ClientRole.LESSCODE, ClientAction.MANAGE_AI_AGENT_PROCESS) is False
        # 云 API 管理（查询网关 / MCP Server 与接口、申请权限）只给 AIDEV 与 AppSpark
        assert perm_checker.role_can_do(ClientRole.AIDEV, ClientAction.MANAGE_CLOUD_API) is True
        assert perm_checker.role_can_do(ClientRole.APP_SPARK, ClientAction.MANAGE_CLOUD_API) is True
        assert perm_checker.role_can_do(ClientRole.BASIC_MAINTAINER, ClientAction.MANAGE_CLOUD_API) is False
        assert perm_checker.role_can_do(ClientRole.LESSCODE, ClientAction.MANAGE_CLOUD_API) is False
        assert perm_checker.role_can_do(ClientRole.NOBODY, ClientAction.MANAGE_CLOUD_API) is False

    @pytest.mark.parametrize(
        ("role", "expected"),
        [
            (ClientRole.NOBODY, False),
            (ClientRole.BASIC_READER, False),
            (ClientRole.LIGHT_APP_MAINTAINER, False),
            (ClientRole.BASIC_MAINTAINER, False),
            (ClientRole.LESSCODE, False),
            (ClientRole.APP_SPARK, False),
            (ClientRole.AIDEV, True),
        ],
    )
    def test_manage_plugin_profile_perms(self, role: ClientRole, expected: bool):
        """编辑插件档案 (简介, 联系人, 分类, 使用方), 只给 AIDEV 使用"""
        assert ClientPermChecker().role_can_do(role, ClientAction.MANAGE_PLUGIN_PROFILE) is expected

    @pytest.mark.parametrize(
        ("action", "expected"),
        [
            (ClientAction.UPLOAD_SOURCE_PACKAGE, True),
            (ClientAction.DEPLOY_APPLICATIONS, True),
            (ClientAction.CREATE_APP_SPARK_APP, True),
            (ClientAction.VALIDATE_APP_BASIC_INFO, True),
            # 不继承基础管理角色，也拿不到 AIDEV 的专用动作
            (ClientAction.READ_APPLICATIONS, False),
            (ClientAction.CREATE_AI_AGENT_APP, False),
            (ClientAction.READ_AI_AGENT_APP, False),
            (ClientAction.MANAGE_AI_AGENT_PROCESS, False),
        ],
    )
    def test_app_spark_perms(self, action: ClientAction, expected: bool):
        assert ClientPermChecker().role_can_do(ClientRole.APP_SPARK, action) is expected

    @pytest.mark.parametrize(
        ("role", "expected"),
        [
            (ClientRole.NOBODY, False),
            (ClientRole.BASIC_READER, False),
            (ClientRole.LIGHT_APP_MAINTAINER, False),
            (ClientRole.BASIC_MAINTAINER, True),
            (ClientRole.LESSCODE, True),
            (ClientRole.AIDEV, True),
            (ClientRole.APP_SPARK, True),
        ],
    )
    def test_validate_app_basic_info_perms(self, role: ClientRole, expected: bool):
        assert ClientPermChecker().role_can_do(role, ClientAction.VALIDATE_APP_BASIC_INFO) is expected

    @pytest.mark.parametrize("role", list(ClientRole))
    def test_bind_managed_app_service_perms(self, role: ClientRole):
        """为所管理的应用绑定增强服务只给 APP_SPARK，LessCode 用的是不校验归属的 BIND_DB_SERVICE。"""
        expected = role == ClientRole.APP_SPARK
        assert ClientPermChecker().role_can_do(role, ClientAction.BIND_MANAGED_APP_SERVICE) is expected
        assert ClientPermChecker().role_can_do(ClientRole.APP_SPARK, ClientAction.BIND_DB_SERVICE) is False

    @pytest.mark.parametrize("role", list(ClientRole))
    def test_manage_standalone_services_perms(self, role: ClientRole):
        """独立增强服务实例目前只给 APP_SPARK，其他角色（含 AIDEV、BASIC_MAINTAINER）都不能调。"""
        expected = role == ClientRole.APP_SPARK
        assert ClientPermChecker().role_can_do(role, ClientAction.MANAGE_STANDALONE_SERVICES) is expected

    @pytest.mark.parametrize(
        ("role", "expected"),
        [
            (ClientRole.NOBODY, False),
            (ClientRole.BASIC_READER, False),
            (ClientRole.LIGHT_APP_MAINTAINER, False),
            (ClientRole.BASIC_MAINTAINER, False),
            (ClientRole.LESSCODE, False),
            (ClientRole.APP_SPARK, False),
            # 管理自身应用沙箱只给 NON_SYSTEM_APP_SCOPED_MAINTAINER, AIDEV 也不能调
            (ClientRole.AIDEV, False),
            (ClientRole.NON_SYSTEM_APP_SCOPED_MAINTAINER, True),
        ],
    )
    def test_manage_sandbox_perms(self, role: ClientRole, expected: bool):
        """管理自身应用沙箱 (MANAGE_OWN_APP_SANDBOX) 只给 NON_SYSTEM_APP_SCOPED_MAINTAINER 角色"""
        assert ClientPermChecker().role_can_do(role, ClientAction.MANAGE_OWN_APP_SANDBOX) is expected
