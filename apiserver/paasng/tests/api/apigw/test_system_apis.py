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
from operator import attrgetter
from unittest import mock
from unittest.mock import MagicMock, patch

import arrow
import pytest
from django.conf import settings
from django.test.utils import override_settings
from django.utils.translation import override
from django_dynamic_fixture import G
from rest_framework.reverse import reverse

from paas_wl.infras.cluster.models import Cluster
from paasng.accessories.servicehub.constants import Category
from paasng.accessories.servicehub.manager import ServiceObjNotFound
from paasng.accessories.services.models import Plan, Service, ServiceCategory
from paasng.bk_plugins.bk_plugins.exceptions import PluginApiGatewayServiceError
from paasng.bk_plugins.bk_plugins.models import BkPluginDistributor
from paasng.core.tenant.user import DEFAULT_TENANT_ID
from paasng.plat_admin.system.applications import (
    query_default_apps_by_ids,
    query_legacy_apps_by_ids,
    query_uni_apps_by_ids,
    query_uni_apps_by_keyword,
    str_username,
)
from paasng.platform.applications.constants import ApplicationRole, ApplicationType
from paasng.platform.applications.operators import get_contact_info
from paasng.platform.engine.constants import OperationTypes
from paasng.platform.engine.models.operations import ModuleEnvironmentOperations
from tests.paasng.platform.engine.setup_utils import create_fake_deployment
from tests.utils.auth import create_user
from tests.utils.basic import generate_random_string
from tests.utils.helpers import create_app, create_legacy_application

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])


class TestQueryDefaultApps:
    """Test cases for querying apps in default platform"""

    def test_normal(self, bk_app):
        results = query_default_apps_by_ids(
            ids=[bk_app.code], include_inactive_apps=False, include_developers_info=True, tenant_id=DEFAULT_TENANT_ID
        )
        item = results[bk_app.code]
        assert item.name == bk_app.name
        assert item.logo_url == settings.APPLICATION_DEFAULT_LOGO, "should use default logo by default"

    def test_include_inactive_apps(self, bk_app):
        bk_app.is_active = False
        bk_app.save()

        active_apps = query_default_apps_by_ids(
            ids=[bk_app.code], include_inactive_apps=False, include_developers_info=True, tenant_id=DEFAULT_TENANT_ID
        )
        all_apps = query_default_apps_by_ids(
            ids=[bk_app.code], include_inactive_apps=True, include_developers_info=True, tenant_id=DEFAULT_TENANT_ID
        )
        item = all_apps[bk_app.code]
        assert not active_apps
        assert item.name == bk_app.name
        assert item.logo_url == settings.APPLICATION_DEFAULT_LOGO, "should use default logo by default"


class TestQueryLegacyApps:
    """Test cases for querying apps in legacy platform"""

    def test_normal(self):
        app = create_legacy_application()
        results = query_legacy_apps_by_ids(ids=[app.code], include_inactive_apps=False, include_developers_info=True)
        item = results[app.code]
        assert item.name == app.name


class TestQueryUniApps:
    """Test cases for querying apps in both platforms"""

    def test_mixed_platforms(self, bk_app):
        legacy_app = create_legacy_application()

        results = query_uni_apps_by_ids(
            ids=[bk_app.code, legacy_app.code],
            include_inactive_apps=False,
            include_developers_info=True,
            tenant_id=DEFAULT_TENANT_ID,
        )
        assert len(results) == 2
        assert results[bk_app.code].name == bk_app.name
        assert results[bk_app.code].name_en == bk_app.name_en
        assert results[bk_app.code].type == ApplicationType.DEFAULT.value
        assert results[legacy_app.code].name == legacy_app.name
        assert results[legacy_app.code].type == ApplicationType.DEFAULT.value

    @pytest.mark.parametrize(
        ("keyword", "expected_count", "language", "name_field", "tenant_id"),
        [
            ("", 2, "", "name", "default"),
            ("bk_app", 1, "en", "name_en", "default"),
            ("legacy_app", 1, "en", "name", "default"),
        ],
    )
    def test_query_by_keyword(self, bk_app, keyword, expected_count, language, name_field, tenant_id):
        keyword_app = bk_app
        legacy_app = create_legacy_application()

        if keyword == "bk_app":
            keyword = bk_app.code
        elif keyword == "legacy_app":
            keyword_app = legacy_app
            keyword = legacy_app.name

        with override(language, True):
            uni_apps_list = query_uni_apps_by_keyword(
                keyword, offset=0, limit=10, include_inactive_apps=True, tenant_id=tenant_id
            )
            assert len(uni_apps_list) == expected_count

            uni_apps_dict = {app.code: app.name for app in uni_apps_list}
            uni_apps_dict[keyword_app.code] = attrgetter(name_field)(keyword_app)


class TestTenantSysApi:
    @pytest.fixture()
    def tenant1_bk_user_app(self, bk_user):
        app = create_app(owner_username=bk_user.username)
        app.tenant_id = "tenant1"
        app.save()
        return app

    @pytest.fixture()
    def tenant2_app(self):
        app = create_app()
        app.tenant_id = "tenant2"
        app.save()
        return app

    @pytest.mark.parametrize(
        ("enable_multi_tenant", "header_tenant_id", "status_code", "expect_tenant_id"),
        [
            # 未开启多租户，请求头中不用传租户 ID，只返回租户 ID 为 default 的应用
            (False, "", 200, DEFAULT_TENANT_ID),
            # 开启多租户，请求头中不用传租户 ID，抛出 400 异常
            (True, "", 400, ""),
            (True, "tenant1", 200, "tenant1"),
            (True, "tenant2", 200, "tenant2"),
        ],
    )
    def test_query_uni_apps(
        self,
        sys_api_client,
        bk_app,
        tenant1_bk_user_app,
        tenant2_app,
        enable_multi_tenant,
        header_tenant_id,
        status_code,
        expect_tenant_id,
    ):
        with override_settings(ENABLE_MULTI_TENANT_MODE=enable_multi_tenant):
            url = reverse("sys.api.uni_applications.list_by_ids")
            headers = {
                "HTTP_X_BK_TENANT_ID": header_tenant_id,
            }
            response = sys_api_client.get(
                url, {"id": [bk_app.code, tenant1_bk_user_app.code, tenant2_app.code]}, **headers
            )
            assert response.status_code == status_code

            if response.status_code == 200:
                data = response.json()
                for d in data:
                    if d is not None:
                        assert d["tenant_id"] == expect_tenant_id

    @pytest.mark.usefixtures("bk_app")
    @pytest.mark.usefixtures("tenant1_bk_user_app")
    @pytest.mark.usefixtures("tenant2_app")
    @pytest.mark.parametrize(
        ("enable_multi_tenant", "header_tenant_id", "status_code", "expect_count", "expect_tenant_id"),
        [
            # 未开启多租户，请求头中不用传租户 ID，只返回租户 ID 为 default 的应用
            (False, "", 200, 1, DEFAULT_TENANT_ID),
            # 开启多租户，请求头中不用传租户 ID，抛出 400 异常
            (True, "", 400, 0, ""),
            (True, "tenant1", 200, 1, "tenant1"),
            # # tenant2 的应用不属于 bk_user，所以也查不到
            (True, "tenant2", 200, 0, "tenant2"),
        ],
    )
    def test_query_by_username(
        self,
        sys_api_client,
        bk_user,
        enable_multi_tenant,
        header_tenant_id,
        status_code,
        expect_count,
        expect_tenant_id,
    ):
        with override_settings(ENABLE_MULTI_TENANT_MODE=enable_multi_tenant):
            url = reverse("sys.api.uni_applications.list_by_username")
            headers = {
                "HTTP_X_BK_TENANT_ID": header_tenant_id,
            }
            response = sys_api_client.get(url, {"username": bk_user.username}, **headers)
            assert response.status_code == status_code

            if response.status_code == 200:
                data = response.json()
                assert len(data) == expect_count
                for d in data:
                    if d is not None:
                        assert d["tenant_id"] == expect_tenant_id


class TestGetContactInfo:
    """Test cases for getting app's contact info"""

    def test_normal(self, bk_app):
        contact_info = get_contact_info(bk_app)
        assert contact_info.latest_operator == bk_app.owner
        assert contact_info.recent_deployment_operators == []

    @pytest.mark.parametrize(
        ("deployment_infos", "recent_deployment_operators"),
        [
            # username, created_days_delta
            ([("user-a1", 1), ("user-b2", 10)], ["user-a1", "user-b2"]),
            # 'b2' should ignore because it was created too early
            ([("user-a1", 1), ("user-b2", 40)], ["user-a1"]),
        ],
    )
    def test_recent_deployment_operators(
        self, bk_app, bk_module, bk_stag_env, deployment_infos, recent_deployment_operators
    ):
        for username, days_delta in deployment_infos:
            user = create_user(username=username)

            # Create faked deployment and operation object
            deployment = create_fake_deployment(bk_module)
            obj = ModuleEnvironmentOperations.objects.create(
                operator=user,
                app_environment=bk_stag_env,
                application=bk_app,
                operation_type=OperationTypes.ONLINE.value,
                object_uid=deployment.pk,
                tenant_id=bk_app.tenant_id,
            )
            ModuleEnvironmentOperations.objects.filter(pk=obj.pk).update(
                created=arrow.get().shift(days=-days_delta).datetime
            )

        contact_info = get_contact_info(bk_app)
        assert {str_username(u) for u in contact_info.recent_deployment_operators} == set(recent_deployment_operators)


class TestSysLessCodeViewSet:
    @pytest.fixture()
    def mixed_service_mgr(self):
        with mock.patch("paasng.plat_admin.system.views.mixed_service_mgr") as mgr:
            yield mgr

    @pytest.mark.parametrize(
        ("credentials", "expected_code", "expected_content"),
        [
            (
                {},
                400,
                {"code": "CANNOT_READ_INSTANCE_INFO", "detail": "读取增强服务实例信息失败: 无法获取到有效的配置信息."},
            ),
            ({"A": "B"}, 200, {"credentials": {"A": "B"}}),
        ],
    )
    def test_query_db_credentials(
        self,
        mixed_service_mgr,
        bk_app,
        bk_module,
        bk_stag_env,
        sys_lesscode_api_client,
        credentials,
        expected_code,
        expected_content,
    ):
        mixed_service_mgr.get_env_vars.return_value = credentials

        url = (
            f"/sys/api/bkapps/applications/{bk_app.code}"
            f"/modules/{bk_module.name}/envs/stag/lesscode/query_db_credentials"
        )

        response = sys_lesscode_api_client.get(url)
        assert response.status_code == expected_code
        assert response.json() == expected_content


class TestSysAddonsAPIViewSet:
    @pytest.fixture()
    def mixed_service_mgr(self):
        with mock.patch("paasng.plat_admin.system.views.mixed_service_mgr") as mgr:
            yield mgr

    @pytest.fixture()
    def service_name(self):
        return generate_random_string()

    @pytest.fixture()
    def service(self, bk_app):
        # Add a service in database
        category = G(ServiceCategory, id=Category.DATA_STORAGE)
        svc = G(Service, name="mysql", category=category, logo_b64="dummy", config={})
        # Create default plans
        G(Plan, name="plan-1", service=svc)
        return svc

    def test_query_credentials(self, bk_app, bk_module, service_name, mixed_service_mgr, sys_api_client):
        url = f"/sys/api/bkapps/applications/{bk_app.code}/modules/{bk_module.name}/envs/stag/addons/{service_name}/"
        mixed_service_mgr.get_env_vars.return_value = {"FOO": "BAR"}
        response = sys_api_client.get(url)

        assert response.status_code == 200
        assert response.json() == {"credentials": {"FOO": "BAR"}}

    def test_query_credentials_404(self, bk_app, bk_module, service_name, mixed_service_mgr, sys_api_client):
        url = f"/sys/api/bkapps/applications/{bk_app.code}/modules/{bk_module.name}/envs/stag/addons/{service_name}/"
        mixed_service_mgr.find_by_name.side_effect = ServiceObjNotFound

        response = sys_api_client.get(url)
        assert response.status_code == 404


class TestClusterNamespaceInfoViewSet:
    @pytest.fixture(autouse=True)
    def _create_cluster_obj(self, bk_app, _with_wl_apps):
        wl_apps = [app.wl_app for app in bk_app.envs.all()]
        for wl_app in wl_apps:
            Cluster.objects.get_or_create(
                name=wl_app.latest_config.cluster,
                defaults={"annotations": {"bcs_cluster_id": generate_random_string()}},
            )

    def test_list_by_code(self, bk_app, sys_api_client):
        url = f"/sys/api/bkapps/applications/{bk_app.code}/cluster_namespaces/"
        response = sys_api_client.get(url)

        assert response.status_code == 200
        assert len(response.data) == 2
        assert response.data[0]["namespace"]
        assert response.data[0]["bcs_cluster_id"] is not None


@pytest.fixture()
def fake_good_client():
    """Make a fake client which produce successful result"""
    fake_client = MagicMock()
    fake_client.sync_api.return_value = {
        "data": {"id": 1, "name": "foo"},
        "code": 0,
        "result": True,
        "message": "OK",
    }
    empty_payload = {"data": None, "code": 0, "result": True, "message": ""}
    fake_client.grant_permissions.return_value = empty_payload
    fake_client.revoke_permissions.return_value = empty_payload
    fake_client.update_gateway_status.return_value = empty_payload
    return fake_client


class TestSysBkPluginProfileUpdate:
    """测试应用态接口特有的行为"""

    @pytest.fixture
    def distributor_a(self):
        return BkPluginDistributor.objects.create(name="dis_a", code_name="dis_a", bk_app_code="dis_a")

    @pytest.fixture
    def distributor_b(self):
        return BkPluginDistributor.objects.create(name="dis_b", code_name="dis_b", bk_app_code="dis_b")

    @pytest.fixture
    def _stubbed_gateway(self):
        """替换网关服务, 使 grant/revoke 不发起真实的外部调用"""
        with patch("paasng.bk_plugins.bk_plugins.apigw.PluginDefaultAPIGateway") as mock_gw_cls:
            gw_instance = mock_gw_cls.return_value
            gw_instance.sync.return_value = 1
            gw_instance.gw_name = "bp-mocked"
            gw_instance.grant.side_effect = gw_instance.plugin_app.distributors.add
            gw_instance.revoke.side_effect = gw_instance.plugin_app.distributors.remove
            yield mock_gw_cls

    @pytest.fixture
    def profile_app(self, bk_plugin_app, distributor_a):
        """AIDEV 可管理的 AI Agent 插件应用, 已授权 distributor_a 且档案有初始值"""
        bk_plugin_app.is_ai_agent_app = True
        bk_plugin_app.save(update_fields=["is_ai_agent_app"])
        bk_plugin_app.distributors.add(distributor_a)
        profile = bk_plugin_app.bk_plugin_profile
        profile.introduction = "old intro"
        profile.contact = "old_user"
        profile.save()
        return bk_plugin_app

    def _url(self, code: str) -> str:
        return reverse("sys.api.bk_plugins.profile.update", kwargs={"code": code})

    @pytest.mark.usefixtures("_stubbed_gateway")
    def test_patch_updates_profile_and_replaces_distributors(self, profile_app, sys_aidev_api_client, distributor_b):
        """一次请求同时更新档案与使用方, 全部生效"""
        resp = sys_aidev_api_client.patch(
            self._url(profile_app.code),
            data={"introduction": "new intro", "tag": None, "distributors": [distributor_b.code_name]},
            format="json",
        )

        assert resp.status_code == 200
        profile = profile_app.bk_plugin_profile
        profile.refresh_from_db()
        assert profile.introduction == "new intro"
        assert list(profile_app.distributors.values_list("code_name", flat=True)) == ["dis_b"]

    def test_non_aidev_client_denied(self, profile_app, sys_api_client):
        """持有 MANAGE_APPLICATIONS 的 BASIC_MAINTAINER 也被拒 (AC-S01);
        各角色的动作权限矩阵见 test_roles.py, 这里只验证视图挡住非 AIDEV 请求"""
        resp = sys_api_client.patch(self._url(profile_app.code), data={"introduction": "hacked"}, format="json")
        assert resp.status_code == 403

    def test_non_ai_agent_app_rejected(self, bk_app, sys_aidev_api_client):
        """AIDEV 不能操作非 AI Agent 插件应用 (AC-012)"""
        resp = sys_aidev_api_client.patch(self._url(bk_app.code), data={"introduction": "x"}, format="json")
        assert resp.status_code == 403

    def test_atomic_when_distributor_grant_fails(self, profile_app, sys_aidev_api_client):
        """grant 失败: 档案与授权均保持调用前值 (AC-010/011), 无补偿调用"""
        with patch("paasng.bk_plugins.bk_plugins.apigw.PluginDefaultAPIGateway") as mock_gw_cls:
            mock_gw_cls.return_value.grant.side_effect = PluginApiGatewayServiceError("grant failed")
            resp = sys_aidev_api_client.patch(
                self._url(profile_app.code),
                data={"introduction": "should-not-persist", "distributors": ["dis_b"]},
                format="json",
            )

        assert resp.status_code != 200
        profile = profile_app.bk_plugin_profile
        profile.refresh_from_db()
        assert profile.introduction == "old intro"
        assert list(profile_app.distributors.values_list("code_name", flat=True)) == ["dis_a"]
        # grant 第一步就失败, 无已成功操作, 不应产生补偿 revoke
        mock_gw_cls.return_value.revoke.assert_not_called()

    def test_compensate_granted_distributor_on_later_failure(self, profile_app, sys_aidev_api_client, distributor_b):
        """grant dis_b 成功后 revoke dis_a 失败, 补偿撤销已成功的 grant (AC-011)"""
        calls = []

        def grant_side_effect(distributor):
            calls.append(("grant", distributor.code_name))

        def revoke_side_effect(distributor):
            calls.append(("revoke", distributor.code_name))
            raise PluginApiGatewayServiceError("revoke failed")

        with patch("paasng.bk_plugins.bk_plugins.apigw.PluginDefaultAPIGateway") as mock_gw_cls:
            gw_instance = mock_gw_cls.return_value
            gw_instance.sync.return_value = 1
            gw_instance.gw_name = "bp-mocked"
            gw_instance.grant.side_effect = grant_side_effect
            gw_instance.revoke.side_effect = revoke_side_effect

            resp = sys_aidev_api_client.patch(
                self._url(profile_app.code),
                data={"distributors": [distributor_b.code_name]},
                format="json",
            )

        assert resp.status_code != 200
        assert ("grant", "dis_b") in calls
        assert ("revoke", "dis_a") in calls
        compensated = [call.args[0].code_name for call in gw_instance.revoke.call_args_list[1:]]
        assert compensated == ["dis_b"]


class TestSysBkPluginAIGrantedDistributors:
    """Test cases for sys.api.bk_plugins.ai.granted_distributors"""

    @pytest.fixture
    def ai_plugin_app(self, bk_plugin_app):
        bk_plugin_app.is_ai_agent_app = True
        bk_plugin_app.bk_plugin_profile.api_gw_id = 111
        bk_plugin_app.bk_plugin_profile.save()
        bk_plugin_app.save()
        return bk_plugin_app

    @pytest.fixture
    def distributor(self):
        return BkPluginDistributor.objects.create(
            name="test_distributor", code_name="test_distributor", bk_app_code="test_distributor"
        )

    def test_grant_permission(self, ai_plugin_app, distributor, sys_api_client):
        url = reverse(
            "sys.api.bk_plugins.ai.granted_distributors",
            kwargs={"code": ai_plugin_app.code, "distributor_code": distributor.bk_app_code},
        )

        with (
            patch("paasng.bk_plugins.bk_plugins.apigw._handle_distributor_operation"),
        ):
            response = sys_api_client.post(url)
        assert response.status_code == 200
        assert any(item["code_name"] == distributor.code_name for item in response.json())

    def test_revoke_permission(self, ai_plugin_app, distributor, sys_api_client):
        url = reverse(
            "sys.api.bk_plugins.ai.granted_distributors",
            kwargs={"code": ai_plugin_app.code, "distributor_code": distributor.bk_app_code},
        )

        with (
            patch("paasng.bk_plugins.bk_plugins.apigw._handle_distributor_operation"),
        ):
            response = sys_api_client.delete(url)
        assert response.status_code == 200
        assert not any(item["code"] == distributor.code for item in response.json())


class TestSysPluginMembersRoleSync:
    """插件成员角色变更后, 需同步清理网关维护人"""

    def test_delete_members_from_role(self, bk_plugin_app, sys_api_client):
        from paasng.infras.iam.helpers import add_role_members

        add_role_members(bk_plugin_app.code, ApplicationRole.DEVELOPER, "leaver")
        url = reverse(
            "sys.api.plugins_center.bk_plugins.role.members",
            kwargs={"code": bk_plugin_app.code, "role": ApplicationRole.DEVELOPER.value},
        )

        with patch("paasng.bk_plugins.bk_plugins.views.pluginscenter_sys_api.application_member_updated") as signal:
            response = sys_api_client.delete(url, data={"usernames": ["leaver"]}, format="json")

        assert response.status_code == 204
        signal.send.assert_called_once_with(
            sender=bk_plugin_app, application=bk_plugin_app, removed_usernames=["leaver"]
        )
