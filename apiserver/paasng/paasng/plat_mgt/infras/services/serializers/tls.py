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

"""增强服务 TLS 证书相关配置的校验"""

from django.conf import settings
from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

from paasng.accessories.services.tls import DEFAULT_FILE_NAMES, TLSConfig
from paasng.utils.serializers import ConfigVarReservedKeyValidator

# 证书文件名会原样作为 k8s Secret 的 data key 下发
FILE_NAME_REGEX = r"^[-._a-zA-Z0-9]{1,253}$"
# 挂载目录必须是绝对路径
MOUNT_DIR_REGEX = r"^(/[^/\0]+)+$"
# 环境变量名规范
ENV_VAR_NAME_REGEX = r"^[A-Za-z_][A-Za-z0-9_]*$"

# 环境变量名最终会注入应用容器, 与用户自配环境变量使用同一套保留名/保留前缀校验
RESERVED_ENV_VAR_VALIDATOR = ConfigVarReservedKeyValidator(
    protected_key_list=settings.CONFIGVAR_PROTECTED_NAMES,
    protected_prefix_list=settings.CONFIGVAR_PROTECTED_PREFIXES,
)


class TLSFileNamesSLZ(serializers.Serializer):
    """证书文件名配置, 缺省时使用 ca.crt / tls.crt / tls.key"""

    ca = serializers.RegexField(FILE_NAME_REGEX, required=False, allow_blank=True)
    cert = serializers.RegexField(FILE_NAME_REGEX, required=False, allow_blank=True)
    key = serializers.RegexField(FILE_NAME_REGEX, required=False, allow_blank=True)

    def validate(self, attrs: dict) -> dict:
        for value in filter(None, attrs.values()):
            if value in {".", ".."} or value.startswith(".."):
                raise serializers.ValidationError(_("文件名不能是 . 或 .., 且不能以 .. 开头"))

        # 唯一性要按补齐默认值后的完整映射判断
        file_names = {kind: attrs.get(kind) or default for kind, default in DEFAULT_FILE_NAMES.items()}
        if len(set(file_names.values())) != len(file_names):
            raise serializers.ValidationError(_("ca、cert、key 的文件名不能重复"))
        return attrs


class TLSEnvVarNamesSLZ(serializers.Serializer):
    """证书路径注入的环境变量名, 缺省时使用平台内置的凭证 key"""

    ca = serializers.RegexField(
        ENV_VAR_NAME_REGEX, required=False, allow_blank=True, validators=[RESERVED_ENV_VAR_VALIDATOR]
    )
    cert = serializers.RegexField(
        ENV_VAR_NAME_REGEX, required=False, allow_blank=True, validators=[RESERVED_ENV_VAR_VALIDATOR]
    )
    key = serializers.RegexField(
        ENV_VAR_NAME_REGEX, required=False, allow_blank=True, validators=[RESERVED_ENV_VAR_VALIDATOR]
    )
    mount_dir = serializers.RegexField(
        ENV_VAR_NAME_REGEX, required=False, allow_blank=True, validators=[RESERVED_ENV_VAR_VALIDATOR]
    )

    def validate(self, attrs: dict) -> dict:
        # 客户端证书与私钥必须成对配置, 单向认证可以只配置 ca
        if bool(attrs.get("cert")) != bool(attrs.get("key")):
            raise serializers.ValidationError(_("客户端证书和私钥需要同时填写"))

        service_name = self.context.get("service_name") or ""
        env_var_names = TLSConfig.resolve_env_var_names(service_name, {k: v for k, v in attrs.items() if v})
        if len(set(env_var_names.values())) != len(env_var_names):
            raise serializers.ValidationError(_("环境变量名不能重复"))
        return attrs


class TLSConfigSLZ(serializers.Serializer):
    """增强服务的 TLS 证书挂载配置"""

    mount_dir = serializers.RegexField(MOUNT_DIR_REGEX, required=False, allow_blank=True, max_length=200)
    file_names = TLSFileNamesSLZ(required=False)
    env_var_names = TLSEnvVarNamesSLZ(required=False)

    def validate_mount_dir(self, value: str) -> str:
        if ".." in value.split("/"):
            raise serializers.ValidationError(_("挂载目录不能包含 .."))
        return value


class TLSLayoutOutputSLZ(serializers.Serializer):
    """TLS 挂载配置的输出, 已补齐默认值"""

    mount_dir = serializers.CharField(help_text="证书挂载目录")
    file_names = serializers.DictField(child=serializers.CharField(), help_text="证书挂载的文件名")
    env_var_names = serializers.DictField(child=serializers.CharField(), help_text="证书路径注入的环境变量名")
    cert_paths = serializers.DictField(child=serializers.CharField(), help_text="证书在容器内的绝对路径")
    secret_name = serializers.CharField(help_text="证书 Secret 名称")
