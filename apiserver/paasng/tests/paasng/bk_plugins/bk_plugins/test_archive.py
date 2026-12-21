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

"""插件应用走通用下架流程时, 联动停用插件网关的集成测试"""

import logging
from unittest import mock

import pytest
from bkapi_client_core.exceptions import BKAPIError

from paasng.platform.engine.deploy.archive import start_archive_step
from paasng.platform.engine.models.offline import OfflineOperation
from tests.paasng.platform.engine.setup_utils import create_fake_deployment

pytestmark = pytest.mark.django_db


@pytest.fixture()
def synced_plugin_app(bk_plugin_app):
    """已同步插件网关的插件应用"""
    profile = bk_plugin_app.bk_plugin_profile
    profile.api_gw_id = 1
    profile.api_gw_name = f"bp-{bk_plugin_app.code}"
    profile.save()
    return bk_plugin_app


@pytest.fixture()
def fake_gateway_client():
    """替换插件网关客户端, 记录状态更新调用"""
    with mock.patch("paasng.bk_plugins.bk_plugins.apigw.PluginDefaultAPIGateway._make_api_client") as make_client:
        yield make_client.return_value


@pytest.fixture()
def stub_archive_implement():
    """替换实际回收资源的实现, 避免下架流程依赖集群"""
    with (
        mock.patch("paasng.platform.engine.deploy.archive.operator.BkAppArchiveManager.perform_implement"),
        mock.patch("paasng.platform.engine.deploy.archive.legacy.ApplicationArchiveManager.perform_implement"),
    ):
        yield


class TestPluginArchiveGateway:
    """插件应用正式环境下架时停用网关"""

    @pytest.mark.usefixtures("stub_archive_implement")
    def test_disable_gateway_on_prod_offline(self, synced_plugin_app, bk_prod_env, fake_gateway_client):
        """已同步网关的插件应用下架正式环境, 应停用网关并创建下架任务"""
        create_fake_deployment(synced_plugin_app.default_module, app_environment="prod")

        offline_op = start_archive_step(env=bk_prod_env, operator=synced_plugin_app.owner)

        assert isinstance(offline_op, OfflineOperation)
        fake_gateway_client.update_gateway_status.assert_called_once_with(
            path_params={"api_name": f"bp-{synced_plugin_app.code}"}, data={"status": 0}
        )

    @pytest.mark.usefixtures("stub_archive_implement")
    def test_gateway_failure_does_not_block_offline(self, synced_plugin_app, bk_prod_env, fake_gateway_client, caplog):
        """网关状态接口失败时, 下架任务仍然创建"""
        fake_gateway_client.update_gateway_status.side_effect = BKAPIError("foo error")
        create_fake_deployment(synced_plugin_app.default_module, app_environment="prod")

        with caplog.at_level(logging.ERROR, logger="paasng.bk_plugins.bk_plugins.apigw"):
            offline_op = start_archive_step(env=bk_prod_env, operator=synced_plugin_app.owner)

        assert isinstance(offline_op, OfflineOperation)
        assert OfflineOperation.objects.filter(pk=offline_op.pk).exists()
        assert "Unable to update gateway status" in caplog.text
