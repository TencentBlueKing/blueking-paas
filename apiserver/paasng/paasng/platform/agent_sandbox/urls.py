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

from django.urls import include, path

from .views import (
    AgentSandboxConsoleViewSet,
    AgentSandboxFSViewSet,
    AgentSandboxProcessViewSet,
    AgentSandboxViewSet,
    AppScopedAgentSandboxViewSet,
    AppScopedVolumeViewSet,
    SysAgentSandboxAPIPermissionViewSet,
    SysAgentSandboxViewSet,
    SysAppScopedAgentSandboxViewSet,
    SysAppScopedVolumeFileViewSet,
    SysAppScopedVolumeViewSet,
    VolumeFileViewSet,
    VolumeViewSet,
)

urlpatterns = [
    # e2b 兼容层：API Key 管理
    path("", include("paasng.platform.agent_sandbox.e2b.urls")),
    # Volume URLs
    path(
        "api/agent_sandbox/applications/<slug:code>/volumes/",
        VolumeViewSet.as_view({"post": "create", "get": "list"}),
        name="agent_sandbox.volume",
    ),
    path(
        "api/agent_sandbox/applications/<slug:code>/volumes/<uuid:volume_id>",
        VolumeViewSet.as_view({"delete": "destroy"}),
        name="agent_sandbox.volume.destroy",
    ),
    path(
        "api/agent_sandbox/applications/<slug:code>/volumes/<uuid:volume_id>/shares",
        VolumeViewSet.as_view({"post": "share"}),
        name="agent_sandbox.volume.shares",
    ),
    path(
        "api/agent_sandbox/applications/<slug:code>/volumes/<uuid:volume_id>/shares/<slug:grantee_app_code>",
        VolumeViewSet.as_view({"delete": "unshare"}),
        name="agent_sandbox.volume.shares.destroy",
    ),
    # Volume file (persistence) URLs
    path(
        "api/agent_sandbox/applications/<slug:code>/volumes/<uuid:volume_id>/files",
        VolumeFileViewSet.as_view({"get": "list", "delete": "destroy"}),
        name="agent_sandbox.volume.files",
    ),
    path(
        "api/agent_sandbox/applications/<slug:code>/volumes/<uuid:volume_id>/files/stat",
        VolumeFileViewSet.as_view({"get": "stat"}),
        name="agent_sandbox.volume.files.stat",
    ),
    path(
        "api/agent_sandbox/applications/<slug:code>/volumes/<uuid:volume_id>/files/preview",
        VolumeFileViewSet.as_view({"get": "preview"}),
        name="agent_sandbox.volume.files.preview",
    ),
    path(
        "api/agent_sandbox/applications/<slug:code>/volumes/<uuid:volume_id>/files/download_url",
        VolumeFileViewSet.as_view({"get": "download_url"}),
        name="agent_sandbox.volume.files.download_url",
    ),
    path(
        "api/agent_sandbox/applications/<slug:code>/sandboxes/",
        AgentSandboxViewSet.as_view({"post": "create", "get": "list"}),
        name="agent_sandbox.create",
    ),
    # Sandbox URLs by UUID
    path(
        "api/agent_sandbox/sandboxes/<str:sandbox_id>",
        AgentSandboxViewSet.as_view({"delete": "destroy"}),
        name="agent_sandbox.destroy",
    ),
    # Filesystem related URLs
    path(
        "api/agent_sandbox/sandboxes/<str:sandbox_id>/folders/create",
        AgentSandboxFSViewSet.as_view({"post": "create_folder"}),
        name="agent_sandbox.fs.create_folder",
    ),
    path(
        "api/agent_sandbox/sandboxes/<str:sandbox_id>/files/upload",
        AgentSandboxFSViewSet.as_view({"post": "upload_file"}),
        name="agent_sandbox.fs.upload_file",
    ),
    path(
        "api/agent_sandbox/sandboxes/<str:sandbox_id>/files/delete",
        AgentSandboxFSViewSet.as_view({"post": "delete_file"}),
        name="agent_sandbox.fs.delete_file",
    ),
    path(
        "api/agent_sandbox/sandboxes/<str:sandbox_id>/files/download",
        AgentSandboxFSViewSet.as_view({"get": "download_file"}),
        name="agent_sandbox.fs.download_file",
    ),
    # Process related URLs
    path(
        "api/agent_sandbox/sandboxes/<str:sandbox_id>/processes/exec",
        AgentSandboxProcessViewSet.as_view({"post": "exec"}),
        name="agent_sandbox.process.exec",
    ),
    path(
        "api/agent_sandbox/sandboxes/<str:sandbox_id>/processes/code_run",
        AgentSandboxProcessViewSet.as_view({"post": "code_run"}),
        name="agent_sandbox.process.code_run",
    ),
    path(
        "api/agent_sandbox/sandboxes/<str:sandbox_id>/logs",
        AgentSandboxProcessViewSet.as_view({"get": "logs"}),
        name="agent_sandbox.process.logs",
    ),
]

# 开发者中心页面使用的接口，以用户登录态调用
urlpatterns += [
    path(
        "api/bkapps/applications/<slug:code>/agent_sandbox/sandboxes/",
        AgentSandboxConsoleViewSet.as_view({"get": "list"}),
        name="agent_sandbox.console.sandboxes",
    ),
    path(
        "api/bkapps/applications/<slug:code>/agent_sandbox/sandboxes/<uuid:sandbox_id>/webconsole/",
        AgentSandboxConsoleViewSet.as_view({"post": "webconsole"}),
        name="agent_sandbox.console.sandboxes.webconsole",
    ),
]

# System APIs: 给固定的系统调用
urlpatterns += [
    # 授权 Agent Sandbox API 权限
    path(
        "sys/api/agent_sandbox/permissions/grant/",
        SysAgentSandboxAPIPermissionViewSet.as_view({"post": "grant_permissions"}),
        name="sys.api.agent_sandbox.permissions.grant",
    ),
    # 查询应用下的沙箱列表
    path(
        "sys/api/agent_sandbox/applications/<slug:code>/sandboxes/",
        SysAgentSandboxViewSet.as_view({"get": "list"}),
        name="sys.api.agent_sandbox.sandboxes.list",
    ),
    # 应用身份应用态: 本应用 Volume 文件查询/预览/删除/签发下载地址
    path(
        "sys/api/agent_sandbox/applications/<slug:code>/volumes/<uuid:volume_id>/files",
        SysAppScopedVolumeFileViewSet.as_view({"get": "list", "delete": "destroy"}),
        name="sys.api.agent_sandbox.volume_files.list_delete",
    ),
    path(
        "sys/api/agent_sandbox/applications/<slug:code>/volumes/<uuid:volume_id>/files/stat",
        SysAppScopedVolumeFileViewSet.as_view({"get": "stat"}),
        name="sys.api.agent_sandbox.volume_files.stat",
    ),
    path(
        "sys/api/agent_sandbox/applications/<slug:code>/volumes/<uuid:volume_id>/files/preview",
        SysAppScopedVolumeFileViewSet.as_view({"get": "preview"}),
        name="sys.api.agent_sandbox.volume_files.preview",
    ),
    path(
        "sys/api/agent_sandbox/applications/<slug:code>/volumes/<uuid:volume_id>/files/download_url",
        SysAppScopedVolumeFileViewSet.as_view({"get": "download_url"}),
        name="sys.api.agent_sandbox.volume_files.download_url",
    ),
    # 按 UUID 查询/删除 单个沙箱
    path(
        "sys/api/agent_sandbox/sandboxes/<str:sandbox_id>",
        SysAgentSandboxViewSet.as_view({"get": "retrieve", "delete": "destroy"}),
        name="sys.api.agent_sandbox.sandboxes.retrieve_destroy",
    ),
    # 镜像构建 API
    path("sys/api/agent_sandbox/image_build/", include("paasng.platform.agent_sandbox.image_build.urls")),
]

# App-scoped APIs: 应用身份角色 (NON_SYSTEM_APP_SCOPED_MAINTAINER) 调用, 只能操作自身应用
urlpatterns += [
    # 应用身份应用态创建本应用名下的单个沙箱
    path(
        "app_scoped/api/agent_sandbox/applications/<slug:code>/sandboxes/",
        AppScopedAgentSandboxViewSet.as_view({"post": "create"}),
        name="app_scoped.api.agent_sandbox.sandboxes.create",
    ),
    # 应用身份应用态销毁本应用名下的单个沙箱
    path(
        "app_scoped/api/agent_sandbox/applications/<slug:code>/sandboxes/<str:sandbox_id>",
        AppScopedAgentSandboxViewSet.as_view({"delete": "destroy"}),
        name="app_scoped.api.agent_sandbox.sandboxes.destroy",
    ),
    # 应用身份应用态: 沙箱命令执行 / 文件上传下载
    path(
        "app_scoped/api/agent_sandbox/applications/<slug:code>/sandboxes/<str:sandbox_id>/processes/exec",
        AppScopedAgentSandboxViewSet.as_view({"post": "exec"}),
        name="app_scoped.api.agent_sandbox.sandboxes.exec",
    ),
    path(
        "app_scoped/api/agent_sandbox/applications/<slug:code>/sandboxes/<str:sandbox_id>/files/upload",
        AppScopedAgentSandboxViewSet.as_view({"post": "upload_file"}),
        name="app_scoped.api.agent_sandbox.sandboxes.upload_file",
    ),
    path(
        "app_scoped/api/agent_sandbox/applications/<slug:code>/sandboxes/<str:sandbox_id>/files/download",
        AppScopedAgentSandboxViewSet.as_view({"get": "download_file"}),
        name="app_scoped.api.agent_sandbox.sandboxes.download_file",
    ),
    # 应用身份应用态: 本应用下的 Volume 增删查
    path(
        "app_scoped/api/agent_sandbox/applications/<slug:code>/volumes/",
        AppScopedVolumeViewSet.as_view({"get": "list", "post": "create"}),
        name="app_scoped.api.agent_sandbox.volumes.list_create",
    ),
    path(
        "app_scoped/api/agent_sandbox/applications/<slug:code>/volumes/<uuid:volume_id>",
        AppScopedVolumeViewSet.as_view({"delete": "destroy"}),
        name="app_scoped.api.agent_sandbox.volumes.destroy",
    ),
]
