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

from typing import Any

import pytest

from paasng.accessories.services.tls import TLSConfig

# 达梦驱动要求自定义目录与文件名; servicehub 与 plat_mgt 的部署/接口测试共用同一份自定义布局
DM_TLS_CONFIG: dict[str, Any] = {
    "mount_dir": "/opt/dm-ssl",
    "file_names": {"ca": "ca-cert.pem", "cert": "client-cert.pem", "key": "client-key.pem"},
    "env_var_names": {"ca": "DM_CA_CERT", "cert": "DM_CLIENT_CERT", "key": "DM_CLIENT_KEY"},
}


class TestTLSConfigBuild:
    def test_legacy_when_no_tls_config(self):
        """未配置 tls_config 的服务沿用 provider_name 生成的目录、文件名与 Secret 名"""
        tls_config = TLSConfig.build({"provider_name": "pool"}, "redis", provider_name="pool")

        assert tls_config.mount_dir == "/opt/blueking/bkapp-addons-certs/pool"
        assert tls_config.secret_name == "bkapp-addons-certs-pool"
        assert tls_config.file_names == {"ca": "ca.crt", "cert": "tls.crt", "key": "tls.key"}

    def test_full_custom(self):
        """挂载目录与证书文件名完全自定义 (如达梦驱动的要求)"""
        tls_config = TLSConfig.build({"tls_config": DM_TLS_CONFIG}, "dm", provider_name="pool")

        assert tls_config.mount_dir == "/opt/dm-ssl"
        assert tls_config.file_names == DM_TLS_CONFIG["file_names"]
        assert tls_config.secret_name == "bkapp-addons-certs-dm"

    def test_partial_custom_fills_defaults(self):
        """只配置部分项时, 其余项继续使用默认值, 目录按服务名生成避免互相覆盖"""
        tls_config = TLSConfig.build(
            {"tls_config": {"file_names": {"ca": "custom-ca.crt"}}}, "dm", provider_name="pool"
        )

        assert tls_config.file_names == {"ca": "custom-ca.crt", "cert": "tls.crt", "key": "tls.key"}
        assert tls_config.mount_dir == "/opt/blueking/bkapp-addons-certs/dm"
        assert tls_config.secret_name == "bkapp-addons-certs-dm"

    @pytest.mark.parametrize(
        ("service_name", "expected"),
        [
            pytest.param("DM_DB", "bkapp-addons-certs-dm-db-8326c474", id="uppercase_and_underscore"),
            pytest.param("dm_db", "bkapp-addons-certs-dm-db-602fe97c", id="underscore"),
            pytest.param("dmdb", "bkapp-addons-certs-dmdb", id="already_valid"),
        ],
    )
    def test_secret_name_normalized_for_k8s(self, service_name, expected):
        """服务名允许大写与下划线, 但 Secret 名同时作为挂载卷名, 需要规范化"""
        tls_config = TLSConfig.build({"tls_config": DM_TLS_CONFIG}, service_name)

        assert tls_config.secret_name == expected


class TestTLSConfigMaterials:
    def test_build_env_vars_with_mount_dir(self):
        """配置了挂载目录环境变量名时, 确实下发了证书才把目录路径一并注入 (如达梦的 ssl_path)"""
        tls_config = TLSConfig.build(
            {
                "tls_config": {
                    **DM_TLS_CONFIG,
                    "env_var_names": {**DM_TLS_CONFIG["env_var_names"], "mount_dir": "DM_SSL_PATH"},
                }
            },
            "dm",
        )

        assert tls_config.build_env_vars({"ca": "ca"}) == {
            "DM_CA_CERT": "/opt/dm-ssl/ca-cert.pem",
            "DM_SSL_PATH": "/opt/dm-ssl",
        }
        # 未下发任何证书时不注入目录
        assert tls_config.build_env_vars({}) == {}

    def test_legacy_materials(self):
        """历史配置下证书路径与最终环境变量名保持不变"""
        tls_config = TLSConfig.build({"provider_name": "pool"}, "redis", provider_name="pool")

        assert tls_config.build_env_vars({"ca": "ca", "cert": "cert", "key": "key"}) == {
            "REDIS_CA": "/opt/blueking/bkapp-addons-certs/pool/ca.crt",
            "REDIS_CERT": "/opt/blueking/bkapp-addons-certs/pool/tls.crt",
            "REDIS_CERT_KEY": "/opt/blueking/bkapp-addons-certs/pool/tls.key",
        }
        assert tls_config.build_secret_data({"ca": "ca"}) == {"ca.crt": "ca"}


class TestResolveTLSConfig:
    """实例开通后服务修改 tls_config, 部署侧需要读到开通时的布局"""

    def test_prefers_instance_snapshot(self):
        """已固化布局的实例忽略服务当前配置, 避免与已持久化的凭证路径不一致"""
        tls_config = TLSConfig.build({"provider_name": "pool"}, "redis", provider_name="pool")
        instance_config = {"tls_layout": tls_config.to_snapshot()}

        resolved = TLSConfig.resolve(instance_config, "redis", "pool")

        # 仍使用开通时的布局, 与凭证中的路径一致
        assert resolved.mount_dir == "/opt/blueking/bkapp-addons-certs/pool"
        assert resolved.cert_path("ca") == "/opt/blueking/bkapp-addons-certs/pool/ca.crt"
        assert resolved.secret_name == "bkapp-addons-certs-pool"

    def test_falls_back_to_legacy_layout_without_snapshot(self):
        """没有布局快照的存量实例回退到历史布局, 不能按服务当前配置下发"""
        resolved = TLSConfig.resolve({}, "dm", "pool")

        # 历史布局: 目录与 Secret 名按 provider_name, 文件名用默认值
        assert resolved.mount_dir == "/opt/blueking/bkapp-addons-certs/pool"
        assert resolved.file_names == {"ca": "ca.crt", "cert": "tls.crt", "key": "tls.key"}
        assert resolved.secret_name == "bkapp-addons-certs-pool"
