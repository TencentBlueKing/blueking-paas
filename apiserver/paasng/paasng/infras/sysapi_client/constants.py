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
from blue_krill.data_types.enum import EnumField, IntStructuredEnum, StrStructuredEnum
from django.utils.translation import gettext_lazy as _


class ClientRole(IntStructuredEnum):
    """The role of the system API client. Each role has a different set of permissions."""

    NOBODY = EnumField(1, label=_("没有特定角色"))

    BASIC_READER = EnumField(50, label=_("基础可读"))
    BASIC_MAINTAINER = EnumField(60, label=_("基础管理"))
    LIGHT_APP_MAINTAINER = EnumField(70, label=_("轻应用管理"))

    LESSCODE = EnumField(80, label=_("lesscode 系统专用角色"))
    AIDEV = EnumField(90, label=_("AIDev 系统专用角色"))
    APP_SPARK = EnumField(100, label=_("AppSpark 系统专用角色"))
    # 应用身份角色 (非系统用户): 任意应用均可被升级为该角色, 数据边界为只能操作自身 (网关认证应用) 名下的应用.
    # 该角色仅对经 API 网关应用认证 (request.app verified + AuthenticatedAppAsClient 绑定) 的调用方成立,
    # 仅通过 SysAPIClient private token 认证 (无网关应用信息) 时无法通过归属校验.
    NON_SYSTEM_APP_SCOPED_MAINTAINER = EnumField(110, label=_("自身应用管理角色"))


class ClientAction(StrStructuredEnum):
    """The action of the system API client, it's referenced by the client role."""

    # 供普通的第三方系统使用
    READ_APPLICATIONS = EnumField("sysapi:read:applications", label=_("读取应用信息"))
    MANAGE_APPLICATIONS = EnumField("sysapi:manage:applications", label=_("管理应用信息"))
    READ_SERVICES = EnumField("sysapi:read:services", label=_("读取增强服务信息"))

    # 仅供平台内部系统使用
    MANAGE_ACCESS_CONTROL = EnumField("sysapi:manage:access_control", label=_("管理应用访问控制"))

    # 供轻应用系统使用
    MANAGE_LIGHT_APPLICATIONS = EnumField("sysapi:manage:light-applications", label=_("管理轻应用"))

    # 仅提供给 LessCode 系统使用
    READ_DB_CREDENTIAL = EnumField("sysapi:read:db-credential", label=_("读取 DB 凭证信息"))
    BIND_DB_SERVICE = EnumField("sysapi:bind:db-service", label=_("绑定 DB 服务"))

    # 目前仅供 AIDev 平台使用
    GRANT_APIGW_PERMISSIONS = EnumField("sysapi:grant:apigw-permissions", label=_("授权网关 API 权限"))
    BUILD_SANDBOX_IMAGE = EnumField("sysapi:build:sandbox-image", label=_("构建沙箱镜像"))
    CREATE_AI_AGENT_APP = EnumField("sysapi:create:ai-agent-app", label=_("创建 AI Agent 应用"))
    # 以用户凭证为 AI Agent 应用申请 AccessToken, 只给 AIDEV 使用
    FETCH_APP_ACCESS_TOKEN = EnumField("sysapi:fetch:app-access-token", label=_("申请应用 AccessToken"))

    # AIDev 与 AppSpark 共用：各自只能操作自己管理的应用，归属由视图按调用方角色判断
    UPLOAD_SOURCE_PACKAGE = EnumField("sysapi:upload:source-package", label=_("上传源码包"))
    # 包含部署、查部署结果、中断部署、读取部署日志、下架、查下架结果
    DEPLOY_APPLICATIONS = EnumField("sysapi:deploy:applications", label=_("部署/下架应用"))
    READ_AI_AGENT_APP = EnumField("sysapi:read:ai-agent-app", label=_("查询 AI Agent 应用信息"))
    MANAGE_AI_AGENT_PROCESS = EnumField("sysapi:manage:ai-agent-process", label=_("管理 AI Agent 应用进程"))
    # 管理 AI Agent 应用下的沙箱, 只给 AIDEV 使用
    MANAGE_AI_AGENT_SANDBOX = EnumField("sysapi:manage:ai-agent-sandbox", label=_("管理 AI Agent 应用沙箱"))
    # 管理自身应用下的沙箱, 只给 NON_SYSTEM_APP_SCOPED_MAINTAINER 使用 (调用方 == 路径应用)
    MANAGE_OWN_APP_SANDBOX = EnumField("sysapi:manage:own-app-sandbox", label=_("管理自身应用沙箱"))

    # 仅供 AppSpark 使用
    CREATE_APP_SPARK_APP = EnumField("sysapi:create:app-spark-app", label=_("创建 AppSpark 应用"))
    # 与 LessCode 的 BIND_DB_SERVICE 不同：可绑任意增强服务，只能操作调用方自己管理的应用，归属由视图按角色判断
    BIND_MANAGED_APP_SERVICE = EnumField("sysapi:bind:managed-app-service", label=_("为所管理的应用绑定增强服务"))

    # 第三方系统不经开发者中心应用，直接申请、查询、释放增强服务实例
    MANAGE_STANDALONE_SERVICES = EnumField("sysapi:manage:standalone-services", label=_("管理独立增强服务实例"))

    # 云 API 管理: 查询网关 / MCP Server 与其接口, 以应用身份申请权限并查询申请状态
    MANAGE_CLOUD_API = EnumField("sysapi:manage:cloud-api", label=_("云 API 管理"))

    # 给会创建应用的系统在创建前检查应用 ID 和名称能否使用
    VALIDATE_APP_BASIC_INFO = EnumField("sysapi:validate:app-basic-info", label=_("校验应用 ID 和名称"))

    # 仅供 AIDEV 使用: 编辑 AI Agent 插件应用的市场档案 (简介, 联系人, 分类, 使用方)
    MANAGE_PLUGIN_PROFILE = EnumField("sysapi:manage:plugin-profile", label=_("管理插件档案"))
