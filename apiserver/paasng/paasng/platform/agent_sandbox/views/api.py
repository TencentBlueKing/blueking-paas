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

import logging

from django.shortcuts import get_object_or_404
from drf_yasg.utils import swagger_auto_schema
from rest_framework import status, viewsets
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from paasng.infras.accounts.permissions.application import application_perm_class
from paasng.infras.iam.permissions.resources.application import AppAction
from paasng.platform.agent_sandbox.constants import SandboxDeleteSource, SandboxOperation
from paasng.platform.agent_sandbox.exceptions import (
    SandboxError,
    SandboxExecTimeout,
    SandboxNotRunning,
    SandboxServiceNotReady,
    VolumeGranteeNotFound,
    VolumeShareLimitExceeded,
)
from paasng.platform.agent_sandbox.mixins import SandboxViewMixin, record_sandbox_request
from paasng.platform.agent_sandbox.models import Sandbox, Volume
from paasng.platform.agent_sandbox.permissions import IsAPIGWVerifiedApp
from paasng.platform.agent_sandbox.resident_daemon_client import get_resident_daemon_client
from paasng.platform.agent_sandbox.sandbox import (
    delete_sandbox,
    get_sandbox_client,
    list_sandboxes,
    open_sandbox_webconsole,
)
from paasng.platform.agent_sandbox.serializers import (
    SandboxCodeRunInputSLZ,
    SandboxCreateFolderInputSLZ,
    SandboxCreateInputSLZ,
    SandboxCreateOutputSLZ,
    SandboxDeleteFileInputSLZ,
    SandboxDownloadFileInputSLZ,
    SandboxExecInputSLZ,
    SandboxGetLogsInputSLZ,
    SandboxGetLogsOutputSLZ,
    SandboxListQuerySLZ,
    SandboxProcessOutputSLZ,
    SandboxUploadFileInputSLZ,
    SandboxWebConsoleOutputSLZ,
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
    VolumeShareInputSLZ,
)
from paasng.platform.agent_sandbox.utils import public_detail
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
from paasng.platform.agent_sandbox.volume import share_volume, unshare_volume
from paasng.platform.applications.mixins import ApplicationCodeInPathMixin
from paasng.utils.error_codes import error_codes

logger = logging.getLogger(__name__)


class VolumeViewSet(viewsets.GenericViewSet, ApplicationCodeInPathMixin):
    """Volume 共享存储卷相关接口"""

    permission_classes = [IsAuthenticated, IsAPIGWVerifiedApp]

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        request_body=VolumeCreateInputSLZ(),
        responses={status.HTTP_201_CREATED: VolumeOutputSLZ()},
    )
    def create(self, request, code):
        """创建共享存储卷。"""
        application = self.get_application()
        slz = VolumeCreateInputSLZ(data=request.data)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        volume = create_volume_or_raise(application, data)
        return Response(VolumeOutputSLZ(volume).data, status=status.HTTP_201_CREATED)

    @swagger_auto_schema(tags=["agent_sandbox"], responses={status.HTTP_204_NO_CONTENT: ""})
    def destroy(self, request, code, volume_id):
        """删除共享存储卷: 加锁标记删除中 -> 物理清理共享存储目录 -> 落软删时间.

        目录清理失败时卷停留在 "删除中" (不可再挂载) 且不会软删, 重试同一接口即可.
        """
        application = self.get_application()
        volume = get_object_or_404(Volume, uuid=volume_id, application=application, deleted_at__isnull=True)
        delete_volume_or_raise(volume)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        responses={status.HTTP_200_OK: VolumeOutputSLZ(many=True)},
    )
    def list(self, request, code):
        """查询当前应用自己创建的共享存储卷。

        不包含他人授权给本应用的 Volume。授权关系写在 ``shared_app_codes`` JSON
        字段上，按「code 是否在列表中」查询无法走索引，租户 Volume 量大时会扫全表。
        跨应用挂载仍可通过已知 ``volume_id`` + 授权校验完成（创建沙箱时解析）。
        """
        application = self.get_application()
        volumes = Volume.objects.filter(application=application, deleted_at__isnull=True).order_by("-created")
        return Response(VolumeOutputSLZ(volumes, many=True).data)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        request_body=VolumeShareInputSLZ(),
        responses={status.HTTP_204_NO_CONTENT: ""},
    )
    def share(self, request, code, volume_id):
        """授权另一应用将该 Volume 挂到自己的沙箱。幂等。给自己授权视为 no-op。"""
        application = self.get_application()
        slz = VolumeShareInputSLZ(data=request.data)
        slz.is_valid(raise_exception=True)

        volume = get_object_or_404(Volume, uuid=volume_id, application=application, deleted_at__isnull=True)
        try:
            share_volume(volume, slz.validated_data["grantee_app_code"])
        except VolumeGranteeNotFound:
            raise error_codes.APP_NOT_FOUND
        except VolumeShareLimitExceeded:
            raise error_codes.AGENT_SANDBOX_VOLUME_SHARE_LIMIT_EXCEEDED
        return Response(status=status.HTTP_204_NO_CONTENT)

    @swagger_auto_schema(tags=["agent_sandbox"], responses={status.HTTP_204_NO_CONTENT: ""})
    def unshare(self, request, code, volume_id, grantee_app_code):
        """撤销对指定应用的挂载授权。幂等。"""
        application = self.get_application()
        volume = get_object_or_404(Volume, uuid=volume_id, application=application, deleted_at__isnull=True)
        unshare_volume(volume, grantee_app_code)
        return Response(status=status.HTTP_204_NO_CONTENT)


class VolumeFileViewSet(viewsets.GenericViewSet, ApplicationCodeInPathMixin):
    """Volume 文件持久化相关接口

    面向 AIDev 前端提供沙箱销毁后仍可访问的产物文件的 列表 / 元数据 / 文本预览 /
    下载(预览)URL / 删除。数据(下载)走 bkrepo 签名 URL直连, 归档由常驻 daemon
    直连 bkrepo 上传,apiserver 仅编排、签发临时 URL。

    paas-apiserver --> 常驻 daemon --> bkrepo --> 响应
                            |
                           CFS
    """

    permission_classes = [IsAuthenticated, IsAPIGWVerifiedApp]

    def _get_volume(self, volume_id: str) -> Volume:
        """校验 app 归属并返回未删除的 Volume。

        get_application() 触发 IsAPIGWVerifiedApp 的对象级校验(来源 app 必须与目标 app 一致),
        再按 application 过滤 volume, 保证 app 之间的隔离。
        """
        application = self.get_application()
        return get_object_or_404(Volume, uuid=volume_id, application=application, deleted_at__isnull=True)

    def _validate(self, slz_cls, data) -> dict:
        """实例化序列化器并校验,返回 validated_data。"""
        slz = slz_cls(data=data)
        slz.is_valid(raise_exception=True)
        return slz.validated_data

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        query_serializer=VolumeFileListInputSLZ(),
        responses={status.HTTP_200_OK: VolumeFileListOutputSLZ()},
    )
    def list(self, request, code, volume_id):
        """列出 volume 内文件(分页)。"""
        volume = self._get_volume(volume_id)
        data = self._validate(VolumeFileListInputSLZ, request.query_params)

        result = list_volume_files_or_raise(volume, get_resident_daemon_client(), data)
        # daemon 直接返回 {count, results}, 经序列化器校验后透传给前端
        return Response(VolumeFileListOutputSLZ(result).data)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        query_serializer=VolumeFileStatInputSLZ(),
        responses={status.HTTP_200_OK: VolumeFileStatOutputSLZ()},
    )
    def stat(self, request, code, volume_id):
        """查询 volume 内文件元数据(不存在时返回 200 + exists=false)。"""
        volume = self._get_volume(volume_id)
        data = self._validate(VolumeFileStatInputSLZ, request.query_params)

        result = stat_volume_file_or_raise(volume, get_resident_daemon_client(), data)
        return Response(VolumeFileStatOutputSLZ(result).data)

    @swagger_auto_schema(tags=["agent_sandbox"], query_serializer=VolumeFilePreviewInputSLZ(), responses={200: ""})
    def preview(self, request, code, volume_id):
        """文本小段预览。忠实透传 daemon 的 text/plain body 与 X-Truncated header。"""
        volume = self._get_volume(volume_id)
        data = self._validate(VolumeFilePreviewInputSLZ, request.query_params)

        content, truncated = preview_volume_file_or_raise(volume, get_resident_daemon_client(), data)
        return build_volume_file_preview_response(content, truncated)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        query_serializer=VolumeFileDownloadURLInputSLZ(),
        responses={status.HTTP_200_OK: VolumeFileDownloadURLOutputSLZ()},
    )
    def download_url(self, request, code, volume_id):
        """归档到 bkrepo(按需)并签发下载 URL 与预览页 URL。

        ``download_url`` 是直连对象存储的临时签名地址(带 ``download=true``, 浏览器另存为);
        ``preview_url`` 指向 bkrepo 前端预览页, 由 bkrepo 渲染图片/PDF 等富类型文件。
        """
        volume = self._get_volume(volume_id)
        data = self._validate(VolumeFileDownloadURLInputSLZ, request.query_params)

        result = build_volume_file_download_url_or_raise(volume, get_resident_daemon_client(), data)
        return Response(VolumeFileDownloadURLOutputSLZ(result).data)

    @swagger_auto_schema(
        tags=["agent_sandbox"], query_serializer=VolumeFileDeleteInputSLZ(), responses={status.HTTP_204_NO_CONTENT: ""}
    )
    def destroy(self, request, code, volume_id):
        """删除 volume 内单个文件(幂等)。"""
        volume = self._get_volume(volume_id)
        data = self._validate(VolumeFileDeleteInputSLZ, request.query_params)

        delete_volume_file_or_raise(volume, get_resident_daemon_client(), data)
        return Response(status=status.HTTP_204_NO_CONTENT)


class AgentSandboxViewSet(viewsets.GenericViewSet, ApplicationCodeInPathMixin, SandboxViewMixin):
    """Agent Sandbox 相关接口"""

    permission_classes = [IsAuthenticated, IsAPIGWVerifiedApp]

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        request_body=SandboxCreateInputSLZ(),
        responses={status.HTTP_201_CREATED: SandboxCreateOutputSLZ()},
    )
    @record_sandbox_request(SandboxOperation.CREATE)
    def create(self, request, code):
        """创建一个新的 Agent Sandbox。接口在沙箱就绪、可以接受请求后才返回。"""
        application = self.get_application()
        slz = SandboxCreateInputSLZ(data=request.data)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        sandbox = create_sandbox_or_raise(
            request,
            application=application,
            creator=request.user.pk,
            **assemble_create_sandbox_params(data),
        )
        return Response(SandboxCreateOutputSLZ(sandbox).data, status=status.HTTP_201_CREATED)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        query_serializer=SandboxListQuerySLZ(),
        responses={status.HTTP_200_OK: SandboxCreateOutputSLZ(many=True)},
    )
    @record_sandbox_request(SandboxOperation.LIST)
    def list(self, request, code):
        """查询应用下的 Agent Sandbox 列表。

        支持按 ``workload_type`` / ``status`` / ``name`` 筛选。
        未指定 ``status`` 时默认排除已软删除的沙箱；显式传入 ``status=deleted`` 时可查询已删除记录。
        """
        application = self.get_application()
        slz = SandboxListQuerySLZ(data=request.query_params)
        slz.is_valid(raise_exception=True)

        sandboxes = list_sandboxes(application, **slz.validated_data)
        return Response(SandboxCreateOutputSLZ(sandboxes, many=True).data)

    @swagger_auto_schema(tags=["agent_sandbox"], responses={status.HTTP_204_NO_CONTENT: ""})
    @record_sandbox_request(SandboxOperation.DESTROY)
    def destroy(self, request, sandbox_id):
        """停止并销毁一个 Agent Sandbox"""
        sandbox = self.get_sandbox_with_perm(request, sandbox_id)

        try:
            delete_sandbox(sandbox, delete_source=SandboxDeleteSource.USER)
        except SandboxError:
            logger.exception("Failed to delete agent sandbox")
            raise error_codes.AGENT_SANDBOX_DELETE_FAILED
        return Response(status=status.HTTP_204_NO_CONTENT)


class AgentSandboxConsoleViewSet(AgentSandboxViewSet):
    """开发者中心页面查看本应用的 Agent Sandbox，支持获取查看沙箱 webconsole 链接。"""

    permission_classes = [IsAuthenticated, application_perm_class(AppAction.BASIC_DEVELOP)]

    @swagger_auto_schema(tags=["agent_sandbox"], responses={status.HTTP_200_OK: SandboxWebConsoleOutputSLZ()})
    def webconsole(self, request, code, sandbox_id):
        """创建进入沙箱的 WebConsole 会话并返回链接，仅运行中的沙箱可用。"""
        application = self.get_application()
        sandbox = get_object_or_404(Sandbox, uuid=sandbox_id, application=application, deleted_at__isnull=True)
        try:
            session = open_sandbox_webconsole(sandbox, operator=request.user.username)
        except SandboxNotRunning:
            raise error_codes.AGENT_SANDBOX_NOT_RUNNING
        except SandboxError as e:
            logger.exception("Failed to create web console session for sandbox %s", sandbox.uuid)
            raise error_codes.AGENT_SANDBOX_WEB_CONSOLE_FAILED.f(public_detail(e))
        return Response(SandboxWebConsoleOutputSLZ(session).data)


class AgentSandboxFSViewSet(SandboxViewMixin, viewsets.GenericViewSet):
    """Agent Sandbox 文件系统相关接口。"""

    permission_classes = [IsAuthenticated, IsAPIGWVerifiedApp]

    @swagger_auto_schema(tags=["agent_sandbox"], request_body=SandboxCreateFolderInputSLZ(), responses={204: ""})
    @record_sandbox_request(SandboxOperation.CREATE_FOLDER)
    def create_folder(self, request, sandbox_id):
        """在 Agent Sandbox 中创建目录。"""
        sandbox = self.get_sandbox_with_perm(request, sandbox_id)
        slz = SandboxCreateFolderInputSLZ(data=request.data)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        try:
            get_sandbox_client(sandbox).create_folder(path=data["path"], mode=data["mode"])
        except SandboxServiceNotReady:
            raise error_codes.AGENT_SANDBOX_SERVICE_NOT_READY
        except SandboxError as exc:
            logger.exception("Failed to create folder in sandbox: %s", sandbox.uuid)
            raise error_codes.AGENT_SANDBOX_FILE_OPERATION_FAILED.f(public_detail(exc))
        return Response(status=status.HTTP_204_NO_CONTENT)

    @swagger_auto_schema(tags=["agent_sandbox"], request_body=SandboxUploadFileInputSLZ(), responses={204: ""})
    @record_sandbox_request(SandboxOperation.UPLOAD_FILE)
    def upload_file(self, request, sandbox_id):
        """上传文件到 Agent Sandbox。"""
        sandbox = self.get_sandbox_with_perm(request, sandbox_id)
        slz = SandboxUploadFileInputSLZ(data=request.data)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        upload_file_to_sandbox_or_raise(sandbox, get_sandbox_client(sandbox), data)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @swagger_auto_schema(tags=["agent_sandbox"], request_body=SandboxDeleteFileInputSLZ(), responses={204: ""})
    @record_sandbox_request(SandboxOperation.DELETE_FILE)
    def delete_file(self, request, sandbox_id):
        """删除 Agent Sandbox 中的文件或目录。"""
        sandbox = self.get_sandbox_with_perm(request, sandbox_id)
        slz = SandboxDeleteFileInputSLZ(data=request.data)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        try:
            get_sandbox_client(sandbox).delete_file(path=data["path"], recursive=data["recursive"])
        except SandboxServiceNotReady:
            raise error_codes.AGENT_SANDBOX_SERVICE_NOT_READY
        except SandboxError as exc:
            logger.exception("Failed to delete file in sandbox: %s", sandbox.uuid)
            raise error_codes.AGENT_SANDBOX_FILE_OPERATION_FAILED.f(public_detail(exc))
        return Response(status=status.HTTP_204_NO_CONTENT)

    @swagger_auto_schema(tags=["agent_sandbox"], query_serializer=SandboxDownloadFileInputSLZ(), responses={200: ""})
    @record_sandbox_request(SandboxOperation.DOWNLOAD_FILE)
    def download_file(self, request, sandbox_id):
        """下载 Agent Sandbox 中的文件。"""
        sandbox = self.get_sandbox_with_perm(request, sandbox_id)
        slz = SandboxDownloadFileInputSLZ(data=request.query_params)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        content = download_file_from_sandbox_or_raise(sandbox, get_sandbox_client(sandbox), data)
        return build_download_file_response(content, data["path"])


class AgentSandboxProcessViewSet(SandboxViewMixin, viewsets.GenericViewSet):
    """Agent Sandbox 进程相关接口。"""

    permission_classes = [IsAuthenticated, IsAPIGWVerifiedApp]

    @swagger_auto_schema(
        tags=["agent_sandbox"], request_body=SandboxExecInputSLZ(), responses={200: SandboxProcessOutputSLZ()}
    )
    @record_sandbox_request(SandboxOperation.EXEC)
    def exec(self, request, sandbox_id):
        """在 Agent Sandbox 内执行命令。"""
        sandbox = self.get_sandbox_with_perm(request, sandbox_id)
        slz = SandboxExecInputSLZ(data=request.data)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        result = exec_in_sandbox_or_raise(sandbox, get_sandbox_client(sandbox), data)
        return Response(SandboxProcessOutputSLZ(result).data)

    @swagger_auto_schema(
        tags=["agent_sandbox"],
        request_body=SandboxCodeRunInputSLZ(),
        responses={200: SandboxProcessOutputSLZ()},
    )
    @record_sandbox_request(SandboxOperation.CODE_RUN)
    def code_run(self, request, sandbox_id):
        """在 Agent Sandbox 内执行代码片段。"""
        sandbox = self.get_sandbox_with_perm(request, sandbox_id)
        slz = SandboxCodeRunInputSLZ(data=request.data)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        try:
            result = get_sandbox_client(sandbox).code_run(content=data["content"], language=data["language"])
        except SandboxExecTimeout:
            raise error_codes.AGENT_SANDBOX_PROCESS_EXEC_TIMEOUT
        except SandboxServiceNotReady:
            raise error_codes.AGENT_SANDBOX_SERVICE_NOT_READY
        except SandboxError as exc:
            logger.exception("Failed to run code in sandbox: %s", sandbox.uuid)
            raise error_codes.AGENT_SANDBOX_PROCESS_OPERATION_FAILED.f(public_detail(exc))
        return Response(SandboxProcessOutputSLZ(result).data)

    @swagger_auto_schema(
        tags=["agent_sandbox"], query_serializer=SandboxGetLogsInputSLZ(), responses={200: SandboxGetLogsOutputSLZ()}
    )
    @record_sandbox_request(SandboxOperation.LOGS)
    def logs(self, request, sandbox_id):
        """读取 Agent Sandbox 日志。"""
        sandbox = self.get_sandbox_with_perm(request, sandbox_id)
        slz = SandboxGetLogsInputSLZ(data=request.query_params)
        slz.is_valid(raise_exception=True)
        data = slz.validated_data

        try:
            logs = get_sandbox_client(sandbox).get_logs(
                tail_lines=data.get("tail_lines"),
                timestamps=data["timestamps"],
            )
        except SandboxExecTimeout:
            raise error_codes.AGENT_SANDBOX_PROCESS_EXEC_TIMEOUT
        except SandboxError as exc:
            logger.exception("Failed to get logs from sandbox: %s", sandbox.uuid)
            raise error_codes.AGENT_SANDBOX_PROCESS_OPERATION_FAILED.f(public_detail(exc))
        return Response(SandboxGetLogsOutputSLZ({"logs": logs}).data)
