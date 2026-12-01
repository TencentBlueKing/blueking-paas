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

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers

# 挂载目录必须是绝对路径, 且不以 / 结尾 (根目录单独给出提示)
MOUNT_DIR_REGEX = r"^/([^/\0]+(/)?)*$"
# 环境变量名规范
ENV_VAR_NAME_REGEX = r"^[A-Za-z_][A-Za-z0-9_]*$"
# 文件名不允许包含路径分隔符, 也就是不能跨目录
FILE_NAME_REGEX = r"^[^/\\\0]+$"


class TLSFileNamesSLZ(serializers.Serializer):
    """证书文件名配置, 缺省时使用 ca.crt / tls.crt / tls.key"""

    ca = serializers.RegexField(FILE_NAME_REGEX, required=False, allow_blank=True, max_length=253)
    cert = serializers.RegexField(FILE_NAME_REGEX, required=False, allow_blank=True, max_length=253)
    key = serializers.RegexField(FILE_NAME_REGEX, required=False, allow_blank=True, max_length=253)

    def validate(self, attrs: dict) -> dict:
        file_names = [v for v in attrs.values() if v]
        if len(file_names) != len(set(file_names)):
            raise serializers.ValidationError(_("ca、cert、key 的文件名不能重复"))
        return attrs


class TLSEnvVarNamesSLZ(serializers.Serializer):
    """证书路径注入的环境变量名, 缺省时不注入, 使用平台内置的凭证 key"""

    ca = serializers.RegexField(ENV_VAR_NAME_REGEX, required=False, allow_blank=True)
    cert = serializers.RegexField(ENV_VAR_NAME_REGEX, required=False, allow_blank=True)
    key = serializers.RegexField(ENV_VAR_NAME_REGEX, required=False, allow_blank=True)
    mount_dir = serializers.RegexField(ENV_VAR_NAME_REGEX, required=False, allow_blank=True)

    def validate(self, attrs: dict) -> dict:
        # 与证书内容一致: ca 可以单独配置 (单向认证), 客户端证书与私钥必须成对
        if bool(attrs.get("cert")) != bool(attrs.get("key")):
            raise serializers.ValidationError(_("客户端证书和私钥需要同时填写"))

        env_var_names = list(attrs.values())
        if len(env_var_names) != len(set(env_var_names)):
            raise serializers.ValidationError(_("环境变量名不能重复"))
        return attrs


class TLSConfigSLZ(serializers.Serializer):
    """增强服务的 TLS 证书挂载配置"""

    mount_dir = serializers.RegexField(MOUNT_DIR_REGEX, required=False, allow_blank=True)
    file_names = TLSFileNamesSLZ(required=False)
    env_var_names = TLSEnvVarNamesSLZ(required=False)

    def validate_mount_dir(self, value: str) -> str:
        if value == "/":
            raise serializers.ValidationError(_("挂载目录不能是根目录"))
        if value.endswith("/"):
            raise serializers.ValidationError(_("挂载目录不能以 / 结尾"))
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
