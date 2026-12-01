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

import pytest
from django_dynamic_fixture import G

from paasng.accessories.services.constants import PreCreatedInstanceAllocationType
from paasng.accessories.services.exceptions import InsufficientResourceError
from paasng.accessories.services.models import Plan, PreCreatedInstance

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True, params=[{"recyclable": True}, {}])
def bk_plan(request, bk_service):
    return G(Plan, config=json.dumps(request.param), service=bk_service)


class TestResourcePoolProvider:
    @pytest.fixture(params=[1, 3])
    def pools(self, request, bk_plan):
        result = []
        for i in range(request.param):
            result.append(G(PreCreatedInstance, plan=bk_plan, credentials=json.dumps({"idx": i})))
        return result

    def test_provision(self, bk_service, bk_plan, pools):
        instance = bk_service.create_service_instance_by_plan(bk_plan, {})
        assert json.loads(instance.credentials)["REDIS_IDX"] == json.loads(pools[0].credentials)["idx"]
        expect = PreCreatedInstance.objects.get(pk=pools[0].pk)
        assert instance.config.pop("__pk__") == str(expect.pk)
        assert instance.config == {
            "enable_tls": False,
            "is_pre_created": True,
            "provider_name": "redis",
            "recyclable": False,
        }
        assert expect.is_allocated

    def test_provision_with_str_config(self, bk_service, bk_plan):
        # 测试 config 为 str 类型时，能够正常运行
        ins = G(
            PreCreatedInstance, plan=bk_plan, config='{\n  "recyclable": true\n}\n', credentials=json.dumps({"idx": 0})
        )
        instance = bk_service.create_service_instance_by_plan(bk_plan, {})
        assert json.loads(instance.credentials)["REDIS_IDX"] == 0
        assert instance.config.pop("__pk__") == str(ins.pk)
        assert instance.config == {
            "enable_tls": False,
            "is_pre_created": True,
            "provider_name": "redis",
            "recyclable": True,
        }
        assert PreCreatedInstance.objects.get(pk=ins.pk).is_allocated

    def test_delete(self, bk_service, bk_plan, pools):
        instance = bk_service.create_service_instance_by_plan(bk_plan, {})
        assert PreCreatedInstance.objects.get(pk=pools[0].pk).is_allocated
        bk_service.delete_service_instance(instance)
        if json.loads(bk_plan.config).get("recyclable", True):
            assert not PreCreatedInstance.objects.get(pk=pools[0].pk).is_allocated
            assert PreCreatedInstance.objects.count() == len(pools)
        else:
            assert PreCreatedInstance.objects.get(pk=pools[0].pk).is_allocated
            assert PreCreatedInstance.objects.count() == len(pools)

    @pytest.mark.parametrize(
        ("policy_binding", "params", "expect_policy"),
        [
            pytest.param(
                # 完全匹配: 三个维度都命中
                {"app_code": ["myapp"], "module_name": ["default"], "env_name": ["prod"]},
                {"application_code": "myapp", "module_name": "default", "env_name": "prod"},
                True,
                id="exact_match_all_dimensions",
            ),
            pytest.param(
                # 通配维度: 策略只绑定 app_code, module_name/env_name 为空(通配)
                {"app_code": ["myapp"]},
                {"application_code": "myapp", "module_name": "default", "env_name": "prod"},
                True,
                id="wildcard_module_and_env",
            ),
            pytest.param(
                # 多值列表: env_name 包含多个可选值, 命中其中一个即可
                {"app_code": ["myapp"], "env_name": ["prod", "stag"]},
                {"application_code": "myapp", "module_name": "default", "env_name": "stag"},
                True,
                id="multi_value_env_match",
            ),
            pytest.param(
                # 不匹配: app_code 不同, 应回退到 FIFO
                {"app_code": ["otherapp"], "module_name": ["default"], "env_name": ["prod"]},
                {"application_code": "myapp", "module_name": "default", "env_name": "prod"},
                False,
                id="app_code_mismatch_fallback_fifo",
            ),
            pytest.param(
                # 不匹配: 策略绑定了 env_name 但 params 提供的 env 不在列表中
                {"app_code": ["myapp"], "env_name": ["prod"]},
                {"application_code": "myapp", "module_name": "default", "env_name": "stag"},
                False,
                id="env_mismatch_fallback_fifo",
            ),
        ],
    )
    def test_provision_with_policy_match(self, bk_service, bk_plan, policy_binding, params, expect_policy):
        """根据不同的 binding_policy 与 params 组合, 验证策略匹配或回退到 FIFO"""
        fifo_ins = G(
            PreCreatedInstance,
            plan=bk_plan,
            allocation_type=PreCreatedInstanceAllocationType.FIFO,
            credentials=json.dumps({"host": "fifo-host"}),
        )
        policy_ins = G(
            PreCreatedInstance,
            plan=bk_plan,
            allocation_type=PreCreatedInstanceAllocationType.POLICY,
            credentials=json.dumps({"host": "policy-host"}),
            binding_policy=policy_binding,
        )

        instance = bk_service.create_service_instance_by_plan(bk_plan, params)

        if expect_policy:
            assert instance.config["__pk__"] == str(policy_ins.pk)
            assert json.loads(instance.credentials)["REDIS_HOST"] == "policy-host"
            assert PreCreatedInstance.objects.get(pk=policy_ins.pk).is_allocated
            assert not PreCreatedInstance.objects.get(pk=fifo_ins.pk).is_allocated
        else:
            assert instance.config["__pk__"] == str(fifo_ins.pk)
            assert json.loads(instance.credentials)["REDIS_HOST"] == "fifo-host"
            assert PreCreatedInstance.objects.get(pk=fifo_ins.pk).is_allocated
            assert not PreCreatedInstance.objects.get(pk=policy_ins.pk).is_allocated

    def test_provision_policy_score_priority(self, bk_service, bk_plan):
        """多个 POLICY 实例均匹配时, 应选中得分最高的 (app_code=3 > module_name=2 > env_name=1)"""
        # 匹配 app_code + module_name, score=5
        low_score_ins = G(
            PreCreatedInstance,
            plan=bk_plan,
            allocation_type=PreCreatedInstanceAllocationType.POLICY,
            credentials=json.dumps({"host": "low-score"}),
            binding_policy={"app_code": ["myapp"], "module_name": ["default"]},
        )
        # 匹配 app_code + module_name + env_name, score=6
        high_score_ins = G(
            PreCreatedInstance,
            plan=bk_plan,
            allocation_type=PreCreatedInstanceAllocationType.POLICY,
            credentials=json.dumps({"host": "high-score"}),
            binding_policy={"app_code": ["myapp"], "module_name": ["default"], "env_name": ["prod"]},
        )

        params = {"application_code": "myapp", "module_name": "default", "env_name": "prod"}
        instance = bk_service.create_service_instance_by_plan(bk_plan, params)

        assert instance.config["__pk__"] == str(high_score_ins.pk)
        assert json.loads(instance.credentials)["REDIS_HOST"] == "high-score"
        assert PreCreatedInstance.objects.get(pk=high_score_ins.pk).is_allocated
        assert not PreCreatedInstance.objects.get(pk=low_score_ins.pk).is_allocated

    def test_provision_raises_when_all_allocated(self, bk_service, bk_plan):
        """所有实例均已分配时, 应抛出 ResourceNotEnoughError"""
        G(PreCreatedInstance, plan=bk_plan, credentials=json.dumps({}), is_allocated=True)

        with pytest.raises(InsufficientResourceError, match="资源不足"):
            bk_service.create_service_instance_by_plan(bk_plan, {})


class TestResourcePoolProviderTLSCredentials:
    """资源池 TLS 证书路径与环境变量名"""

    @pytest.fixture()
    def plan(self, bk_plan) -> Plan:
        return bk_plan

    def _provision(self, bk_service, plan: Plan, tls: dict):
        G(PreCreatedInstance, plan=plan, credentials=json.dumps({"host": "127.0.0.1"}), config={"tls": tls})
        return bk_service.create_service_instance_by_plan(plan, {})

    def test_legacy_paths_when_no_tls_config(self, bk_service, plan):
        """未配置 tls_config 时, 凭证中的证书路径与历史行为一致"""
        instance = self._provision(bk_service, plan, {"ca": "ca", "cert": "cert", "key": "key"})
        creds = json.loads(instance.credentials)

        assert creds["REDIS_CA"] == "/opt/blueking/bkapp-addons-certs/redis/ca.crt"
        assert creds["REDIS_CERT"] == "/opt/blueking/bkapp-addons-certs/redis/tls.crt"
        assert creds["REDIS_CERT_KEY"] == "/opt/blueking/bkapp-addons-certs/redis/tls.key"
        assert instance.config["enable_tls"] is True

    def test_custom_layout_uses_configured_names(self, bk_service, plan):
        """配置了 tls_config 时, 证书路径按目录与文件名生成, 且环境变量名不做前缀改写"""
        bk_service.config = {
            "provider_name": "pool",
            "tls": True,
            "tls_config": {
                "mount_dir": "/opt/dm-ssl",
                "file_names": {"ca": "ca-cert.pem", "cert": "client-cert.pem", "key": "client-key.pem"},
                "env_var_names": {
                    "ca": "DM_CA_CERT",
                    "cert": "DM_CLIENT_CERT",
                    "key": "DM_CLIENT_KEY",
                    "mount_dir": "DM_SSL_PATH",
                },
            },
        }
        bk_service.save(update_fields=["config"])

        instance = self._provision(bk_service, plan, {"ca": "ca", "cert": "cert", "key": "key"})
        creds = json.loads(instance.credentials)

        assert creds["DM_CA_CERT"] == "/opt/dm-ssl/ca-cert.pem"
        assert creds["DM_CLIENT_CERT"] == "/opt/dm-ssl/client-cert.pem"
        assert creds["DM_CLIENT_KEY"] == "/opt/dm-ssl/client-key.pem"
        assert creds["DM_SSL_PATH"] == "/opt/dm-ssl"
        assert "REDIS_CA" not in creds

    def test_ca_only(self, bk_service, plan):
        """只提供 ca 时, 只下发 ca 路径, 不注入客户端证书与私钥"""
        instance = self._provision(bk_service, plan, {"ca": "ca"})
        creds = json.loads(instance.credentials)

        assert creds["REDIS_CA"].endswith("/ca.crt")
        assert "REDIS_CERT" not in creds
        assert "REDIS_CERT_KEY" not in creds
        assert instance.config["enable_tls"] is True

    def test_empty_tls_disables_mount(self, bk_service, plan):
        """三项证书内容均为空时, 视为未开启 TLS"""
        G(PreCreatedInstance, plan=plan, credentials=json.dumps({"host": "127.0.0.1"}), config={"tls": {}})
        instance = bk_service.create_service_instance_by_plan(plan, {})
        creds = json.loads(instance.credentials)

        assert creds == {"REDIS_HOST": "127.0.0.1"}
        assert instance.config["enable_tls"] is False
