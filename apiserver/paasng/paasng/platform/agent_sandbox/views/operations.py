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

"""用户态与应用态 (系统 API) 进程/文件/卷操作接口的共享编排

入口只保留各自不同的部分: 鉴权 / 应用与沙箱归属校验; 底层调用与异常 -> 错误码映射共用.
"""

import logging
from pathlib import PurePosixPath
from typing import Any

from django.http import HttpResponse
from django.utils.translation import gettext as _

from paasng.platform.agent_sandbox.exceptions import (
    SandboxError,
    SandboxExecTimeout,
    SandboxServiceNotReady,
    VolumeInUse,
    VolumeNotFound,
)
from paasng.platform.agent_sandbox.models import Sandbox, Volume
from paasng.platform.agent_sandbox.utils import public_detail
from paasng.platform.agent_sandbox.volume import delete_volume
from paasng.platform.applications.models import Application
from paasng.utils.error_codes import error_codes

logger = logging.getLogger(__name__)


def exec_in_sandbox_or_raise(sandbox: Sandbox, client: Any, data: dict[str, Any]) -> Any:
    """在沙箱内执行命令并映射异常为错误码.

    :param sandbox: 目标沙箱
    :param client: 已构建的沙箱客户端
    :param data: `SandboxExecInputSLZ.validated_data`
    """
    try:
        return client.exec(
            cmd=data["cmd"],
            cwd=data.get("cwd"),
            env_vars=data["env_vars"],
            timeout=data["timeout"],
        )
    except SandboxExecTimeout:
        raise error_codes.AGENT_SANDBOX_PROCESS_EXEC_TIMEOUT.f(
            _("超时时间: {timeout}s").format(timeout=data["timeout"])
        )
    except SandboxServiceNotReady:
        raise error_codes.AGENT_SANDBOX_SERVICE_NOT_READY
    except SandboxError as exc:
        logger.exception("Failed to execute command in sandbox: %s", sandbox.uuid)
        raise error_codes.AGENT_SANDBOX_PROCESS_OPERATION_FAILED.f(public_detail(exc))


def upload_file_to_sandbox_or_raise(sandbox: Sandbox, client: Any, data: dict[str, Any]) -> None:
    """上传文件到沙箱并映射异常为错误码.

    :param sandbox: 目标沙箱
    :param client: 已构建的沙箱客户端
    :param data: `SandboxUploadFileInputSLZ.validated_data`
    """
    try:
        client.upload_file(file=data["file"].read(), remote_path=data["path"])
    except SandboxServiceNotReady:
        raise error_codes.AGENT_SANDBOX_SERVICE_NOT_READY
    except SandboxError as exc:
        logger.exception("Failed to upload file to sandbox: %s", sandbox.uuid)
        raise error_codes.AGENT_SANDBOX_FILE_OPERATION_FAILED.f(public_detail(exc))


def download_file_from_sandbox_or_raise(sandbox: Sandbox, client: Any, data: dict[str, Any]) -> bytes:
    """从沙箱下载文件内容并映射异常为错误码.

    :param sandbox: 目标沙箱
    :param client: 已构建的沙箱客户端
    :param data: `SandboxDownloadFileInputSLZ.validated_data`
    """
    try:
        return client.download_file(remote_path=data["path"])
    except SandboxServiceNotReady:
        raise error_codes.AGENT_SANDBOX_SERVICE_NOT_READY
    except SandboxError as exc:
        logger.exception("Failed to download file from sandbox: %s", sandbox.uuid)
        raise error_codes.AGENT_SANDBOX_FILE_OPERATION_FAILED.f(public_detail(exc))


def build_download_file_response(content: bytes, path: str) -> HttpResponse:
    """构造附件下载响应."""
    filename = PurePosixPath(path).name or "sandbox-file"
    response = HttpResponse(content, content_type="application/octet-stream")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Access-Control-Expose-Headers"] = "Content-Disposition"
    return response


def create_volume_or_raise(application: Application, data: dict[str, Any]) -> Volume:
    """为应用创建共享存储卷并映射异常为错误码.

    :param application: 目标应用
    :param data: `VolumeCreateInputSLZ.validated_data`
    """
    if Volume.objects.filter(application=application, name=data["name"], deleted_at__isnull=True).exists():
        raise error_codes.AGENT_SANDBOX_VOLUME_ALREADY_EXISTS

    try:
        return Volume.objects.create(
            application=application,
            name=data["name"],
            display_name=data.get("display_name", ""),
            tenant_id=application.tenant_id,
        )
    except Exception:
        logger.exception("Failed to create volume for app %s", application.code)
        raise error_codes.AGENT_SANDBOX_VOLUME_CREATE_FAILED


def delete_volume_or_raise(volume: Volume) -> None:
    """删除共享存储卷并映射异常为错误码.

    :param volume: 待删除的 Volume
    """
    try:
        delete_volume(volume)
    except VolumeNotFound:
        raise error_codes.AGENT_SANDBOX_VOLUME_NOT_FOUND
    except VolumeInUse:
        raise error_codes.AGENT_SANDBOX_VOLUME_IN_USE
    except SandboxServiceNotReady:
        raise error_codes.AGENT_SANDBOX_SERVICE_NOT_READY
    except SandboxError:
        logger.exception("Failed to delete volume: %s", volume.uuid)
        raise error_codes.AGENT_SANDBOX_VOLUME_DELETE_FAILED
