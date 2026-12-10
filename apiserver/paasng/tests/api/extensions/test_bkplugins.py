# -*- coding: utf-8 -*-
# TencentBlueKing is pleased to support the open source community by making
# 蓝鲸智云 - PaaS 平台 (BlueKing - PaaS System) available.
# Copyright (C) 2017 THL A29 Limited, a Tencent company. All rights reserved.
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

import logging
from unittest import mock

import pytest
from django_dynamic_fixture import G

from paasng.bk_plugins.bk_plugins.apigw import safe_sync_apigw
from paasng.bk_plugins.bk_plugins.models import BkPluginDistributor
from paasng.infras.iam.helpers import add_role_members
from paasng.infras.iam.permissions.resources.application import AppAction
from paasng.platform.applications.constants import ApplicationRole
from paasng.platform.engine.models import ConfigVar
from paasng.utils.basic import get_username_by_bkpaas_user_id
from tests.utils.auth import create_user

logger = logging.getLogger(__name__)

pytestmark = pytest.mark.django_db


def authenticate_as_role(api_client, bk_app, role: ApplicationRole):
    """Log in a non-owner member so the creator's permission exemption does not apply."""

    user = create_user()
    add_role_members(bk_app.code, role, get_username_by_bkpaas_user_id(user.pk))
    api_client.force_authenticate(user=user)
    return user


@pytest.fixture(autouse=True)
def _setup_fixtures():
    # Default distributors
    G(BkPluginDistributor, code_name="sample-dis-1", bk_app_code="sample-dis-1")
    G(BkPluginDistributor, code_name="sample-dis-2", bk_app_code="sample-dis-2")


class TestDistributors:
    def test_list(self, api_client):
        response = api_client.get("/api/bk_plugin_distributors/")
        assert response.status_code == 200, f"error: {response.json()['detail']}"
        assert len(response.json()) == 2


class TestDistributorRels:
    """Test APIS of managing distributors of a single bk_plugin"""

    @pytest.fixture(autouse=True)
    def _do_preparations(self, bk_plugin_app, mock_apigw_api_client):
        safe_sync_apigw(bk_plugin_app)

    def test_update(self, bk_plugin_app, api_client):
        """Test updating a plugin's distributors"""
        response = api_client.put(
            f"/api/bk_plugins/{bk_plugin_app.code}/distributors/", {"distributors": ["sample-dis-1", "sample-dis-2"]}
        )
        assert response.status_code == 200, f"error: {response.json()['detail']}"
        assert len(response.json()) == 2

    def test_integrated(self, bk_plugin_app, api_client):
        """Test both update and list operations"""
        api_client.put(f"/api/bk_plugins/{bk_plugin_app.code}/distributors/", {"distributors": []})
        resp = api_client.get(f"/api/bk_plugins/{bk_plugin_app.code}/distributors/")
        assert len(resp.json()) == 0

        api_client.put(f"/api/bk_plugins/{bk_plugin_app.code}/distributors/", {"distributors": ["sample-dis-1"]})
        resp = api_client.get(f"/api/bk_plugins/{bk_plugin_app.code}/distributors/")
        assert len(resp.json()) == 1

    def test_operator_reads_but_cannot_change_gateway(self, bk_plugin_app, api_client):
        authenticate_as_role(api_client, bk_plugin_app, ApplicationRole.OPERATOR)
        code = bk_plugin_app.code
        assert api_client.get(f"/api/bk_plugins/{code}/distributors/").status_code == 200
        assert api_client.put(f"/api/bk_plugins/{code}/distributors/", {"distributors": []}).status_code == 403

    def test_cloud_api_denial_does_not_save_profile(self, bk_plugin_app, api_client):
        def allow_except_cloud_api(user, application, action):
            return action != AppAction.MANAGE_CLOUD_API

        # 只有基础开发、没有云 API 管理时，带 distributors 的档案请求不能先落库。
        with mock.patch(
            "paasng.infras.accounts.permissions.application.user_has_app_action_perm",
            side_effect=allow_except_cloud_api,
        ):
            response = api_client.patch(
                f"/api/bk_plugins/{bk_plugin_app.code}/profile/",
                {"introduction": "hacked", "distributors": []},
            )

        assert response.status_code == 403
        bk_plugin_app.bk_plugin_profile.refresh_from_db()
        assert bk_plugin_app.bk_plugin_profile.introduction != "hacked"


class TestPluginConfigurationViewSet:
    """Test APIS of syncing configurations"""

    def test_sync(self, bk_plugin_app, sys_api_client):
        module = bk_plugin_app.get_default_module()
        assert ConfigVar.objects.filter(module=module).count() == 0
        response = sys_api_client.post(
            f"/sys/api/plugins_center/bk_plugins/{bk_plugin_app.code}/configuration/",
            data=[{"key": "FOO", "value": "foo"}, {"key": "BAR", "value": "bar"}, {"key": "BAZ", "value": "baz"}],
        )
        assert response.status_code == 200
        assert ConfigVar.objects.filter(module=module).count() == 3
        assert ConfigVar.objects.get(module=module, key="FOO").value == "foo"
        assert ConfigVar.objects.get(module=module, key="BAR").value == "bar"
        assert ConfigVar.objects.get(module=module, key="BAZ").value == "baz"
        response = sys_api_client.post(
            f"/sys/api/plugins_center/bk_plugins/{bk_plugin_app.code}/configuration/",
            data=[
                {"key": "FOO", "value": "foo"},
                {"key": "BAR", "value": "BAR"},
            ],
        )
        assert response.status_code == 200
        assert ConfigVar.objects.filter(module=module).count() == 2
        assert ConfigVar.objects.get(module=module, key="FOO").value == "foo"
        assert ConfigVar.objects.get(module=module, key="BAR").value == "BAR"
