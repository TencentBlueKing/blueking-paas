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
from collections.abc import Callable
from datetime import timedelta
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlencode, urlparse

from django.http import HttpResponse
from django.utils import timezone
from django.utils.translation import gettext as _

from paasng.platform.agent_sandbox.artifact import (
    archive_volume_file,
    build_download_url,
    build_preview_url,
    delete_volume_artifact,
)
from paasng.platform.agent_sandbox.exceptions import (
    SandboxArchiveFailed,
    SandboxDaemonAPIError,
    SandboxError,
    SandboxExecTimeout,
    SandboxFileNotFound,
    SandboxFileNotPreviewable,
    SandboxFileTooLarge,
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


def _call_volume_daemon_or_raise(action: str, volume_id: Any, func: Callable[[], Any]) -> Any:
    """执行 resident daemon 调用并映射基础设施异常为错误码.

    - `SandboxServiceNotReady` -> `AGENT_SANDBOX_SERVICE_NOT_READY`
    - `SandboxFileNotFound` -> `AGENT_SANDBOX_FILE_NOT_FOUND`
    - `SandboxDaemonAPIError`: 4xx 透传 `public_detail` 为文件操作失败, 其余记录后转 DAEMON_API_ERROR
    - 其它 `SandboxError`: 记录后转 FILE_OPERATION_FAILED

    领域异常 (如 `SandboxFileNotPreviewable` / `SandboxFileTooLarge` /
    `SandboxArchiveFailed`) 由调用方在 `func` 内先转换为精确错误码.
    """
    try:
        return func()
    except SandboxServiceNotReady:
        raise error_codes.AGENT_SANDBOX_SERVICE_NOT_READY
    except SandboxFileNotFound:
        raise error_codes.AGENT_SANDBOX_FILE_NOT_FOUND
    except SandboxDaemonAPIError as exc:
        detail = public_detail(exc)
        if exc.status_code is not None and 400 <= exc.status_code < 500:
            # 客户端错误(如非法路径): 透传 daemon 返回的安全信息, 不记录 traceback
            raise error_codes.AGENT_SANDBOX_FILE_OPERATION_FAILED.f(detail)
        logger.exception("Failed to %s in volume: %s", action, volume_id)
        raise error_codes.AGENT_SANDBOX_DAEMON_API_ERROR.f(detail)
    except SandboxError:
        logger.exception("Failed to %s in volume: %s", action, volume_id)
        raise error_codes.AGENT_SANDBOX_FILE_OPERATION_FAILED


def list_volume_files_or_raise(volume: Volume, client: Any, data: dict[str, Any]) -> Any:
    """列出 Volume 内文件(分页)并映射异常为错误码.

    :param volume: 目标 Volume
    :param client: 常驻 daemon 客户端
    :param data: `VolumeFileListInputSLZ.validated_data`
    """
    return _call_volume_daemon_or_raise(
        "list files",
        volume.uuid,
        lambda: client.list(
            base_path=volume.storage_path,
            rel_path=data["path"],
            is_recursive=data["is_recursive"],
            page=data["page"],
            page_size=data["page_size"],
            since=data["since"],
            until=data["until"],
        ),
    )


def stat_volume_file_or_raise(volume: Volume, client: Any, data: dict[str, Any]) -> Any:
    """查询 Volume 内文件元数据并映射异常为错误码.

    :param volume: 目标 Volume
    :param client: 常驻 daemon 客户端
    :param data: `VolumeFileStatInputSLZ.validated_data`
    """
    return _call_volume_daemon_or_raise(
        "stat file",
        volume.uuid,
        lambda: client.stat(base_path=volume.storage_path, rel_path=data["path"]),
    )


def preview_volume_file_or_raise(volume: Volume, client: Any, data: dict[str, Any]) -> tuple[bytes, bool]:
    """文本小段预览 Volume 内文件并映射异常为错误码.

    :param volume: 目标 Volume
    :param client: 常驻 daemon 客户端
    :param data: `VolumeFilePreviewInputSLZ.validated_data`
    :returns: ``(content, truncated)``
    """

    def _preview() -> tuple[bytes, bool]:
        try:
            return client.preview(
                base_path=volume.storage_path,
                rel_path=data["path"],
                max_bytes=data["max_bytes"],
            )
        except SandboxFileNotPreviewable:
            raise error_codes.AGENT_SANDBOX_FILE_NOT_PREVIEWABLE

    return _call_volume_daemon_or_raise("preview file", volume.uuid, _preview)


def build_volume_file_preview_response(content: bytes, truncated: bool) -> HttpResponse:
    """构造 Volume 文件文本预览响应."""
    response = HttpResponse(content, content_type="text/plain; charset=utf-8")
    response["X-Truncated"] = "true" if truncated else "false"
    response["Access-Control-Expose-Headers"] = "X-Truncated"
    return response


def build_volume_file_download_url_or_raise(volume: Volume, client: Any, data: dict[str, Any]) -> dict[str, Any]:
    """归档到 bkrepo(按需)并签发下载 URL 与预览页 URL.

    :param volume: 目标 Volume
    :param client: 常驻 daemon 客户端
    :param data: `VolumeFileDownloadURLInputSLZ.validated_data`
    :returns: 可直接交给 `VolumeFileDownloadURLOutputSLZ` 的数据
    """

    def _build() -> dict[str, Any]:
        try:
            artifact = archive_volume_file(volume, data["path"], client=client)
            base_url = build_download_url(artifact, expires_in=data["expires_in"])
            sep = "&" if urlparse(base_url).query else "?"
            download_url = f"{base_url}{sep}{urlencode({'download': 'true'})}"
            preview_url = build_preview_url(artifact, expires_in=data["expires_in"])
        except SandboxFileTooLarge:
            raise error_codes.AGENT_SANDBOX_FILE_TOO_LARGE
        except SandboxArchiveFailed:
            logger.exception("Failed to archive file in volume: %s", volume.uuid)
            raise error_codes.AGENT_SANDBOX_ARCHIVE_FAILED

        return {
            "download_url": download_url,
            "preview_url": preview_url,
            "expires_at": timezone.now() + timedelta(seconds=data["expires_in"]),
            "size": artifact.size,
            "sha256": artifact.sha256,
        }

    return _call_volume_daemon_or_raise("build download url", volume.uuid, _build)


def delete_volume_file_or_raise(volume: Volume, client: Any, data: dict[str, Any]) -> None:
    """删除 Volume 内单个文件并清理其归档产物.

    :param volume: 目标 Volume
    :param client: 常驻 daemon 客户端
    :param data: `VolumeFileDeleteInputSLZ.validated_data`
    """

    def _delete() -> None:
        client.delete(base_path=volume.storage_path, rel_path=data["path"])
        # 清理 bkrepo 对象 + 去重表记录, 避免下次归档命中陈旧映射 / "Node existed"
        delete_volume_artifact(volume, data["path"])

    _call_volume_daemon_or_raise("delete file", volume.uuid, _delete)
