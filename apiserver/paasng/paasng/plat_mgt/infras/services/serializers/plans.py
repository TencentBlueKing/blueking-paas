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

from rest_framework import serializers

from paasng.accessories.servicehub.services import PlanObj
from paasng.accessories.services.models import PreCreatedInstance
from paasng.accessories.services.tls import TLSConfig

from .pre_created_instances import PreCreatedInstanceOutputSLZ
from .tls import TLSLayoutOutputSLZ


class BasePlanObjSLZ(serializers.Serializer):
    uuid = serializers.CharField(required=False, allow_null=True, allow_blank=True)
    name = serializers.CharField()
    description = serializers.CharField()
    config = serializers.JSONField(required=False, default=dict)
    is_active = serializers.BooleanField()
    properties = serializers.JSONField(required=False, default=dict)


class PlanUpsertInputSLZ(BasePlanObjSLZ):
    # TODO: 这几个字段已弃用，paas_service 升级后，删除这几个字段
    specifications = serializers.JSONField(default=dict)
    region = serializers.CharField(required=False, default="default")
    properties = serializers.JSONField(required=False, default=dict)


def get_tls_layout(plan: PlanObj) -> dict:
    """方案对应的 TLS 挂载布局, 添加实例时据此展示证书路径与环境变量名"""
    if not (service := plan.service) or not service.config.get("tls"):
        return {}
    tls_config = TLSConfig.build(service.config, service.name, service.config.get("provider_name"))
    return TLSLayoutOutputSLZ(tls_config.as_dict()).data


class PlanWithSvcSLZ(BasePlanObjSLZ):
    tenant_id = serializers.CharField(help_text="所属租户")

    service_name = serializers.CharField(source="service.name", read_only=True)
    service_id = serializers.CharField(source="service.uuid", read_only=True)
    service_config = serializers.JSONField(source="service.config", default={}, read_only=True)

    pre_created_instances = serializers.SerializerMethodField()
    tls_config = serializers.SerializerMethodField(help_text="已补齐默认值的 TLS 挂载配置")

    def get_pre_created_instances(self, plan: PlanObj) -> list:
        # 若非资源池类型的服务, 不返回预创建实例
        if plan.service and plan.service.config.get("provider_name") == "pool":
            pre_created_instances = PreCreatedInstance.objects.filter(plan__uuid=plan.uuid)
            return PreCreatedInstanceOutputSLZ(pre_created_instances, many=True).data
        return []

    def get_tls_config(self, plan: PlanObj) -> dict:
        return get_tls_layout(plan)


class PlanWithPreCreatedInstanceSLZ(BasePlanObjSLZ):
    tenant_id = serializers.CharField(help_text="所属租户")

    pre_created_instances = serializers.SerializerMethodField()
    tls_config = serializers.SerializerMethodField(help_text="已补齐默认值的 TLS 挂载配置")

    def get_pre_created_instances(self, plan: PlanObj) -> list:
        # 若非资源池类型的服务, 不返回预创建实例
        if plan.service and plan.service.config.get("provider_name") == "pool":
            pre_created_instances = PreCreatedInstance.objects.filter(plan__uuid=plan.uuid)
            return PreCreatedInstanceOutputSLZ(pre_created_instances, many=True).data
        return []

    def get_tls_config(self, plan: PlanObj) -> dict:
        return get_tls_layout(plan)
