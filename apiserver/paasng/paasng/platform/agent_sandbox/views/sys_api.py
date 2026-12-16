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

"""应用态 (系统 API) Agent Sandbox 视图

这些接口注册在 `sys/api/` 路径下, 仅供 AIDEV 等固定的系统调用, 鉴权依赖 sysapi_client.
"""

import logging

from django.conf import settings
from drf_yasg.utils import swagger_auto_schema
from rest_framework import status, viewsets
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response

from paasng.accessories.cloudapi_v2.apigateway.clients import ApiGatewayClient
from paasng.accessories.cloudapi_v2.apigateway.exceptions import ApiGatewayServiceError
from paasng.infras.accounts.utils import ForceAllowAuthedApp
from paasng.infras.sysapi_client.constants import ClientAction
from paasng.infras.sysapi_client.roles import sysapi_client_perm_class
from paasng.platform.agent_sandbox.constants import SandboxDeleteSource, SandboxOperation
from paasng.platform.agent_sandbox.exceptions import (
    SandboxActiveCountLimitExceeded,
    SandboxAlreadyExists,
    SandboxCreateError,
    SandboxError,
    SandboxImageValidateError,
    SandboxResourceLimitExceeded,
    VolumeNotFound,
    VolumeNotMountable,
)
from paasng.platform.agent_sandbox.mixins import record_sandbox_request
from paasng.platform.agent_sandbox.models import Sandbox
from paasng.platform.agent_sandbox.sandbox import create_sandbox, delete_sandbox, list_sandboxes
from paasng.platform.agent_sandbox.serializers import (
    GrantAgentSandboxPermissionSLZ,
    SandboxCreateInputSLZ,
    SandboxCreateOutputSLZ,
    SandboxListQuerySLZ,
)
from paasng.platform.agent_sandbox.utils import public_detail
from paasng.platform.applications.mixins import SysManagedAppInPathMixin, ensure_app_managed_by_client
from paasng.platform.applications.tenant import get_tenant_id_for_app
from paasng.utils.error_codes import error_codes

logger = logging.getLogger(__name__)


@ForceAllowAuthedApp.mark_view_set
class SysAgentSandboxAPIPermissionViewSet(viewsets.ViewSet):
    """Agent Sandbox API 权限管理相关接口。

    AIDev 平台通过该接口为指定的 AI Agent 应用授予 Agent Sandbox 相关 API 的调用权限。
    授权完成后，该应用即可通过开发者中心提供的网关接口，访问沙箱的创建、删除、文件操作、进程管理及日志查看等接口。
    """

    permission_classes = [sysapi_client_perm_class(ClientAction.GRANT_APIGW_PERMISSIONS)]

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        request_body=GrantAgentSandboxPermissionSLZ(),
        responses={status.HTTP_201_CREATED: ""},
    )
    def grant_permissions(self, request):
        """为指定的 AI Agent 应用授予 Agent Sandbox 相关 API 的调用权限。"""
        slz = GrantAgentSandboxPermissionSLZ(data=request.data)
        slz.is_valid(raise_exception=True)
        validated_data = slz.validated_data

        target_app_code = validated_data["target_app_code"]
        expire_days = validated_data["expire_days"]

        tenant_id = get_tenant_id_for_app(target_app_code)
        try:
            client = ApiGatewayClient(tenant_id=tenant_id)
            client.grant_apigw_permissions(
                gateway_name=settings.APIGW_GRANT_GATEWAY_NAME,
                target_app_code=target_app_code,
                resource_names=settings.APIGW_GRANT_AGENT_SANDBOX_APIS,
                expire_days=expire_days,
            )
        except ApiGatewayServiceError as e:
            raise error_codes.REMOTE_REQUEST_ERROR.f(str(e))

        return Response(status=status.HTTP_201_CREATED)


class SysAgentSandboxViewSet(viewsets.ViewSet, SysManagedAppInPathMixin):
    """应用态 Agent Sandbox 接口, 仅 AIDEV 可调用"""

    permission_classes = [sysapi_client_perm_class(ClientAction.MANAGE_AI_AGENT_SANDBOX)]

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        operation_id="sys_list_agent_sandboxes",
        query_serializer=SandboxListQuerySLZ(),
        responses={status.HTTP_200_OK: SandboxCreateOutputSLZ(many=True)},
    )
    def list(self, request, code):
        """应用态查询应用下的 Agent Sandbox 列表及状态, 仅 AIDEV 可调用, 仅允许查询 AI Agent 应用.

        筛选条件与用户态列表接口一致, 未指定 `status` 时默认排除已软删除的沙箱.
        """
        application = self.get_managed_application_via_path()
        slz = SandboxListQuerySLZ(data=request.query_params)
        slz.is_valid(raise_exception=True)

        sandboxes = list_sandboxes(application, **slz.validated_data)
        return Response(SandboxCreateOutputSLZ(sandboxes, many=True).data)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        operation_id="sys_get_agent_sandbox",
        responses={status.HTTP_200_OK: SandboxCreateOutputSLZ()},
    )
    def retrieve(self, request, sandbox_id):
        """应用态按 UUID 查询单个 Agent Sandbox 的状态, 仅 AIDEV 可调用"""
        sandbox = get_object_or_404(Sandbox, uuid=sandbox_id)
        ensure_app_managed_by_client(sandbox.application, self._get_client_role())
        return Response(SandboxCreateOutputSLZ(sandbox).data)

    @record_sandbox_request(SandboxOperation.DESTROY)
    def destroy(self, request, sandbox_id):
        """应用态停止并销毁一个 Agent Sandbox, 仅 AIDEV 可调用"""
        sandbox = get_object_or_404(Sandbox, uuid=sandbox_id, deleted_at__isnull=True)

        try:
            delete_sandbox(sandbox, delete_source=SandboxDeleteSource.SYSTEM)
        except SandboxError:
            logger.exception("Failed to delete agent sandbox %s via sys api", sandbox.uuid)
            raise error_codes.AGENT_SANDBOX_DELETE_FAILED
        # 本接口可删除任意应用的沙箱, 成功时记录删除对象与调用方
        logger.info(
            "Agent sandbox %s of app %s deleted via sys api, caller: %s",
            sandbox.uuid,
            sandbox.application.code,
            getattr(request, "sysapi_client", None) and request.sysapi_client.name,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


@ForceAllowAuthedApp.mark_view_set
class SysPlatformAgentSandboxViewSet(viewsets.ViewSet, SysManagedAppInPathMixin):
    """平台级应用态 Agent Sandbox 接口, 供平台系统以网关应用凭证调用.

    调用方必须是网关认证的 verified 应用, 且 bk_app_code 与路径应用一致, 只能操作自己名下的应用.
    """

    permission_classes = [sysapi_client_perm_class(ClientAction.MANAGE_SANDBOX)]

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        operation_id="sys_platform_create_agent_sandbox",
        request_body=SandboxCreateInputSLZ(),
        responses={status.HTTP_201_CREATED: SandboxCreateOutputSLZ()},
    )
    @record_sandbox_request(SandboxOperation.CREATE)
    def create(self, request, code):
        """平台级应用态创建一个 Agent Sandbox, 接口在沙箱就绪后才返回."""
        application = self.get_managed_application_via_path()
        slz = SandboxCreateInputSLZ(data=request.data)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        # 应用态调用没有用户身份, creator 记为调用方 sysapi client 名 (含来源应用 code)
        creator = (getattr(request, "sysapi_client", None) and request.sysapi_client.name) or ""

        try:
            sandbox = create_sandbox(
                application=application,
                creator=creator,
                name=data.get("name"),
                env_vars=data.get("env_vars"),
                snapshot=data.get("snapshot"),
                snapshot_entrypoint=data.get("snapshot_entrypoint"),
                workspace=data.get("workspace"),
                ttl_seconds=data.get("ttl_seconds"),
                idle_timeout_seconds=data.get("idle_timeout_seconds"),
                volume_mounts=data.get("volume_mounts"),
                workload_type=data.get("workload_type"),
                cpu=data["cpu"],
                memory=data["memory"],
            )
        except SandboxAlreadyExists:
            raise error_codes.AGENT_SANDBOX_ALREADY_EXISTS
        except SandboxActiveCountLimitExceeded as e:
            raise error_codes.AGENT_SANDBOX_ACTIVE_COUNT_LIMIT_EXCEEDED.f(limit=e.limit)
        except SandboxResourceLimitExceeded as e:
            raise error_codes.AGENT_SANDBOX_RESOURCE_LIMIT_EXCEEDED.f(cpu=e.max_cpu, memory=e.max_memory)
        except SandboxImageValidateError as e:
            logger.exception("Failed to validate snapshot image")
            # 与用户态接口一致, 仅透出安全的 detail (str(e) 会带出仓库地址等内部信息)
            raise error_codes.AGENT_SANDBOX_IMAGE_VALIDATE_FAILED.f(public_detail(e))
        except (VolumeNotFound, VolumeNotMountable):
            raise error_codes.AGENT_SANDBOX_VOLUME_NOT_FOUND
        except SandboxCreateError as e:
            raise error_codes.AGENT_SANDBOX_CREATE_FAILED.set_data({"logs": e.logs})
        except SandboxError:
            logger.exception("Failed to create agent sandbox via platform sys api")
            raise error_codes.AGENT_SANDBOX_CREATE_FAILED
        return Response(SandboxCreateOutputSLZ(sandbox).data, status=status.HTTP_201_CREATED)
