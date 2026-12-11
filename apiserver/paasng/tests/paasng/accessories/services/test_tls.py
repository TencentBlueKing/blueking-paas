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

# 自定义目录与文件名; servicehub 与 plat_mgt 的部署/接口测试共用同一份自定义布局
DM_TLS_CONFIG: dict[str, Any] = {
    "mount_dir": "/opt/dm-ssl",
    "file_names": {"ca": "ca-cert.pem", "cert": "client-cert.pem", "key": "client-key.pem"},
    "env_var_names": {"ca": "DM_CA_CERT", "cert": "DM_CLIENT_CERT", "key": "DM_CLIENT_KEY"},
}


class TestTLSConfig:
    def test_legacy_layout(self):
        """未配置 tls_config 时, 目录 / 文件名 / Secret 名 / 环境变量名都沿用历史规则"""
        tls_config = TLSConfig.build({"provider_name": "pool"}, "redis", provider_name="pool")

        assert tls_config.mount_dir == "/opt/blueking/bkapp-addons-certs/pool"
        assert tls_config.secret_name == "bkapp-addons-certs-pool"
        assert tls_config.file_names == {"ca": "ca.crt", "cert": "tls.crt", "key": "tls.key"}
        assert tls_config.build_env_vars({"ca": "ca", "cert": "cert", "key": "key"}) == {
            "REDIS_CA": "/opt/blueking/bkapp-addons-certs/pool/ca.crt",
            "REDIS_CERT": "/opt/blueking/bkapp-addons-certs/pool/tls.crt",
            "REDIS_CERT_KEY": "/opt/blueking/bkapp-addons-certs/pool/tls.key",
        }
        # 没有布局快照的存量实例回退到同一套历史规则
        assert TLSConfig.resolve({}, "redis", "pool") == tls_config

    def test_custom_layout(self):
        """完全自定义时, 目录 / 文件名 / Secret 名 / 环境变量名都按配置生效"""
        tls_config = TLSConfig.build({"tls_config": DM_TLS_CONFIG}, "dm", provider_name="pool")

        assert tls_config.mount_dir == "/opt/dm-ssl"
        assert tls_config.file_names == DM_TLS_CONFIG["file_names"]
        assert tls_config.secret_name == "bkapp-addons-certs-dm"
        assert tls_config.build_env_vars({"ca": "ca", "cert": "cert", "key": "key"}) == {
            "DM_CA_CERT": "/opt/dm-ssl/ca-cert.pem",
            "DM_CLIENT_CERT": "/opt/dm-ssl/client-cert.pem",
            "DM_CLIENT_KEY": "/opt/dm-ssl/client-key.pem",
        }
        assert tls_config.build_secret_data({"ca": "ca"}) == {"ca-cert.pem": "ca"}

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
            pytest.param("dmdb", "bkapp-addons-certs-dmdb", id="already_valid"),
        ],
    )
    def test_secret_name_normalized_for_k8s(self, service_name, expected):
        """服务名允许大写与下划线, 但 Secret 名同时作为挂载卷名, 需要规范化"""
        tls_config = TLSConfig.build({"tls_config": DM_TLS_CONFIG}, service_name)

        assert tls_config.secret_name == expected

    def test_mount_dir_env_var_injected_only_with_certs(self):
        """配置了挂载目录的环境变量名时, 只有确实下发了证书才注入目录"""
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
        assert tls_config.build_env_vars({}) == {}
