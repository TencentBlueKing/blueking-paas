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

from unittest.mock import patch

import pytest

from paasng.bk_plugins.bk_plugins.handlers import (
    on_plugin_member_updated,
    on_pre_deployment,
    on_pre_offline,
)
from paasng.platform.applications.constants import ApplicationType
from paasng.platform.engine.constants import JobStatus
from tests.paasng.platform.engine.setup_utils import create_fake_deployment

pytestmark = pytest.mark.django_db


@pytest.fixture()
def synced_plugin_app(bk_plugin_app):
    bk_plugin_app.bk_plugin_profile.api_gw_id = 1
    bk_plugin_app.bk_plugin_profile.save()
    return bk_plugin_app


@patch("paasng.bk_plugins.bk_plugins.handlers.safe_update_gateway_status")
@patch("paasng.bk_plugins.bk_plugins.handlers.safe_sync_apigw")
def test_on_pre_deployment_sync_when_not_synced(safe_sync_apigw, safe_update_gateway_status, bk_plugin_app):
    deployment = create_fake_deployment(bk_plugin_app.default_module)
    on_pre_deployment(None, deployment=deployment)
    safe_sync_apigw.assert_called_once_with(bk_plugin_app)
    safe_update_gateway_status.assert_not_called()


@pytest.mark.parametrize("app_env", ["prod", "stag"])
@patch("paasng.bk_plugins.bk_plugins.handlers.safe_update_gateway_status")
@patch("paasng.bk_plugins.bk_plugins.handlers.safe_sync_apigw")
def test_on_pre_deployment_enable_when_synced(safe_sync_apigw, safe_update_gateway_status, synced_plugin_app, app_env):
    # 网关已同步过时 (含预发布部署) 将其设为启用, 而不是重新创建
    deployment = create_fake_deployment(synced_plugin_app.default_module, app_environment=app_env)
    on_pre_deployment(None, deployment=deployment)

    safe_sync_apigw.assert_not_called()
    safe_update_gateway_status.assert_called_once_with(synced_plugin_app, enabled=True)


@patch("paasng.bk_plugins.bk_plugins.handlers.safe_update_gateway_status")
@patch("paasng.bk_plugins.bk_plugins.handlers.safe_sync_apigw")
def test_on_pre_deployment_non_plugin(safe_sync_apigw, safe_update_gateway_status, bk_app):
    deployment = create_fake_deployment(bk_app.default_module)

    on_pre_deployment(None, deployment=deployment)

    safe_sync_apigw.assert_not_called()
    safe_update_gateway_status.assert_not_called()


@patch("paasng.bk_plugins.bk_plugins.handlers.safe_update_gateway_status")
def test_on_pre_offline_disable_prod(safe_update_gateway_status, synced_plugin_app, bk_prod_env):
    on_pre_offline(None, env=bk_prod_env)

    safe_update_gateway_status.assert_called_once_with(synced_plugin_app, enabled=False)


@patch("paasng.bk_plugins.bk_plugins.handlers.safe_update_gateway_status")
def test_on_pre_offline_skip_stag(safe_update_gateway_status, synced_plugin_app, bk_stag_env):
    on_pre_offline(None, env=bk_stag_env)

    safe_update_gateway_status.assert_not_called()


@pytest.mark.parametrize(
    ("is_ai_agent_app", "app_type"), [(False, ApplicationType.DEFAULT), (True, ApplicationType.ENGINELESS_APP)]
)
@patch("paasng.bk_plugins.bk_plugins.handlers.safe_update_gateway_status")
def test_on_pre_offline_skip_non_plugin(safe_update_gateway_status, bk_app, bk_prod_env, is_ai_agent_app, app_type):
    bk_app.is_plugin_app = False
    bk_app.is_ai_agent_app = is_ai_agent_app
    bk_app.type = app_type
    bk_app.save(update_fields=["is_plugin_app", "is_ai_agent_app", "type"])

    on_pre_offline(None, env=bk_prod_env)

    safe_update_gateway_status.assert_not_called()


@patch("paasng.bk_plugins.bk_plugins.handlers.safe_update_gateway_status")
def test_on_pre_offline_skip_not_synced(safe_update_gateway_status, bk_plugin_app, bk_prod_env):
    # 网关尚未同步 (从未部署成功创建过网关) 时, 不调用网关
    on_pre_offline(None, env=bk_prod_env)

    safe_update_gateway_status.assert_not_called()


@patch("paasng.bk_plugins.bk_plugins.handlers.safe_update_gateway_status")
def test_on_pre_offline_skip_other_running_prod_env(
    safe_update_gateway_status, synced_plugin_app, bk_prod_env, bk_module_2
):
    # 应用还有另一个模块的正式环境在运行, 下架其中一个正式环境时不能停用网关
    create_fake_deployment(bk_module_2, app_environment="prod", status=JobStatus.SUCCESSFUL.value)

    on_pre_offline(None, env=bk_prod_env)

    safe_update_gateway_status.assert_not_called()


@patch("paasng.bk_plugins.bk_plugins.handlers.sync_plugin_apigw_maintainers")
def test_on_plugin_member_updated_for_plugin(mock_task, bk_plugin_app):
    # 插件应用成员变更应异步投递网关维护者同步任务
    on_plugin_member_updated(None, application=bk_plugin_app)
    mock_task.delay.assert_called_once_with(bk_plugin_app.code)


@patch("paasng.bk_plugins.bk_plugins.handlers.sync_plugin_apigw_maintainers")
def test_on_plugin_member_updated_for_non_plugin(mock_task, bk_app):
    # 非插件应用不应触发任何网关同步动作
    on_plugin_member_updated(None, application=bk_app)
    mock_task.delay.assert_not_called()


@patch("paasng.bk_plugins.bk_plugins.handlers.remove_plugin_apigw_maintainers")
@patch("paasng.bk_plugins.bk_plugins.handlers.sync_plugin_apigw_maintainers")
def test_on_plugin_member_updated_with_removed_usernames(mock_sync, mock_remove, bk_plugin_app):
    # 成员减少时，除全量同步外还需异步投递维护者移除任务
    on_plugin_member_updated(None, application=bk_plugin_app, removed_usernames=["leaver"])

    mock_sync.delay.assert_called_once_with(bk_plugin_app.code)
    mock_remove.delay.assert_called_once_with(bk_plugin_app.code, ["leaver"])


@patch("paasng.bk_plugins.bk_plugins.handlers.remove_plugin_apigw_maintainers")
@patch("paasng.bk_plugins.bk_plugins.handlers.sync_plugin_apigw_maintainers")
def test_on_plugin_member_updated_without_removed_usernames(mock_sync, mock_remove, bk_plugin_app):
    # 仅新增成员时不会传该参数，不应投递移除任务
    on_plugin_member_updated(None, application=bk_plugin_app)

    mock_sync.delay.assert_called_once_with(bk_plugin_app.code)
    mock_remove.delay.assert_not_called()


@patch("paasng.bk_plugins.bk_plugins.handlers.remove_plugin_apigw_maintainers")
def test_on_plugin_member_updated_non_plugin_with_removed_usernames(mock_remove, bk_app):
    # 非插件应用即使传了移除名单也不应投递任务
    on_plugin_member_updated(None, application=bk_app, removed_usernames=["leaver"])

    mock_remove.delay.assert_not_called()
