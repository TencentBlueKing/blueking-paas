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

from paasng.accessories.services.tls import TLSConfig, resolve_tls_config

# 达梦驱动要求自定义目录与文件名
DM_TLS_CONFIG = {
    "mount_dir": "/opt/dm-ssl",
    "file_names": {"ca": "ca-cert.pem", "cert": "client-cert.pem", "key": "client-key.pem"},
}


class TestTLSConfigBuild:
    def test_legacy_when_no_tls_config(self):
        """未配置 tls_config 的服务沿用 provider_name 生成的目录、文件名与 Secret 名"""
        tls_config = TLSConfig.build({"provider_name": "pool"}, "redis", provider_name="pool")

        assert tls_config.mount_dir == "/opt/blueking/bkapp-addons-certs/pool"
        assert tls_config.secret_name == "bkapp-addons-certs-pool"
        assert tls_config.file_names == {"ca": "ca.crt", "cert": "tls.crt", "key": "tls.key"}

    def test_full_custom(self):
        tls_config = TLSConfig.build({"tls_config": DM_TLS_CONFIG}, "dm", provider_name="pool")

        assert tls_config.mount_dir == "/opt/dm-ssl"
        assert tls_config.file_names == DM_TLS_CONFIG["file_names"]
        assert tls_config.secret_name == "bkapp-addons-certs-dm"

    def test_partial_file_names(self):
        """只配置部分文件名时, 其余项继续使用默认值"""
        tls_config = TLSConfig.build({"tls_config": {"file_names": {"ca": "custom-ca.crt"}}}, "dm")

        assert tls_config.file_names == {"ca": "custom-ca.crt", "cert": "tls.crt", "key": "tls.key"}

    def test_custom_mount_dir_default(self):
        """配置了 tls_config 但未填 mount_dir 时按服务名生成, 避免本地增强服务互相覆盖"""
        tls_config = TLSConfig.build(
            {"tls_config": {"file_names": {"ca": "custom-ca.crt"}}}, "dm", provider_name="pool"
        )

        assert tls_config.mount_dir == "/opt/blueking/bkapp-addons-certs/dm"
        assert tls_config.secret_name == "bkapp-addons-certs-dm"


class TestTLSConfigMaterials:
    def test_build_env_vars(self):
        """三项证书齐全时, 注入三个路径变量"""
        tls_config = TLSConfig.build({"tls_config": DM_TLS_CONFIG}, "dm")

        assert tls_config.build_env_vars({"ca": "ca", "cert": "cert", "key": "key"}) == {
            "ca": "/opt/dm-ssl/ca-cert.pem",
            "cert": "/opt/dm-ssl/client-cert.pem",
            "cert_key": "/opt/dm-ssl/client-key.pem",
        }

    def test_build_env_vars_ca_only(self):
        """单向认证只提供 ca 时, 只注入 ca 路径"""
        tls_config = TLSConfig.build({"tls_config": DM_TLS_CONFIG}, "dm")

        assert tls_config.build_env_vars({"ca": "ca"}) == {"ca": "/opt/dm-ssl/ca-cert.pem"}

    def test_build_secret_data_uses_file_names(self):
        """Secret 的 data key 即证书文件名"""
        tls_config = TLSConfig.build({"tls_config": DM_TLS_CONFIG}, "dm")

        assert tls_config.build_secret_data({"ca": "ca", "cert": "cert", "key": "key"}) == {
            "ca-cert.pem": "ca",
            "client-cert.pem": "cert",
            "client-key.pem": "key",
        }

    def test_build_secret_data_requires_cert_and_key(self):
        """只有客户端证书或只有私钥时, 两者都不下发"""
        tls_config = TLSConfig.build({"tls_config": DM_TLS_CONFIG}, "dm")

        assert tls_config.build_secret_data({"cert": "cert"}) == {}

    def test_legacy_materials(self):
        """历史配置下凭证 key 与证书路径保持不变"""
        tls_config = TLSConfig.build({"provider_name": "pool"}, "redis", provider_name="pool")

        assert tls_config.build_env_vars({"ca": "ca", "cert": "cert", "key": "key"}) == {
            "ca": "/opt/blueking/bkapp-addons-certs/pool/ca.crt",
            "cert": "/opt/blueking/bkapp-addons-certs/pool/tls.crt",
            "cert_key": "/opt/blueking/bkapp-addons-certs/pool/tls.key",
        }
        assert tls_config.build_secret_data({"ca": "ca"}) == {"ca.crt": "ca"}


class TestResolveTLSConfig:
    """实例开通后服务修改 tls_config, 部署侧需要读到开通时的布局"""

    def test_prefers_instance_snapshot(self):
        """已固化布局的实例忽略服务当前配置, 避免与已持久化的凭证路径不一致"""
        tls_config = TLSConfig.build({"provider_name": "pool"}, "redis", provider_name="pool")
        instance_config = {"tls_layout": tls_config.to_snapshot()}

        # 服务随后补配了完全不同的挂载目录
        changed_service_config = {"tls_config": {"mount_dir": "/opt/dm-ssl", "file_names": {"ca": "ca-cert.pem"}}}
        resolved = resolve_tls_config(instance_config, changed_service_config, "redis", "pool")

        # 仍使用开通时的布局, 与凭证中的路径一致
        assert resolved.mount_dir == "/opt/blueking/bkapp-addons-certs/pool"
        assert resolved.cert_path("ca") == "/opt/blueking/bkapp-addons-certs/pool/ca.crt"
        assert resolved.secret_name == "bkapp-addons-certs-pool"
