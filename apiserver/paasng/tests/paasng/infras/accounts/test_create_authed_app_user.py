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
from django.core.management import call_command

from paasng.infras.sysapi_client.constants import ClientRole
from paasng.infras.sysapi_client.models import AuthenticatedAppAsClient, SysAPIClient

pytestmark = pytest.mark.django_db


class TestCreateAuthedAppUser:
    def test_register_new_app(self):
        """登记新应用时创建 authed-app-{bk_app_code} 客户端并建立关系"""
        call_command("create_authed_app_user", "--bk_app_code=demo-app", "--role=110")

        client = SysAPIClient.objects.get(name="authed-app-demo-app")
        assert client.role == ClientRole.NON_SYSTEM_APP_SCOPED_MAINTAINER.value
        assert AuthenticatedAppAsClient.objects.get(bk_app_code="demo-app").client_id == client.id

    def test_upgrade_existing_client_role(self):
        """已存在的客户端, 登记命令应更新其角色"""
        client = SysAPIClient.objects.create(name="authed-app-demo-app", role=ClientRole.BASIC_READER.value)
        AuthenticatedAppAsClient.objects.create(bk_app_code="demo-app", client=client)

        call_command("create_authed_app_user", "--bk_app_code=demo-app", "--role=110")

        client.refresh_from_db()
        assert client.role == ClientRole.NON_SYSTEM_APP_SCOPED_MAINTAINER.value
        assert AuthenticatedAppAsClient.objects.get(bk_app_code="demo-app").client_id == client.id
