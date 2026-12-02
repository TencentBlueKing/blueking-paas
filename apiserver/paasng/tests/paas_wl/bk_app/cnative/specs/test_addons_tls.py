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

"""增强服务 TLS 证书下发: 验证证书内容与挂载配置的接线"""

from dataclasses import dataclass
from typing import Dict, cast

import pytest
from django_dynamic_fixture import G

from paas_wl.bk_app.cnative.specs.credentials import get_tls_certs_from_addons_rel
from paasng.accessories.servicehub.services import EngineAppInstanceRel
from paasng.accessories.servicehub.tls import get_tls_config
from paasng.accessories.services.models import Plan, PreCreatedInstance, Service
from paasng.accessories.services.tls import TLSConfig

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])

DM_TLS_CONFIG = {
    "mount_dir": "/opt/dm-ssl",
    "file_names": {"ca": "ca-cert.pem", "cert": "client-cert.pem", "key": "client-key.pem"},
    "env_var_names": {"ca": "DM_CA_CERT", "cert": "DM_CLIENT_CERT", "key": "DM_CLIENT_KEY"},
}


@dataclass
class FakeInstance:
    config: Dict


@dataclass
class FakeRelation:
    """只实现证书下发所需的接口"""

    instance: FakeInstance
    service: Service
    plan: Plan

    def get_instance(self):
        return self.instance

    def get_service(self):
        return self.service

    def get_plan(self):
        return self.plan


def make_rel(service: Service, plan: Plan, tls: Dict | None, with_layout: bool = True) -> EngineAppInstanceRel:
    """构造一条已分配的预创建实例关系"""
    pre_created = G(PreCreatedInstance, plan=plan, credentials="{}", config={"tls": tls} if tls else {})
    instance_config = {"is_pre_created": True, "__pk__": str(pre_created.pk), "provider_name": "pool"}
    if with_layout:
        instance_config["tls_layout"] = TLSConfig.build(service.config, service.name, "pool").to_snapshot()
    return cast(
        "EngineAppInstanceRel",
        FakeRelation(
            instance=FakeInstance(config=instance_config),
            service=service,
            plan=plan,
        ),
    )


class TestGetTLSCertsFromAddonsRel:
    def test_uses_custom_layout(self):
        """Secret 名按服务名生成, data key 取配置的证书文件名"""
        service = G(Service, name="dm", config={"provider_name": "pool", "tls": True, "tls_config": DM_TLS_CONFIG})
        plan = G(Plan, config="{}", service=service, name="default")
        rel = make_rel(service, plan, {"ca": "ca-content", "cert": "cert-content", "key": "key-content"})

        assert get_tls_config(rel).secret_name == "bkapp-addons-certs-dm"
        assert get_tls_certs_from_addons_rel(rel) == {
            "ca-cert.pem": "ca-content",
            "client-cert.pem": "cert-content",
            "client-key.pem": "key-content",
        }

    def test_returns_none_without_certs(self):
        """实例未填写任何证书时返回 None, 调用方跳过 Secret 下发"""
        service = G(Service, name="dm", config={"provider_name": "pool", "tls": True, "tls_config": DM_TLS_CONFIG})
        plan = G(Plan, config="{}", service=service, name="default")

        for tls in (None, {"cert": "cert-content"}):
            rel = make_rel(service, plan, tls)
            assert get_tls_certs_from_addons_rel(rel) is None

    def test_falls_back_to_legacy_layout_without_snapshot(self):
        """没有布局快照的存量实例回退到历史布局, 避免与凭证里已固化的路径错位"""
        service = G(Service, name="dm", config={"provider_name": "pool", "tls": True, "tls_config": DM_TLS_CONFIG})
        plan = G(Plan, config="{}", service=service, name="default")
        rel = make_rel(service, plan, {"ca": "ca-content"}, with_layout=False)

        tls_config = get_tls_config(rel)

        # 历史布局: 目录与 Secret 名按 provider_name, 文件名用默认值
        assert tls_config.mount_dir == "/opt/blueking/bkapp-addons-certs/pool"
        assert tls_config.secret_name == "bkapp-addons-certs-pool"
        assert get_tls_certs_from_addons_rel(rel) == {"ca.crt": "ca-content"}
