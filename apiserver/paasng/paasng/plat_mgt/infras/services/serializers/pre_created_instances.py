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
from typing import Dict

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from paasng.accessories.services.constants import PreCreatedInstanceAllocationType
from paasng.accessories.services.tls import decode_cert_contents, encode_cert_contents


class TLSCertContentsSLZ(serializers.Serializer):
    """预创建实例的证书配置

    ca / cert / key 三项均为选填, 之外还可关闭服务端证书校验.
    """

    ca = serializers.CharField(required=False, allow_blank=True, help_text="CA 证书内容")
    cert = serializers.CharField(required=False, allow_blank=True, help_text="客户端证书内容")
    key = serializers.CharField(required=False, allow_blank=True, help_text="客户端私钥内容")
    # 不设默认值: 未传时不落库
    insecure_skip_verify = serializers.BooleanField(required=False, help_text="是否跳过服务端证书校验")

    def validate(self, attrs: dict) -> dict:
        # 客户端证书与私钥必须成对出现, 单向认证可以只提供 ca
        if bool(attrs.get("cert")) != bool(attrs.get("key")):
            raise serializers.ValidationError(_("客户端证书和私钥需要同时填写"))
        return attrs


class PreCreatedInstanceUpsertSLZ(serializers.Serializer):
    config = serializers.JSONField(help_text="预创建实例的配置")
    credentials = serializers.JSONField(help_text="预创建实例的凭据")
    binding_policy = serializers.JSONField(help_text="实例绑定策略", required=False, default=dict)
    allocation_type = serializers.ChoiceField(
        default=PreCreatedInstanceAllocationType.FIFO.value,
        choices=PreCreatedInstanceAllocationType.get_django_choices(),
        help_text="预创建实例的分配类型",
    )

    def validate_config(self, config: dict) -> dict:
        if not isinstance(tls := config.get("tls"), dict):
            return config

        slz = TLSCertContentsSLZ(data=tls)
        slz.is_valid(raise_exception=True)
        # 证书内容以 base64 入库, 空值直接丢弃
        return {**config, "tls": encode_cert_contents(slz.validated_data)}

    def validate(self, attrs):
        allocation_type = attrs["allocation_type"]
        policy = attrs.get("binding_policy", {})
        is_policy_valid = not all(policy.get(k, "") == "" for k in ("app_code", "module_name", "env_name"))

        if allocation_type == PreCreatedInstanceAllocationType.POLICY and not is_policy_valid:
            raise ValidationError(_("至少需要指定一个匹配规则, 且匹配规则不能为空字符串"))
        if allocation_type == PreCreatedInstanceAllocationType.FIFO and policy:
            raise ValidationError(_("FIFO 类型的预创建实例不允许指定 binding_policy"))
        return attrs


class PreCreatedInstanceOutputSLZ(serializers.Serializer):
    plan_id = serializers.CharField(help_text="方案 ID", source="plan.uuid")
    uuid = serializers.CharField(help_text="实例 ID")
    config = serializers.JSONField(help_text="预创建实例的配置")
    credentials = serializers.JSONField(help_text="预创建实例的凭据")
    is_allocated = serializers.BooleanField(help_text="实例是否已被分配")
    tenant_id = serializers.CharField(help_text="租户 id")
    binding_policy = serializers.JSONField(help_text="实例绑定策略")
    allocation_type = serializers.CharField(help_text="预创建实例的分配类型")

    def to_representation(self, instance) -> Dict:
        result = super().to_representation(instance)
        # config 以 dict 形式返回
        if isinstance(result["config"], str):
            result["config"] = json.loads(result["config"])

        # 证书内容以明文返回, 前端编辑器直接展示
        if isinstance(tls := result["config"].get("tls"), dict):
            result["config"]["tls"] = decode_cert_contents(tls)
        return result
