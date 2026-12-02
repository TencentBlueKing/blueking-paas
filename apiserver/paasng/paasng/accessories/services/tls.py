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

import re
from dataclasses import dataclass
from typing import Any, Mapping

from paasng.accessories.services.utils import gen_addons_cert_mount_dir, gen_addons_cert_secret_name

# 证书种类, 与实例 config.tls 中的内容字段一一对应
CERT_KINDS = ("ca", "cert", "key")
# 除证书外, 还可以注入一个指向挂载目录的环境变量 (如达梦的 ssl_path)
MOUNT_DIR_ENV_KEY = "mount_dir"

# 历史默认的证书文件名, 即 k8s Secret 的 data key
DEFAULT_FILE_NAMES: dict[str, str] = {"ca": "ca.crt", "cert": "tls.crt", "key": "tls.key"}
# 历史凭证 key, 未自定义时会被追加 `{SERVICE_NAME}_` 前缀并转大写
LEGACY_CREDENTIAL_KEYS: dict[str, str] = {"ca": "ca", "cert": "cert", "key": "cert_key"}


def has_cert_contents(tls: Mapping[str, Any]) -> bool:
    """实例是否配置了任何证书内容"""
    return any(tls.get(kind) for kind in CERT_KINDS)


@dataclass(frozen=True)
class TLSConfig:
    """增强服务 TLS 证书的挂载配置"""

    mount_dir: str
    file_names: Mapping[str, str]
    env_var_names: Mapping[str, str]
    secret_name: str

    @classmethod
    def build(
        cls,
        service_config: Mapping[str, Any] | None,
        service_name: str,
        provider_name: str | None = None,
    ) -> "TLSConfig":
        """根据增强服务配置解析证书布局

        :param service_config: 增强服务 config, 可能包含 tls_config
        :param service_name: 增强服务名称, 用于生成默认目录、Secret 名与环境变量名前缀
        :param provider_name: provider 名称, 未配置 tls_config 时用于沿用历史目录与 Secret 名
        """
        raw = (service_config or {}).get("tls_config") or {}
        if not raw:
            # 未配置 tls_config 的服务沿用历史目录与 Secret 名
            scope = provider_name or service_name
            return cls(
                mount_dir=gen_addons_cert_mount_dir(scope),
                file_names=dict(DEFAULT_FILE_NAMES),
                env_var_names=cls.resolve_env_var_names(service_name, None),
                secret_name=gen_addons_cert_secret_name(scope),
            )

        configured_file_names = raw.get("file_names") or {}
        file_names = {kind: configured_file_names.get(kind) or DEFAULT_FILE_NAMES[kind] for kind in CERT_KINDS}

        # Secret 名同时作为挂载卷名, 只接受小写字母、数字与 '-'
        secret_name_part = re.sub(r"[^a-z0-9]+", "-", service_name.lower()).strip("-") or "addons"

        return cls(
            mount_dir=raw.get("mount_dir") or gen_addons_cert_mount_dir(service_name),
            file_names=file_names,
            env_var_names=cls.resolve_env_var_names(service_name, raw.get("env_var_names")),
            secret_name=gen_addons_cert_secret_name(secret_name_part),
        )

    @classmethod
    def resolve_env_var_names(cls, service_name: str, configured: Mapping[str, str] | None) -> dict[str, str]:
        """解析最终注入的环境变量名

        未自定义的名称按凭证 key 的历史规则追加 `{SERVICE_NAME}_` 前缀并转大写;
        挂载目录的环境变量名缺省时不注入, 因此只有自定义时才出现.
        校验方也复用这套规则, 保证判重与运行期注入的名称一致.
        """
        configured = {k: v for k, v in (configured or {}).items() if v}
        env_var_names = {
            kind: configured.get(kind) or f"{service_name}_{credential_key}".upper()
            for kind, credential_key in LEGACY_CREDENTIAL_KEYS.items()
        }
        if dir_var_name := configured.get(MOUNT_DIR_ENV_KEY):
            env_var_names[MOUNT_DIR_ENV_KEY] = dir_var_name
        return env_var_names

    def to_snapshot(self) -> dict[str, Any]:
        """固化到实例 config 的布局快照, 服务后续改配置不影响已开通实例"""
        return {
            "mount_dir": self.mount_dir,
            "file_names": dict(self.file_names),
            "env_var_names": dict(self.env_var_names),
            "secret_name": self.secret_name,
        }

    @classmethod
    def from_snapshot(cls, snapshot: Mapping[str, Any]) -> "TLSConfig":
        """从实例 config 的布局快照还原证书布局"""
        return cls(
            mount_dir=snapshot["mount_dir"],
            file_names=dict(snapshot["file_names"]),
            env_var_names=dict(snapshot["env_var_names"]),
            secret_name=snapshot["secret_name"],
        )

    @classmethod
    def resolve(
        cls,
        instance_config: Mapping[str, Any] | None,
        service_config: Mapping[str, Any] | None,
        service_name: str,
        provider_name: str | None = None,
    ) -> "TLSConfig":
        """解析实例实际生效的证书布局, 已开通实例优先使用开通时的快照"""
        if snapshot := (instance_config or {}).get("tls_layout"):
            return cls.from_snapshot(snapshot)
        return cls.build(service_config, service_name, provider_name)

    @property
    def env_var_keys(self) -> set[str]:
        """这些环境变量名已是最终形态, 不能再被 Service.format_credentials 加前缀"""
        return set(self.env_var_names.values())

    def cert_path(self, kind: str) -> str:
        """证书在应用容器内的绝对路径"""
        return f"{self.mount_dir}/{self.file_names[kind]}"

    def build_env_vars(self, tls: Mapping[str, Any]) -> dict[str, str]:
        """生成写入应用环境变量的证书路径"""
        env_vars: dict[str, str] = {}
        if tls.get("ca"):
            env_vars[self.env_var_names["ca"]] = self.cert_path("ca")
        if tls.get("cert") and tls.get("key"):
            env_vars[self.env_var_names["cert"]] = self.cert_path("cert")
            env_vars[self.env_var_names["key"]] = self.cert_path("key")

        # 只有确实下发了证书, 才注入挂载目录
        if env_vars and (mount_dir_key := self.env_var_names.get(MOUNT_DIR_ENV_KEY)):
            env_vars[mount_dir_key] = self.mount_dir
        return env_vars

    def build_secret_data(self, tls: Mapping[str, Any]) -> dict[str, str]:
        """生成 k8s Secret 的 data, key 为证书文件名"""
        data: dict[str, str] = {}
        if tls.get("ca"):
            data[self.file_names["ca"]] = tls["ca"]
        if tls.get("cert") and tls.get("key"):
            data[self.file_names["cert"]] = tls["cert"]
            data[self.file_names["key"]] = tls["key"]
        return data

    def as_dict(self) -> dict[str, Any]:
        return {
            "mount_dir": self.mount_dir,
            "file_names": dict(self.file_names),
            "env_var_names": dict(self.env_var_names),
            "cert_paths": {kind: self.cert_path(kind) for kind in CERT_KINDS},
            "secret_name": self.secret_name,
        }
