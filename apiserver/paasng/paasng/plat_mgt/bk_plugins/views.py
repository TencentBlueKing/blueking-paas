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

from django.conf import settings
from django.shortcuts import get_object_or_404
from drf_yasg.utils import swagger_auto_schema
from rest_framework import status, viewsets
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import ViewSet

from paasng.bk_plugins.bk_plugins.models import BkPluginDistributor, BkPluginTag
from paasng.bk_plugins.pluginscenter import constants as plugin_constants
from paasng.bk_plugins.pluginscenter.iam_adaptor.management import shim as members_api
from paasng.bk_plugins.pluginscenter.models import PluginInstance
from paasng.infras.accounts.permissions.constants import PlatMgtAction
from paasng.infras.accounts.permissions.plat_mgt import plat_mgt_perm_class
from paasng.misc.audit.constants import OperationEnum, OperationTarget
from paasng.misc.audit.service import DataDetail, add_plat_mgt_audit_record
from paasng.utils.error_codes import error_codes

from .serializers import (
    BkPluginDistributorInputSLZ,
    BkPluginDistributorOutputSLZ,
    BkPluginTagInputSLZ,
    BkPluginTagOutputSLZ,
)


class BkPluginTagViewSet(viewsets.GenericViewSet):
    """平台管理-插件分类配置"""

    queryset = BkPluginTag.objects.all()
    permission_classes = [IsAuthenticated, plat_mgt_perm_class(PlatMgtAction.ALL)]

    @swagger_auto_schema(
        tags=["plat_mgt.bk_plugins"],
        operation_description="获取插件分类列表",
        responses={status.HTTP_200_OK: BkPluginTagOutputSLZ(many=True)},
    )
    def list(self, request):
        tags = self.get_queryset()
        return Response(BkPluginTagOutputSLZ(tags, many=True).data)

    @swagger_auto_schema(
        tags=["plat_mgt.bk_plugins"],
        operation_description="获取插件分类详情",
        responses={status.HTTP_200_OK: BkPluginTagOutputSLZ()},
    )
    def retrieve(self, request, pk):
        tag = get_object_or_404(BkPluginTag, pk=pk)
        return Response(BkPluginTagOutputSLZ(tag).data)

    @swagger_auto_schema(
        tags=["plat_mgt.bk_plugins"],
        operation_description="创建插件分类",
        request_body=BkPluginTagInputSLZ,
        responses={status.HTTP_201_CREATED: ""},
    )
    def create(self, request):
        slz = BkPluginTagInputSLZ(data=request.data)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        tag = BkPluginTag.objects.create(
            name=data["name"],
            code_name=data["code_name"],
            priority=data.get("priority", 0),
        )

        add_plat_mgt_audit_record(
            user=request.user.pk,
            operation=OperationEnum.CREATE,
            target=OperationTarget.BKPLUGIN_TAG,
            attribute=tag.name,
            data_after=DataDetail(data=BkPluginTagOutputSLZ(tag).data),
        )
        return Response(status=status.HTTP_201_CREATED)

    @swagger_auto_schema(
        tags=["plat_mgt.bk_plugins"],
        operation_description="更新插件分类",
        request_body=BkPluginTagInputSLZ,
        responses={status.HTTP_204_NO_CONTENT: ""},
    )
    def update(self, request, pk):
        tag = get_object_or_404(BkPluginTag, pk=pk)
        data_before = DataDetail(data=BkPluginTagOutputSLZ(tag).data)

        slz = BkPluginTagInputSLZ(data=request.data, instance=tag)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        tag.name = data["name"]
        tag.code_name = data["code_name"]
        # 未传优先级时保持原值
        if "priority" in data:
            tag.priority = data["priority"]
        tag.save()

        add_plat_mgt_audit_record(
            user=request.user.pk,
            operation=OperationEnum.MODIFY,
            target=OperationTarget.BKPLUGIN_TAG,
            attribute=tag.name,
            data_before=data_before,
            data_after=DataDetail(data=BkPluginTagOutputSLZ(tag).data),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @swagger_auto_schema(
        tags=["plat_mgt.bk_plugins"],
        operation_description="删除插件分类",
        responses={status.HTTP_204_NO_CONTENT: ""},
    )
    def destroy(self, request, pk):
        tag = get_object_or_404(BkPluginTag, pk=pk)
        data_before = DataDetail(data=BkPluginTagOutputSLZ(tag).data)
        tag.delete()

        add_plat_mgt_audit_record(
            user=request.user.pk,
            operation=OperationEnum.DELETE,
            target=OperationTarget.BKPLUGIN_TAG,
            attribute=tag.name,
            data_before=data_before,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class BkPluginDistributorViewSet(viewsets.GenericViewSet):
    """平台管理-插件使用方配置"""

    queryset = BkPluginDistributor.objects.all().order_by("created", "id")
    permission_classes = [IsAuthenticated, plat_mgt_perm_class(PlatMgtAction.ALL)]

    @swagger_auto_schema(
        tags=["plat_mgt.bk_plugins"],
        operation_description="获取插件使用方列表",
        responses={status.HTTP_200_OK: BkPluginDistributorOutputSLZ(many=True)},
    )
    def list(self, request):
        distributors = self.get_queryset()
        return Response(BkPluginDistributorOutputSLZ(distributors, many=True).data)

    @swagger_auto_schema(
        tags=["plat_mgt.bk_plugins"],
        operation_description="获取插件使用方详情",
        responses={status.HTTP_200_OK: BkPluginDistributorOutputSLZ()},
    )
    def retrieve(self, request, pk):
        distributor = get_object_or_404(BkPluginDistributor, pk=pk)
        return Response(BkPluginDistributorOutputSLZ(distributor).data)

    @swagger_auto_schema(
        tags=["plat_mgt.bk_plugins"],
        operation_description="创建插件使用方",
        request_body=BkPluginDistributorInputSLZ,
        responses={status.HTTP_201_CREATED: ""},
    )
    def create(self, request):
        slz = BkPluginDistributorInputSLZ(data=request.data)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        distributor = BkPluginDistributor.objects.create(
            name=data["name"],
            code_name=data["code_name"],
            bk_app_code=data["bk_app_code"],
            introduction=data.get("introduction"),
        )

        add_plat_mgt_audit_record(
            user=request.user.pk,
            operation=OperationEnum.CREATE,
            target=OperationTarget.BKPLUGIN_DISTRIBUTOR,
            attribute=distributor.name,
            data_after=DataDetail(data=BkPluginDistributorOutputSLZ(distributor).data),
        )
        return Response(status=status.HTTP_201_CREATED)

    @swagger_auto_schema(
        tags=["plat_mgt.bk_plugins"],
        operation_description="更新插件使用方",
        request_body=BkPluginDistributorInputSLZ,
        responses={status.HTTP_204_NO_CONTENT: ""},
    )
    def update(self, request, pk):
        distributor = get_object_or_404(BkPluginDistributor, pk=pk)
        data_before = DataDetail(data=BkPluginDistributorOutputSLZ(distributor).data)

        slz = BkPluginDistributorInputSLZ(data=request.data, instance=distributor)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        distributor.name = data["name"]
        distributor.code_name = data["code_name"]
        distributor.bk_app_code = data["bk_app_code"]
        # 未传简介时保持原值
        if "introduction" in data:
            distributor.introduction = data["introduction"]
        distributor.save()

        add_plat_mgt_audit_record(
            user=request.user.pk,
            operation=OperationEnum.MODIFY,
            target=OperationTarget.BKPLUGIN_DISTRIBUTOR,
            attribute=distributor.name,
            data_before=data_before,
            data_after=DataDetail(data=BkPluginDistributorOutputSLZ(distributor).data),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @swagger_auto_schema(
        tags=["plat_mgt.bk_plugins"],
        operation_description="删除插件使用方",
        responses={status.HTTP_204_NO_CONTENT: ""},
    )
    def destroy(self, request, pk):
        distributor = get_object_or_404(BkPluginDistributor, pk=pk)
        data_before = DataDetail(data=BkPluginDistributorOutputSLZ(distributor).data)
        distributor.delete()

        add_plat_mgt_audit_record(
            user=request.user.pk,
            operation=OperationEnum.DELETE,
            target=OperationTarget.BKPLUGIN_DISTRIBUTOR,
            attribute=distributor.name,
            data_before=data_before,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class BKPluginMembersManageViewSet(ViewSet):
    """插件成员管理接口"""

    permission_classes = [IsAuthenticated, plat_mgt_perm_class(PlatMgtAction.ALL)]

    def become_admin(self, request, app_code):
        """成为插件管理员"""

        username = request.user.username
        plugin = get_object_or_404(PluginInstance, id=app_code)
        role = plugin_constants.PluginRole.ADMINISTRATOR.value

        data_before = self._gen_data_detail(plugin, username)

        # 多租户环境下不允许添加不同租户的成员成为管理员
        if settings.ENABLE_MULTI_TENANT_MODE and plugin.tenant_id != request.user.tenant_id:
            raise error_codes.MEMBERSHIP_CREATE_FAILED.f("不允许添加不同租户的成员")

        members_api.add_role_members(plugin, plugin_constants.PluginRole(role), [username])

        add_plat_mgt_audit_record(
            user=request.user.pk,
            operation=OperationEnum.MODIFY,
            target=OperationTarget.BKPLUGIN_MEMBER,
            app_code=app_code,
            data_before=data_before,
            data_after=self._gen_data_detail(plugin, username),
        )

        return Response(status=status.HTTP_200_OK)

    def remove_admin(self, request, app_code):
        """退出插件管理员身份"""

        username = request.user.username
        plugin = get_object_or_404(PluginInstance, id=app_code)
        role = plugin_constants.PluginRole.ADMINISTRATOR.value

        data_before = self._gen_data_detail(plugin, username)

        members_api.delete_role_members(plugin, plugin_constants.PluginRole(role), [username])

        add_plat_mgt_audit_record(
            user=request.user.pk,
            operation=OperationEnum.MODIFY,
            target=OperationTarget.BKPLUGIN_MEMBER,
            app_code=app_code,
            data_before=data_before,
            data_after=self._gen_data_detail(plugin, username),
        )

        return Response(status=status.HTTP_204_NO_CONTENT)

    @staticmethod
    def _gen_data_detail(plugin: PluginInstance, username: str) -> DataDetail:
        return DataDetail(
            data={
                "username": username,
                "roles": [
                    plugin_constants.PluginRole(role).name.lower()
                    for role in members_api.fetch_user_roles(plugin, username)
                ],
            },
        )


def is_plugin_instance_exist(code: str) -> bool:
    return PluginInstance.objects.filter(id=code).exists()


def is_user_plugin_admin(code: str, username: str) -> bool:
    """判断用户是否是插件管理员"""
    plugin = PluginInstance.objects.filter(id=code).first()
    if not plugin:
        return False
    roles = members_api.fetch_user_roles(plugin, username)
    return plugin_constants.PluginRole.ADMINISTRATOR in roles
