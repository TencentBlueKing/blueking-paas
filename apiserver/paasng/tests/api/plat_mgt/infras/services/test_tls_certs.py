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

"""平台管理 - 增强服务 TLS 证书相关 API"""

import json

import pytest
from django.urls import reverse
from django_dynamic_fixture import G
from rest_framework import status

from paasng.accessories.services.models import Plan, PreCreatedInstance, Service, ServiceCategory
from paasng.core.tenant.user import DEFAULT_TENANT_ID
from tests.paasng.accessories.services.test_tls import DM_TLS_CONFIG

pytestmark = pytest.mark.django_db


@pytest.fixture()
def service() -> Service:
    return G(
        Service,
        name="dmdb",
        category=G(ServiceCategory),
        logo_b64="dummy",
        config={"provider_name": "pool", "tls": True},
    )


@pytest.fixture()
def plan(service: Service) -> Plan:
    """服务已配置自定义 TLS 布局的方案"""
    tls_config = {**DM_TLS_CONFIG, "mount_dir": "/opt/blueking/dm-ssl"}
    service.config = {"provider_name": "pool", "tls": True, "tls_config": tls_config}
    service.save(update_fields=["config"])
    return G(Plan, name="default", service=service, config=json.dumps({}), tenant_id=DEFAULT_TENANT_ID)


def update_service(client, service: Service, config: dict):
    url = reverse("plat_mgt.infras.services.detail", kwargs={"service_id": service.uuid})
    data = {
        "name": service.name,
        "category_id": service.category_id,
        "display_name": "DM",
        "logo": "dummy",
        "description": "desc",
        "long_description": "long",
        "instance_tutorial": "tutorial",
        "is_visible": True,
        "config": config,
    }
    return client.put(url, data=data, format="json")


class TestServiceTLSConfig:
    def test_save(self, plat_mgt_api_client, service):
        """合法的 tls_config 会被保存到服务配置中"""
        resp = update_service(plat_mgt_api_client, service, {"tls": True, "tls_config": DM_TLS_CONFIG})
        assert resp.status_code == status.HTTP_204_NO_CONTENT

        service.refresh_from_db()
        assert service.config["tls_config"] == DM_TLS_CONFIG

    @pytest.mark.parametrize(
        "tls_config",
        [
            pytest.param({"mount_dir": "relative"}, id="mount_dir_not_absolute"),
            pytest.param({"file_names": {"ca": "same.pem", "cert": "same.pem"}}, id="file_names_not_unique"),
            pytest.param({"env_var_names": {"ca": "dm_ca"}}, id="env_var_name_not_upper_case"),
        ],
    )
    def test_reject_invalid(self, plat_mgt_api_client, service, tls_config):
        """非法的 tls_config 返回 400"""
        resp = update_service(plat_mgt_api_client, service, {"tls": True, "tls_config": tls_config})
        assert resp.status_code == status.HTTP_400_BAD_REQUEST


class TestPreCreatedInstanceTLSCerts:
    def create_instance(self, client, plan: Plan, tls: dict):
        url = reverse("plat_mgt.infras.pre_created_instances", kwargs={"plan_id": plan.uuid})
        # credentials 与前端约定为 JSON 字符串
        data = {"config": {"recyclable": True, "tls": tls}, "credentials": '{"host": "127.0.0.1"}'}
        return client.post(url, data=data, format="json")

    def test_cert_without_key_rejected(self, plat_mgt_api_client, plan):
        """客户端证书与私钥必须成对填写, 只填证书时返回 400 且不落库"""
        resp = self.create_instance(plat_mgt_api_client, plan, {"cert": "cert-content"})
        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert not PreCreatedInstance.objects.filter(plan=plan).exists()

    def test_output_tls_layout(self, plat_mgt_api_client, plan):
        """方案详情返回已补齐默认值的挂载布局, 添加实例时据此展示证书路径与环境变量名"""
        url = reverse(
            "plat_mgt.infras.services.plans.detail",
            kwargs={"service_id": plan.service.uuid, "tenant_id": plan.tenant_id, "plan_id": plan.uuid},
        )
        tls_config = plat_mgt_api_client.get(url).json()["tls_config"]

        assert tls_config["mount_dir"] == "/opt/blueking/dm-ssl"
        assert tls_config["secret_name"] == "bkapp-addons-certs-dmdb"
        assert tls_config["env_var_names"] == DM_TLS_CONFIG["env_var_names"]
