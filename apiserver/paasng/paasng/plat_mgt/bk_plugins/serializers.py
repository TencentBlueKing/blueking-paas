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

from django.utils.translation import gettext_lazy as _
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from paasng.bk_plugins.bk_plugins.models import BkPluginDistributor, BkPluginTag


class BkPluginTagOutputSLZ(serializers.ModelSerializer):
    """插件分类输出序列化器"""

    class Meta:
        model = BkPluginTag
        fields = ("id", "name", "code_name", "priority")


class BkPluginTagInputSLZ(serializers.Serializer):
    """插件分类创建/更新输入序列化器"""

    name = serializers.CharField(help_text="分类名称", max_length=32)
    code_name = serializers.CharField(help_text="分类英文名称", max_length=32)
    priority = serializers.IntegerField(help_text="优先级", required=False)

    def validate_name(self, name: str) -> str:
        queryset = BkPluginTag.objects.filter(name=name)
        instance = self.context.get("instance")
        if instance is not None:
            queryset = queryset.exclude(pk=instance.pk)
        if queryset.exists():
            raise ValidationError(_("分类名称已存在，请使用其他名称"))
        return name

    def validate_code_name(self, code_name: str) -> str:
        queryset = BkPluginTag.objects.filter(code_name=code_name)
        instance = self.context.get("instance")
        if instance is not None:
            queryset = queryset.exclude(pk=instance.pk)
        if queryset.exists():
            raise ValidationError(_("分类英文名称已存在，请使用其他名称"))
        return code_name


class BkPluginDistributorOutputSLZ(serializers.ModelSerializer):
    """插件使用方输出序列化器"""

    class Meta:
        model = BkPluginDistributor
        fields = ("id", "name", "code_name", "bk_app_code", "introduction")


class BkPluginDistributorInputSLZ(serializers.Serializer):
    """插件使用方创建/更新输入序列化器"""

    name = serializers.CharField(help_text="名称", max_length=32)
    code_name = serializers.CharField(help_text="英文标识", max_length=32)
    bk_app_code = serializers.CharField(help_text="蓝鲸应用 ID", max_length=20)
    introduction = serializers.CharField(
        help_text="简介", max_length=512, required=False, allow_blank=True, allow_null=True
    )

    def validate_name(self, name: str) -> str:
        queryset = BkPluginDistributor.objects.filter(name=name)
        instance = self.context.get("instance")
        if instance is not None:
            queryset = queryset.exclude(pk=instance.pk)
        if queryset.exists():
            raise ValidationError(_("名称已存在，请使用其他名称"))
        return name

    def validate_code_name(self, code_name: str) -> str:
        queryset = BkPluginDistributor.objects.filter(code_name=code_name)
        instance = self.context.get("instance")
        if instance is not None:
            queryset = queryset.exclude(pk=instance.pk)
        if queryset.exists():
            raise ValidationError(_("英文标识已存在，请使用其他标识"))
        return code_name

    def validate_bk_app_code(self, bk_app_code: str) -> str:
        queryset = BkPluginDistributor.objects.filter(bk_app_code=bk_app_code)
        instance = self.context.get("instance")
        if instance is not None:
            queryset = queryset.exclude(pk=instance.pk)
        if queryset.exists():
            raise ValidationError(_("蓝鲸应用 ID 已存在，请使用其他应用 ID"))
        return bk_app_code
