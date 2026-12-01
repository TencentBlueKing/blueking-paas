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

import base64
import json

import pytest
from django.urls import reverse
from django_dynamic_fixture import G
from rest_framework import status

from paasng.accessories.services.models import Plan, PreCreatedInstance, Service, ServiceCategory
from paasng.core.tenant.user import DEFAULT_TENANT_ID

pytestmark = pytest.mark.django_db

DM_TLS_CONFIG = {
    "mount_dir": "/opt/blueking/dm-ssl",
    "file_names": {"ca": "ca-cert.pem", "cert": "client-cert.pem", "key": "client-key.pem"},
    "env_var_names": {
        "ca": "DM_CA_CERT",
        "cert": "DM_CLIENT_CERT",
        "key": "DM_CLIENT_KEY",
        "mount_dir": "DM_SSL_PATH",
    },
}


@pytest.fixture()
def service() -> Service:
    return G(
        Service,
        name="dmdb",
        category=G(ServiceCategory),
        logo_b64="dummy",
        config={"provider_name": "pool", "tls": True},
    )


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
            pytest.param({"mount_dir": "relative"}, id="relative_mount_dir"),
            pytest.param({"mount_dir": "/opt/dm/"}, id="trailing_slash"),
            pytest.param({"mount_dir": "/"}, id="root_mount_dir"),
            pytest.param({"file_names": {"ca": "a/b.pem"}}, id="file_name_separator"),
            pytest.param({"file_names": {"ca": "same.pem", "cert": "same.pem"}}, id="file_name_duplicated"),
            pytest.param({"env_var_names": {"cert": "DM_CLIENT_CERT"}}, id="env_var_cert_without_key"),
            pytest.param({"env_var_names": {"ca": "1DM"}}, id="env_var_invalid_name"),
        ],
    )
    def test_reject_invalid(self, plat_mgt_api_client, service, tls_config):
        """非法的 tls_config 返回 400"""
        resp = update_service(plat_mgt_api_client, service, {"tls": True, "tls_config": tls_config})
        assert resp.status_code == status.HTTP_400_BAD_REQUEST

    @pytest.mark.parametrize(
        "env_var_names",
        [
            pytest.param({"ca": "DM_CA_CERT"}, id="ca_only"),
            pytest.param({"mount_dir": "DM_SSL_PATH"}, id="mount_dir_only"),
            pytest.param(
                {"ca": "DM_CA_CERT", "cert": "DM_CLIENT_CERT", "key": "DM_CLIENT_KEY"}, id="cert_related_three"
            ),
        ],
    )
    def test_accept_partial_env_var_names(self, plat_mgt_api_client, service, env_var_names):
        """单向认证只需 ca, 因此环境变量名允许只配 ca, 也允许只配挂载目录"""
        resp = update_service(
            plat_mgt_api_client, service, {"tls": True, "tls_config": {"env_var_names": env_var_names}}
        )
        assert resp.status_code == status.HTTP_204_NO_CONTENT


class TestPreCreatedInstanceTLSCerts:
    @pytest.fixture()
    def plan(self, service: Service) -> Plan:
        service.config = {"provider_name": "pool", "tls": True, "tls_config": DM_TLS_CONFIG}
        service.save(update_fields=["config"])
        return G(Plan, name="default", service=service, config=json.dumps({}), tenant_id=DEFAULT_TENANT_ID)

    def create_instance(self, client, plan: Plan, tls: dict | None = None):
        url = reverse("plat_mgt.infras.pre_created_instances", kwargs={"plan_id": plan.uuid})
        config: dict = {"recyclable": True}
        if tls is not None:
            config["tls"] = tls
        # credentials 与前端约定为 JSON 字符串
        return client.post(url, data={"config": config, "credentials": '{"host": "127.0.0.1"}'}, format="json")

    def test_without_certs(self, plat_mgt_api_client, plan):
        """三项证书都不填也可以创建实例, 视为未开启 TLS"""
        resp = self.create_instance(plat_mgt_api_client, plan)
        assert resp.status_code == status.HTTP_201_CREATED

        assert "tls" not in PreCreatedInstance.objects.get(plan=plan).config

    def test_ca_only(self, plat_mgt_api_client, plan):
        """单向认证只填 ca"""
        resp = self.create_instance(plat_mgt_api_client, plan, {"ca": "ca-content"})
        assert resp.status_code == status.HTTP_201_CREATED

        assert PreCreatedInstance.objects.get(plan=plan).config["tls"] == {
            "ca": base64.b64encode(b"ca-content").decode()
        }

    def test_cert_and_key(self, plat_mgt_api_client, plan):
        """双向认证同时填客户端证书与私钥"""
        resp = self.create_instance(plat_mgt_api_client, plan, {"cert": "cert-content", "key": "key-content"})
        assert resp.status_code == status.HTTP_201_CREATED

        assert PreCreatedInstance.objects.get(plan=plan).config["tls"] == {
            "cert": base64.b64encode(b"cert-content").decode(),
            "key": base64.b64encode(b"key-content").decode(),
        }

    @pytest.mark.parametrize("tls", [{"cert": "cert-content"}, {"key": "key-content"}], ids=["cert", "key"])
    def test_cert_and_key_must_pair(self, plat_mgt_api_client, plan, tls):
        """只填客户端证书或只填私钥时返回 400, 且不落库"""
        resp = self.create_instance(plat_mgt_api_client, plan, tls)
        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert not PreCreatedInstance.objects.filter(plan=plan).exists()

    def test_output_plaintext_certs_and_tls_config(self, plat_mgt_api_client, plan):
        """方案详情返回明文的证书内容与已补齐默认值的挂载配置"""
        self.create_instance(plat_mgt_api_client, plan, {"ca": "ca-content"})

        url = reverse(
            "plat_mgt.infras.services.plans.detail",
            kwargs={"service_id": plan.service.uuid, "tenant_id": plan.tenant_id, "plan_id": plan.uuid},
        )
        detail = plat_mgt_api_client.get(url).json()

        assert detail["pre_created_instances"][0]["config"]["tls"] == {"ca": "ca-content"}
        # 前端据此只读展示环境变量名与证书路径
        assert detail["tls_config"]["mount_dir"] == "/opt/blueking/dm-ssl"
        assert detail["tls_config"]["cert_paths"]["key"] == "/opt/blueking/dm-ssl/client-key.pem"
        assert detail["tls_config"]["env_var_names"]["mount_dir"] == "DM_SSL_PATH"
