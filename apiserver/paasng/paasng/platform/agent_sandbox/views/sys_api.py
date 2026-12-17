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

接口按调用方分两个前缀注册, 鉴权均依赖 sysapi_client:

- `sys/api/`: 仅 AIDEV 等系统调用 (MANAGE_AI_AGENT_SANDBOX), 对应 `Sys*` 视图类.
- `app_scoped/api/`: 仅应用身份角色 (NON_SYSTEM_APP_SCOPED_MAINTAINER, MANAGE_OWN_APP_SANDBOX) 调用,
  只能操作自身应用, 对应 `AppScoped*` 视图类.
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
from paasng.platform.agent_sandbox.exceptions import SandboxError
from paasng.platform.agent_sandbox.mixins import record_sandbox_request
from paasng.platform.agent_sandbox.models import Sandbox, Volume
from paasng.platform.agent_sandbox.resident_daemon_client import get_resident_daemon_client
from paasng.platform.agent_sandbox.sandbox import delete_sandbox, get_sandbox_client, list_sandboxes
from paasng.platform.agent_sandbox.serializers import (
    GrantAgentSandboxPermissionSLZ,
    SandboxCreateInputSLZ,
    SandboxCreateOutputSLZ,
    SandboxDownloadFileInputSLZ,
    SandboxExecInputSLZ,
    SandboxListQuerySLZ,
    SandboxProcessOutputSLZ,
    SandboxUploadFileInputSLZ,
    VolumeCreateInputSLZ,
    VolumeFileDeleteInputSLZ,
    VolumeFileDownloadURLInputSLZ,
    VolumeFileDownloadURLOutputSLZ,
    VolumeFileListInputSLZ,
    VolumeFileListOutputSLZ,
    VolumeFilePreviewInputSLZ,
    VolumeFileStatInputSLZ,
    VolumeFileStatOutputSLZ,
    VolumeOutputSLZ,
)
from paasng.platform.agent_sandbox.views.creation import assemble_create_sandbox_params, create_sandbox_or_raise
from paasng.platform.agent_sandbox.views.operations import (
    build_download_file_response,
    build_volume_file_download_url_or_raise,
    build_volume_file_preview_response,
    create_volume_or_raise,
    delete_volume_file_or_raise,
    delete_volume_or_raise,
    download_file_from_sandbox_or_raise,
    exec_in_sandbox_or_raise,
    list_volume_files_or_raise,
    preview_volume_file_or_raise,
    stat_volume_file_or_raise,
    upload_file_to_sandbox_or_raise,
)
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
    """应用态 Agent Sandbox 核心接口.

    - list / retrieve / destroy: 仅 AIDEV 可调用 (MANAGE_AI_AGENT_SANDBOX)
    """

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

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        responses={status.HTTP_204_NO_CONTENT: ""},
    )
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


class AppScopedAgentSandboxViewSet(SysManagedAppInPathMixin, viewsets.ViewSet):
    """应用身份角色 Agent Sandbox 接口, 仅 NON_SYSTEM_APP_SCOPED_MAINTAINER 可调用 (MANAGE_OWN_APP_SANDBOX).

    只能操作路径 app_code 所标识的自身应用名下的沙箱.
    """

    permission_classes = [sysapi_client_perm_class(ClientAction.MANAGE_OWN_APP_SANDBOX)]

    def _get_sandbox(self, sandbox_id: str) -> Sandbox:
        """获取路径应用名下的未删除沙箱, 并将本次调用记为沙箱的一次活跃."""
        application = self.get_managed_application_via_path()
        sandbox = get_object_or_404(Sandbox, uuid=sandbox_id, application=application, deleted_at__isnull=True)
        try:
            sandbox.touch_active()
        except Exception:  # noqa: BLE001
            logger.warning("failed to touch sandbox %s last_active_at", sandbox.uuid, exc_info=True)
        return sandbox

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        operation_id="sys_app_scoped_create_agent_sandbox",
        request_body=SandboxCreateInputSLZ(),
        responses={status.HTTP_201_CREATED: SandboxCreateOutputSLZ()},
    )
    @record_sandbox_request(SandboxOperation.CREATE)
    def create(self, request, code):
        """应用身份角色 (NON_SYSTEM_APP_SCOPED_MAINTAINER) 创建一个 Agent Sandbox, 接口在沙箱就绪后才返回."""
        application = self.get_managed_application_via_path()
        slz = SandboxCreateInputSLZ(data=request.data)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        # 应用态没有用户身份, creator 留空.
        sandbox = create_sandbox_or_raise(
            request,
            application=application,
            **assemble_create_sandbox_params(data),
        )
        return Response(SandboxCreateOutputSLZ(sandbox).data, status=status.HTTP_201_CREATED)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        operation_id="sys_app_scoped_destroy_agent_sandbox",
        responses={status.HTTP_204_NO_CONTENT: ""},
    )
    @record_sandbox_request(SandboxOperation.DESTROY)
    def destroy(self, request, code, sandbox_id):
        """应用身份角色销毁本应用名下的一个 Agent Sandbox, 沙箱必须归属路径应用."""
        application = self.get_managed_application_via_path()
        sandbox = get_object_or_404(Sandbox, uuid=sandbox_id, application=application, deleted_at__isnull=True)

        try:
            delete_sandbox(sandbox, delete_source=SandboxDeleteSource.SYSTEM)
        except SandboxError:
            logger.exception("Failed to delete agent sandbox %s via app-scoped sys api", sandbox.uuid)
            raise error_codes.AGENT_SANDBOX_DELETE_FAILED
        logger.info(
            "Agent sandbox %s of app %s deleted via app-scoped sys api, caller: %s",
            sandbox.uuid,
            application.code,
            getattr(request, "sysapi_client", None) and request.sysapi_client.name,
        )
        return Response(status=status.HTTP_204_NO_CONTENT)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        operation_id="sys_app_scoped_exec_in_agent_sandbox",
        request_body=SandboxExecInputSLZ(),
        responses={status.HTTP_200_OK: SandboxProcessOutputSLZ()},
    )
    @record_sandbox_request(SandboxOperation.EXEC)
    def exec(self, request, code, sandbox_id):
        """应用身份角色在自身应用名下的 Agent Sandbox 内执行命令."""
        sandbox = self._get_sandbox(sandbox_id)
        slz = SandboxExecInputSLZ(data=request.data)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        result = exec_in_sandbox_or_raise(sandbox, get_sandbox_client(sandbox), data)
        return Response(SandboxProcessOutputSLZ(result).data)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        operation_id="sys_app_scoped_upload_to_agent_sandbox",
        request_body=SandboxUploadFileInputSLZ(),
        responses={status.HTTP_204_NO_CONTENT: ""},
    )
    @record_sandbox_request(SandboxOperation.UPLOAD_FILE)
    def upload_file(self, request, code, sandbox_id):
        """应用身份角色上传文件到自身应用名下的 Agent Sandbox."""
        sandbox = self._get_sandbox(sandbox_id)
        slz = SandboxUploadFileInputSLZ(data=request.data)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        upload_file_to_sandbox_or_raise(sandbox, get_sandbox_client(sandbox), data)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        operation_id="sys_app_scoped_download_from_agent_sandbox",
        query_serializer=SandboxDownloadFileInputSLZ(),
        responses={status.HTTP_200_OK: ""},
    )
    @record_sandbox_request(SandboxOperation.DOWNLOAD_FILE)
    def download_file(self, request, code, sandbox_id):
        """应用身份角色从自身应用名下的 Agent Sandbox 下载文件."""
        sandbox = self._get_sandbox(sandbox_id)
        slz = SandboxDownloadFileInputSLZ(data=request.query_params)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        content = download_file_from_sandbox_or_raise(sandbox, get_sandbox_client(sandbox), data)
        return build_download_file_response(content, data["path"])


class AppScopedVolumeViewSet(SysManagedAppInPathMixin, viewsets.ViewSet):
    """应用身份角色 Volume 接口, 仅 NON_SYSTEM_APP_SCOPED_MAINTAINER 可调用 (MANAGE_OWN_APP_SANDBOX).

    只能查询/创建/删除路径 app_code 所标识的自身应用名下的 Volume.
    """

    permission_classes = [sysapi_client_perm_class(ClientAction.MANAGE_OWN_APP_SANDBOX)]

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        operation_id="sys_app_scoped_list_agent_sandbox_volumes",
        responses={status.HTTP_200_OK: VolumeOutputSLZ(many=True)},
    )
    def list(self, request, code):
        """应用身份角色查询自身应用下的 Agent Sandbox Volume 列表."""
        application = self.get_managed_application_via_path()
        volumes = Volume.objects.filter(application=application, deleted_at__isnull=True).order_by("-created")
        return Response(VolumeOutputSLZ(volumes, many=True).data)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        operation_id="sys_app_scoped_create_agent_sandbox_volume",
        request_body=VolumeCreateInputSLZ(),
        responses={status.HTTP_201_CREATED: VolumeOutputSLZ()},
    )
    def create(self, request, code):
        """应用身份角色为自身应用创建 Agent Sandbox Volume."""
        application = self.get_managed_application_via_path()
        slz = VolumeCreateInputSLZ(data=request.data)
        slz.is_valid(raise_exception=True)

        volume = create_volume_or_raise(application, slz.validated_data)
        return Response(VolumeOutputSLZ(volume).data, status=status.HTTP_201_CREATED)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        operation_id="sys_app_scoped_delete_agent_sandbox_volume",
        responses={status.HTTP_204_NO_CONTENT: ""},
    )
    def destroy(self, request, code, volume_id):
        """应用身份角色删除自身应用下的 Agent Sandbox Volume."""
        application = self.get_managed_application_via_path()
        volume = get_object_or_404(Volume, uuid=volume_id, application=application, deleted_at__isnull=True)

        delete_volume_or_raise(volume)
        return Response(status=status.HTTP_204_NO_CONTENT)


class SysAppScopedVolumeFileViewSet(SysManagedAppInPathMixin, viewsets.ViewSet):
    """应用身份角色 Volume 文件持久化接口, 仅 NON_SYSTEM_APP_SCOPED_MAINTAINER 可调用 (MANAGE_OWN_APP_SANDBOX)."""

    permission_classes = [sysapi_client_perm_class(ClientAction.MANAGE_OWN_APP_SANDBOX)]

    def _get_volume(self, volume_id: str) -> Volume:
        """校验路径应用归属并返回未删除的 Volume."""
        application = self.get_managed_application_via_path()
        return get_object_or_404(Volume, uuid=volume_id, application=application, deleted_at__isnull=True)

    def _validate(self, slz_cls, data) -> dict:
        """实例化序列化器并校验, 返回 validated_data."""
        slz = slz_cls(data=data)
        slz.is_valid(raise_exception=True)
        return slz.validated_data

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        operation_id="sys_app_scoped_list_agent_sandbox_volume_files",
        query_serializer=VolumeFileListInputSLZ(),
        responses={status.HTTP_200_OK: VolumeFileListOutputSLZ()},
    )
    def list(self, request, code, volume_id):
        """应用身份角色列出自身应用 Volume 内文件(分页)."""
        volume = self._get_volume(volume_id)
        data = self._validate(VolumeFileListInputSLZ, request.query_params)

        result = list_volume_files_or_raise(volume, get_resident_daemon_client(), data)
        return Response(VolumeFileListOutputSLZ(result).data)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        operation_id="sys_app_scoped_stat_agent_sandbox_volume_file",
        query_serializer=VolumeFileStatInputSLZ(),
        responses={status.HTTP_200_OK: VolumeFileStatOutputSLZ()},
    )
    def stat(self, request, code, volume_id):
        """应用身份角色查询自身应用 Volume 内文件元数据(不存在时返回 200 + exists=false)."""
        volume = self._get_volume(volume_id)
        data = self._validate(VolumeFileStatInputSLZ, request.query_params)

        result = stat_volume_file_or_raise(volume, get_resident_daemon_client(), data)
        return Response(VolumeFileStatOutputSLZ(result).data)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        operation_id="sys_app_scoped_preview_agent_sandbox_volume_file",
        query_serializer=VolumeFilePreviewInputSLZ(),
        responses={status.HTTP_200_OK: ""},
    )
    def preview(self, request, code, volume_id):
        """应用身份角色文本小段预览自身应用 Volume 内文件."""
        volume = self._get_volume(volume_id)
        data = self._validate(VolumeFilePreviewInputSLZ, request.query_params)

        content, truncated = preview_volume_file_or_raise(volume, get_resident_daemon_client(), data)
        return build_volume_file_preview_response(content, truncated)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        operation_id="sys_app_scoped_get_agent_sandbox_volume_file_download_url",
        query_serializer=VolumeFileDownloadURLInputSLZ(),
        responses={status.HTTP_200_OK: VolumeFileDownloadURLOutputSLZ()},
    )
    def download_url(self, request, code, volume_id):
        """应用身份角色归档并签发自身应用 Volume 内文件的下载/预览 URL."""
        volume = self._get_volume(volume_id)
        data = self._validate(VolumeFileDownloadURLInputSLZ, request.query_params)

        result = build_volume_file_download_url_or_raise(volume, get_resident_daemon_client(), data)
        return Response(VolumeFileDownloadURLOutputSLZ(result).data)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        operation_id="sys_app_scoped_delete_agent_sandbox_volume_file",
        query_serializer=VolumeFileDeleteInputSLZ(),
        responses={status.HTTP_204_NO_CONTENT: ""},
    )
    def destroy(self, request, code, volume_id):
        """应用身份角色删除自身应用 Volume 内单个文件(幂等)."""
        volume = self._get_volume(volume_id)
        data = self._validate(VolumeFileDeleteInputSLZ, request.query_params)

        delete_volume_file_or_raise(volume, get_resident_daemon_client(), data)
        return Response(status=status.HTTP_204_NO_CONTENT)
