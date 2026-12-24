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

"""应用态 (系统 API) 增强服务视图

这些接口注册在 `sys/api/` 路径下, 仅供 AIDEV / 运维等固定的系统调用, 鉴权依赖 sysapi_client.
"""

from django.http import Http404
from django.utils.translation import gettext as _
from drf_yasg.utils import swagger_auto_schema
from rest_framework import status, viewsets
from rest_framework.response import Response

from paasng.accessories.servicehub import serializers as slzs
from paasng.accessories.servicehub.db_service import ensure_service_bound_by_name
from paasng.accessories.servicehub.exceptions import (
    BaseServicesException,
    BindServicePlanError,
    ProvisionInstanceError,
    ServiceDisallowedError,
    ServiceObjNotFound,
    StandaloneServiceKeyConflict,
    StandaloneServicePlanNotConfigured,
    SvcInstanceDeleteError,
    SvcInstanceNotAvailableError,
)
from paasng.accessories.servicehub.manager import mixed_service_mgr
from paasng.accessories.servicehub.remote.manager import (
    RemoteServiceInstanceMgr,
    RemoteServiceMgr,
    get_app_by_instance_name,
)
from paasng.accessories.servicehub.remote.store import get_remote_store
from paasng.accessories.servicehub.standalone_services import (
    StandaloneServiceInstanceManager,
    get_owner_by_client_role,
)
from paasng.infras.sysapi_client.constants import ClientAction, ClientRole
from paasng.infras.sysapi_client.roles import sysapi_client_perm_class
from paasng.platform.applications.mixins import SysManagedAppInPathMixin
from paasng.platform.applications.serializers import ApplicationMembersInfoSLZ
from paasng.utils.error_codes import error_codes

from .api import get_module_service_instances


class SysModuleServicesViewSet(viewsets.ViewSet, SysManagedAppInPathMixin):
    """应用态增强服务接口"""

    permission_classes = [sysapi_client_perm_class(ClientAction.READ_AI_AGENT_APP)]

    @swagger_auto_schema(tags=["增强服务"], operation_id="sys_get_service_instance_by_module")
    def retrieve(self, request, code, module_name, service_id):
        """应用态查看应用模块与增强服务的绑定关系详情, 仅 AIDEV 可调用, 仅允许操作 AI Agent 应用"""
        module = self.get_managed_module_via_path()
        service = mixed_service_mgr.get_or_404(service_id)

        # 如果模块与增强服务之间没有绑定关系，直接返回 404 状态码
        if not mixed_service_mgr.module_is_bound_with(service, module):
            raise Http404

        # 应用态仅返回实例 config 等必要信息
        return Response(get_module_service_instances(module, service, slzs.SysServiceInstanceInfoSLZ))


class SysManagedModuleServiceViewSet(viewsets.ViewSet, SysManagedAppInPathMixin):
    """为调用方管理的应用模块绑定增强服务，目前只有 AppSpark 可调用，只能操作其应用的默认模块"""

    permission_classes = [sysapi_client_perm_class(ClientAction.BIND_MANAGED_APP_SERVICE)]

    @swagger_auto_schema(
        tags=["增强服务"], operation_id="sys_bind_managed_module_service", responses={200: "没有返回数据"}
    )
    def bind(self, request, code, module_name, service_name):
        """为模块绑定指定增强服务，已绑定时直接返回成功。只建立绑定关系，实例在下次部署时分配。

        service_name 为增强服务在当前部署中的注册名，不同部署可能不一致（如 MySQL 可能是 mysql 或 gcs_mysql）。
        """
        module = self.get_managed_module_via_path()
        try:
            ensure_service_bound_by_name(module, service_name)
        except ServiceObjNotFound:
            raise error_codes.CANNOT_BIND_SERVICE.f(_("未注册增强服务 {name}").format(name=service_name))
        except ServiceDisallowedError:
            raise error_codes.CANNOT_BIND_SERVICE.f(_("当前模块不支持使用该增强服务"))
        except BindServicePlanError as e:
            raise error_codes.CANNOT_BIND_SERVICE.f(str(e))
        return Response()

    @swagger_auto_schema(
        tags=["增强服务"],
        operation_id="sys_get_managed_module_service_credentials",
        responses={200: slzs.ManagedModuleServiceCredentialsOutputSLZ},
    )
    def retrieve_credentials(self, request, code, module_name, environment, service_name):
        """查询所管理应用某环境某增强服务的连接凭据与实例配置。"""
        env = self.get_managed_env_via_path()
        try:
            service = mixed_service_mgr.find_by_name(name=service_name)
        except ServiceObjNotFound:
            raise Http404

        if not mixed_service_mgr.module_is_bound_with(service, env.module):
            raise Http404

        rel = next(iter(mixed_service_mgr.list_provisioned_rels(env.engine_app, service=service)), None)
        instance = rel.get_instance() if rel else None
        if not instance or not instance.credentials:
            raise error_codes.CANNOT_READ_INSTANCE_INFO.f(_("无法获取到有效的配置信息."))

        return Response(
            slzs.ManagedModuleServiceCredentialsOutputSLZ(
                {
                    "credentials": {key: str(value) for key, value in instance.credentials.items()},
                    "config": instance.config if isinstance(instance.config, dict) else {},
                }
            ).data
        )


class SysRelatedApplicationsInfoViewSet(viewsets.ViewSet):
    permission_classes = [sysapi_client_perm_class(ClientAction.READ_APPLICATIONS)]

    def retrieve_related_applications_info(self, request, db_name):
        """查看 mysql 增强服务的数据库关联的应用信息

        APIGW 调用此接口,根据给定的 mysql 增强服务数据库名称(db_name)检索相关的应用信息。
        """
        store = get_remote_store()
        service_mgr = RemoteServiceMgr(store)
        services = service_mgr.get_mysql_services()
        for service in services:
            service_instance_mgr = RemoteServiceInstanceMgr(store, service)
            app = get_app_by_instance_name(service_instance_mgr, db_name)
            if app is None:
                continue
            return Response(ApplicationMembersInfoSLZ(app).data)
        return Response(status=status.HTTP_200_OK)


class SysStandaloneServiceInstanceViewSet(viewsets.ViewSet):
    """独立增强服务实例接口，供第三方系统在没有开发者中心应用时直接使用增强服务。

    实例不创建应用，也不产生应用的增强服务绑定关系，实例在归属方内部分配给谁由归属方自己记录。
    归属方由调用方的系统角色决定，调用方只能操作自己的实例。
    """

    permission_classes = [sysapi_client_perm_class(ClientAction.MANAGE_STANDALONE_SERVICES)]

    @swagger_auto_schema(
        tags=["增强服务"],
        operation_id="sys_ensure_standalone_service_instance",
        request_body=slzs.StandaloneServiceInstanceEnsureInputSLZ,
        responses={200: slzs.StandaloneServiceInstanceOutputSLZ},
    )
    def ensure(self, request, service_name):
        """申请增强服务实例，相同幂等键已用同一方案申请过时直接返回该实例

        注意：service_name 为增强服务在当前部署中的注册名，不同部署可能不一致（如 MySQL 可能注册为 mysql
        或 gcs_mysql），目前也没有按服务类型查询的接口，调用方需按部署环境传入对应的服务名。
        """
        slz = slzs.StandaloneServiceInstanceEnsureInputSLZ(data=request.data)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        try:
            info = self._get_manager().ensure(
                service_name, data["plan"], data["key"], data["tenant_id"], data["operator"]
            )
        except _STANDALONE_SERVICE_ERRORS as e:
            raise _to_api_error(e)
        return Response(slzs.StandaloneServiceInstanceOutputSLZ(info).data)

    @swagger_auto_schema(
        tags=["增强服务"],
        operation_id="sys_get_standalone_service_instance",
        responses={200: slzs.StandaloneServiceInstanceOutputSLZ},
    )
    def retrieve(self, request, instance_id):
        """查询增强服务实例的连接信息，实例不属于当前调用方时返回 404"""
        try:
            info = self._get_manager().get(instance_id)
        except _STANDALONE_SERVICE_ERRORS as e:
            raise _to_api_error(e)
        if info is None:
            raise error_codes.STANDALONE_SERVICE_INSTANCE_NOT_FOUND
        return Response(slzs.StandaloneServiceInstanceOutputSLZ(info).data)

    @swagger_auto_schema(
        tags=["增强服务"],
        operation_id="sys_release_standalone_service_instance",
        responses={204: "没有返回数据"},
    )
    def release(self, request, instance_id):
        """释放增强服务实例（回收资源并删除登记），实例不属于当前调用方或已释放时同样返回成功"""
        try:
            self._get_manager().release(instance_id)
        except _STANDALONE_SERVICE_ERRORS as e:
            raise _to_api_error(e)
        return Response(status=status.HTTP_204_NO_CONTENT)

    def _get_manager(self) -> StandaloneServiceInstanceManager:
        owner = get_owner_by_client_role(ClientRole(self.request.sysapi_client.role))
        if not owner:
            raise error_codes.SYSAPI_CLIENT_PERM_DENIED
        return StandaloneServiceInstanceManager(owner)


_STANDALONE_SERVICE_ERROR_CODES = {
    StandaloneServicePlanNotConfigured: error_codes.STANDALONE_SERVICE_NOT_CONFIGURED,
    StandaloneServiceKeyConflict: error_codes.STANDALONE_SERVICE_KEY_CONFLICT,
    ProvisionInstanceError: error_codes.CANNOT_PROVISION_INSTANCE,
    SvcInstanceNotAvailableError: error_codes.CANNOT_READ_INSTANCE_INFO,
    SvcInstanceDeleteError: error_codes.CANNOT_DESTROY_SERVICE,
}
_STANDALONE_SERVICE_ERRORS = tuple(_STANDALONE_SERVICE_ERROR_CODES)


def _to_api_error(e: BaseServicesException):
    """Convert the standalone service error to the API error."""
    return _STANDALONE_SERVICE_ERROR_CODES[type(e)].f(str(e))
