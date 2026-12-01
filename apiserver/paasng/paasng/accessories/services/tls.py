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

"""增强服务 TLS 证书的挂载配置"""

import base64
import binascii
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Mapping, Optional

from paasng.accessories.services.utils import gen_addons_cert_mount_dir, gen_addons_cert_secret_name

# 证书种类, 与实例 config.tls 中的内容字段一一对应
CERT_KINDS = ("ca", "cert", "key")
# 除证书外, 还可以注入一个指向挂载目录的环境变量 (如达梦的 ssl_path)
MOUNT_DIR_ENV_KEY = "mount_dir"

# 历史默认的证书文件名, 即 k8s Secret 的 data key
DEFAULT_FILE_NAMES: Dict[str, str] = {"ca": "ca.crt", "cert": "tls.crt", "key": "tls.key"}
# 历史凭证 key, 会被 Service.format_credentials 追加 `{SERVICE_NAME}_` 前缀
LEGACY_CREDENTIAL_KEYS: Dict[str, str] = {"ca": "ca", "cert": "cert", "key": "cert_key"}


def has_cert_contents(tls: Mapping[str, Any]) -> bool:
    """实例是否配置了任何证书内容"""
    return any(tls.get(kind) for kind in CERT_KINDS)


def encode_cert_contents(tls: Mapping[str, Any]) -> Dict[str, Any]:
    """把证书内容 base64 编码后入库, 空值直接丢弃"""
    result = dict(tls)
    for kind in CERT_KINDS:
        if value := result.pop(kind, None):
            result[kind] = base64.b64encode(value.encode()).decode()
    return result


def decode_cert_contents(tls: Mapping[str, Any]) -> Dict[str, Any]:
    """把入库的证书内容还原为明文, 兼容未编码的历史数据"""
    result = dict(tls)
    for kind in CERT_KINDS:
        if not (value := result.get(kind)):
            continue
        try:
            result[kind] = base64.b64decode(value.encode()).decode()
        except (binascii.Error, UnicodeDecodeError):
            result[kind] = value
    return result


@dataclass(frozen=True)
class TLSConfig:
    """增强服务 TLS 证书的挂载配置"""

    mount_dir: str
    file_names: Mapping[str, str]
    env_var_names: Mapping[str, str]
    secret_name: str
    # 不需要追加 `{SERVICE_NAME}_` 前缀的凭证 key
    protected_keys: FrozenSet[str]

    @classmethod
    def build(
        cls,
        service_config: Optional[Mapping[str, Any]],
        service_name: str,
        provider_name: Optional[str] = None,
    ) -> "TLSConfig":
        """解析增强服务的 TLS 挂载配置

        :param service_config: 增强服务 config, 可能包含 tls_config
        :param service_name: 增强服务名称, 配置了 tls_config 时用于生成默认目录与 Secret 名
        :param provider_name: provider 名称, 未配置 tls_config 时用于沿用历史目录与 Secret 名
        """
        raw = (service_config or {}).get("tls_config") or {}
        if not raw:
            # 未配置 tls_config 的服务沿用历史行为
            scope = provider_name or service_name
            return cls(
                mount_dir=gen_addons_cert_mount_dir(scope),
                file_names=dict(DEFAULT_FILE_NAMES),
                env_var_names=dict(LEGACY_CREDENTIAL_KEYS),
                secret_name=gen_addons_cert_secret_name(scope),
                protected_keys=frozenset(),
            )

        configured_file_names = raw.get("file_names") or {}
        file_names = {kind: configured_file_names.get(kind) or DEFAULT_FILE_NAMES[kind] for kind in CERT_KINDS}
        custom_env_var_names = {k: v for k, v in (raw.get("env_var_names") or {}).items() if v}

        return cls(
            mount_dir=raw.get("mount_dir") or f"/opt/blueking/bkapp-addons-certs/{service_name}",
            file_names=file_names,
            env_var_names={**LEGACY_CREDENTIAL_KEYS, **custom_env_var_names},
            secret_name=f"bkapp-addons-certs-{service_name}",
            # 只有显式配置的环境变量名才跳过 `{SERVICE_NAME}_` 前缀
            protected_keys=frozenset(custom_env_var_names.values()),
        )

    def cert_path(self, kind: str) -> str:
        """证书在应用容器内的绝对路径"""
        return f"{self.mount_dir}/{self.file_names[kind]}"

    def build_env_vars(self, tls: Mapping[str, Any]) -> Dict[str, str]:
        """生成写入应用环境变量的证书路径

        客户端证书与私钥必须同时提供才会注入, 单向认证可以只提供 ca。
        """
        env_vars: Dict[str, str] = {}
        if tls.get("ca"):
            env_vars[self.env_var_names["ca"]] = self.cert_path("ca")
        if tls.get("cert") and tls.get("key"):
            env_vars[self.env_var_names["cert"]] = self.cert_path("cert")
            env_vars[self.env_var_names["key"]] = self.cert_path("key")

        # 只有确实下发了证书, 才注入挂载目录
        if env_vars and (mount_dir_key := self.env_var_names.get(MOUNT_DIR_ENV_KEY)):
            env_vars[mount_dir_key] = self.mount_dir
        return env_vars

    def build_secret_data(self, tls: Mapping[str, Any]) -> Dict[str, str]:
        """生成 k8s Secret 的 data, key 为证书文件名"""
        data: Dict[str, str] = {}
        if tls.get("ca"):
            data[self.file_names["ca"]] = tls["ca"]
        if tls.get("cert") and tls.get("key"):
            data[self.file_names["cert"]] = tls["cert"]
            data[self.file_names["key"]] = tls["key"]
        return data

    def as_dict(self) -> Dict[str, Any]:
        """供 API 输出的只读描述, 前端据此展示环境变量名与证书路径"""
        return {
            "mount_dir": self.mount_dir,
            "file_names": dict(self.file_names),
            "env_var_names": dict(self.env_var_names),
            "cert_paths": {kind: self.cert_path(kind) for kind in CERT_KINDS},
            "secret_name": self.secret_name,
        }
