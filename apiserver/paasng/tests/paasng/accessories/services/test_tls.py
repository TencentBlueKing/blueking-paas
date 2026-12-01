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

import base64

from paasng.accessories.services.tls import (
    TLSConfig,
    decode_cert_contents,
    encode_cert_contents,
    has_cert_contents,
)

# 达梦驱动要求自定义目录与文件名, 并额外注入 ssl_path
DM_TLS_CONFIG = {
    "mount_dir": "/opt/dm-ssl",
    "file_names": {"ca": "ca-cert.pem", "cert": "client-cert.pem", "key": "client-key.pem"},
    "env_var_names": {
        "ca": "DM_CA_CERT",
        "cert": "DM_CLIENT_CERT",
        "key": "DM_CLIENT_KEY",
        "mount_dir": "DM_SSL_PATH",
    },
}


class TestTLSConfigBuild:
    def test_legacy_when_no_tls_config(self):
        """未配置 tls_config 的服务沿用 provider_name 生成的目录, 文件名与 Secret 名"""
        tls_config = TLSConfig.build({"provider_name": "pool"}, "redis", provider_name="pool")

        assert tls_config.mount_dir == "/opt/blueking/bkapp-addons-certs/pool"
        assert tls_config.secret_name == "bkapp-addons-certs-pool"
        assert tls_config.file_names == {"ca": "ca.crt", "cert": "tls.crt", "key": "tls.key"}
        # 历史凭证 key 会被追加服务名前缀, 因此不做保护
        assert tls_config.protected_keys == frozenset()

    def test_custom_mount_dir_uses_service_name_as_default(self):
        """配置了 tls_config 但未填 mount_dir 时按服务名生成，避免本地增强服务互相覆盖"""
        tls_config = TLSConfig.build(
            {"tls_config": {"file_names": {"ca": "custom-ca.crt"}}}, "dm", provider_name="pool"
        )

        assert tls_config.mount_dir == "/opt/blueking/bkapp-addons-certs/dm"
        assert tls_config.secret_name == "bkapp-addons-certs-dm"
        # 未配置的项继续使用默认值
        assert tls_config.file_names == {"ca": "custom-ca.crt", "cert": "tls.crt", "key": "tls.key"}

    def test_full_custom(self):
        tls_config = TLSConfig.build({"tls_config": DM_TLS_CONFIG}, "dm", provider_name="pool")

        assert tls_config.mount_dir == "/opt/dm-ssl"
        assert tls_config.file_names == DM_TLS_CONFIG["file_names"]
        assert tls_config.env_var_names == DM_TLS_CONFIG["env_var_names"]
        # 显式配置的环境变量名不做服务名前缀改写
        assert tls_config.protected_keys == frozenset(DM_TLS_CONFIG["env_var_names"].values())


class TestTLSConfigMaterials:
    def test_build_env_vars(self):
        """三项证书齐全时, 注入三个路径变量与挂载目录变量"""
        tls_config = TLSConfig.build({"tls_config": DM_TLS_CONFIG}, "dm")

        assert tls_config.build_env_vars({"ca": "ca", "cert": "cert", "key": "key"}) == {
            "DM_CA_CERT": "/opt/dm-ssl/ca-cert.pem",
            "DM_CLIENT_CERT": "/opt/dm-ssl/client-cert.pem",
            "DM_CLIENT_KEY": "/opt/dm-ssl/client-key.pem",
            "DM_SSL_PATH": "/opt/dm-ssl",
        }

    def test_build_env_vars_ca_only(self):
        """单向认证只提供 ca 时不下发客户端证书与私钥, 但仍注入挂载目录"""
        tls_config = TLSConfig.build({"tls_config": DM_TLS_CONFIG}, "dm")

        assert tls_config.build_env_vars({"ca": "ca"}) == {
            "DM_CA_CERT": "/opt/dm-ssl/ca-cert.pem",
            "DM_SSL_PATH": "/opt/dm-ssl",
        }

    def test_build_env_vars_without_certs(self):
        """未提供任何证书时不注入任何环境变量, 包括挂载目录"""
        tls_config = TLSConfig.build({"tls_config": DM_TLS_CONFIG}, "dm")

        assert tls_config.build_env_vars({}) == {}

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

    def test_as_dict(self):
        """输出包含已补齐默认值的配置与派生路径"""
        tls_config = TLSConfig.build({"tls_config": DM_TLS_CONFIG}, "dm")

        assert tls_config.as_dict() == {
            "mount_dir": "/opt/dm-ssl",
            "file_names": DM_TLS_CONFIG["file_names"],
            "env_var_names": DM_TLS_CONFIG["env_var_names"],
            "cert_paths": {
                "ca": "/opt/dm-ssl/ca-cert.pem",
                "cert": "/opt/dm-ssl/client-cert.pem",
                "key": "/opt/dm-ssl/client-key.pem",
            },
            "secret_name": "bkapp-addons-certs-dm",
        }


class TestCertContents:
    def test_has_cert_contents(self):
        assert has_cert_contents({"ca": "ca"})
        assert has_cert_contents({"cert": "cert", "key": "key"})
        assert not has_cert_contents({})
        assert not has_cert_contents({"insecure_skip_verify": True})

    def test_encode_drops_blank(self):
        """空值不落库, 避免与 "未填写" 产生歧义"""
        assert encode_cert_contents({"ca": "ca", "cert": "", "key": None}) == {"ca": base64.b64encode(b"ca").decode()}

    def test_encode_keeps_other_fields(self):
        assert encode_cert_contents({"ca": "ca", "insecure_skip_verify": True})["insecure_skip_verify"] is True

    def test_decode_roundtrip(self):
        encoded = encode_cert_contents({"ca": "ca", "cert": "cert", "key": "key"})

        assert decode_cert_contents(encoded) == {"ca": "ca", "cert": "cert", "key": "key"}

    def test_decode_tolerates_plaintext(self):
        """兼容历史上未编码的数据"""
        assert decode_cert_contents({"ca": "-----BEGIN CERTIFICATE-----"}) == {"ca": "-----BEGIN CERTIFICATE-----"}
