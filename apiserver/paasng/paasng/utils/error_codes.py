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

from blue_krill.web.std_error import ErrorCode
from django.utils.translation import gettext_lazy as _


class ErrorCodes:
    # 平台管理员相关
    USER_PROFILE_NOT_FOUND = ErrorCode(_("用户不存在"))
    USER_PROFILE_AUTO_CREATE_DISABLED = ErrorCode(
        _("开发者中心未开放自助注册，请联系平台管理员添加用户"), status_code=403
    )

    # 用户特性相关
    USER_FEATURE_FLAG_NOT_FOUND = ErrorCode(_("用户特性不存在"))
    USER_FEATURE_FLAG_ALREADY_EXISTS = ErrorCode(_("用户特性已存在"))

    # 已授权应用相关
    APP_NOT_FOUND = ErrorCode(_("应用不存在"))
    SYSAPI_CLIENT_ROLE_NOT_FOUND = ErrorCode(_("指定的 sysapi client 权限不存在"))
    SYSAPI_CLIENT_NOT_FOUND = ErrorCode(_("请求未携带有效的 sysapi client 信息"))
    APP_AUTHENTICATED_ALREADY_EXISTS = ErrorCode(_("应用已经添加了授权关系"))
    SYSAPI_CLIENT_ALREADY_EXISTS = ErrorCode(_("指定的 sysapi client 已存在"))
    SYSAPI_CLIENT_PERM_DENIED = ErrorCode(_("当前的 sysapi client 无权访问"), status_code=403)

    # 用户与通知相关
    ERROR_SENDING_NOTIFICATION = ErrorCode(_("发送通知消息失败，请稍候重试"))
    NOTIFICATION_DISABLED = ErrorCode(_("暂不支持发送通知"))
    # 人员管理
    MEMBERSHIP_DELETE_FAILED = ErrorCode(_("应用应该至少拥有一个管理员"))
    MEMBERSHIP_CREATE_FAILED = ErrorCode(_("成员创建失败"))
    MEMBERSHIP_OWNER_FAILED = ErrorCode(_("应用所有者不能执行该操作"))
    # 云 API 管理
    QUERY_API_LIST_FAILED = ErrorCode(_("查询API列表失败"))
    CLIENT_CREDENTIALS_MISSING = ErrorCode(_("应用身份凭证缺失"))
    # 云 API 权限申请记录取消/删除
    CLOUD_API_APPLY_RECORD_NOT_FOUND = ErrorCode(_("云 API 权限申请记录不存在"), status_code=404)
    CLOUD_API_APPLY_RECORD_STATUS_INVALID = ErrorCode(
        _("云 API 权限申请记录状态已变更，请刷新后重试"), status_code=400
    )
    CLOUD_API_OPERATED_BY_INVALID = ErrorCode(_("当前用户标识不符合云 API 要求，无法执行该操作"), status_code=400)
    CLOUD_API_SERVICE_UNAVAILABLE = ErrorCode(_("云 API 服务暂不可用，请稍后重试"), status_code=503)
    # 应用创建 & 删除
    CANNOT_CREATE_APP = ErrorCode(_("应用创建失败"))
    CANNOT_CREATE_APP_BKAUTH_CONFLICT = ErrorCode(
        _("应用 ID（{code}）冲突，该 ID 已存在于 bkAuth 系统中"), status_code=409
    )
    CANNOT_INIT_APP_TEMPLATE = ErrorCode(_("初始化应用源码模板失败"))
    CANNOT_DELETE_APP = ErrorCode(_("应用删除失败"))
    APP_RES_PROTECTED = ErrorCode(_("访问受保护资源失败"))
    CANNOT_HARD_DELETE_APP = ErrorCode(_("无法彻底删除应用"))
    # 模块
    CANNOT_CREATE_MODULE = ErrorCode(_("模块创建失败"))
    CANNOT_SET_DEFAULT = ErrorCode(_("设置默认访问模块失败"))
    CANNOT_DELETE_MODULE = ErrorCode(_("删除模块失败"))
    CREATE_MODULE_QUOTA_EXCEEDED = ErrorCode(_("模块创建数量已达到配额上限"))
    # 资源配额方案
    CANNOT_DELETE_RES_QUOTA_PLAN = ErrorCode(_("删除资源配额方案失败"))
    # 进程操作
    CANNOT_OPERATE_PROCESS = ErrorCode(_("操作进程失败"))
    QUERY_PROCESS_FAILED = ErrorCode(_("获取进程信息失败"))
    PROCESS_OPERATION_TOO_OFTEN = ErrorCode(_("进程操作过于频繁，请稍后再试"))
    # 增强服务
    CANNOT_BIND_SERVICE = ErrorCode(_("增强服务绑定失败"), code_num=4313010)
    CANNOT_PROVISION_INSTANCE = ErrorCode(_("配置资源实例失败"), code_num=4313020)
    CANNOT_GET_CLUSTER_INFO = ErrorCode(_("获取集群信息失败"), code_num=4313021)
    RESOURCE_POOL_IS_EMPTY = ErrorCode(_("资源池为空"), code_num=4313022)
    CANNOT_DESTROY_SERVICE = ErrorCode(_("服务删除失败"), code_num=4313040)
    CREATE_SHARED_ATTACHMENT_ERROR = ErrorCode(_("共享增强服务失败"), code_num=4313050)
    CANNOT_DESTROY_CI_RESOURCES = ErrorCode(_("CI相关资源删除失败"), code_num=4313081)
    CANNOT_READ_INSTANCE_INFO = ErrorCode(_("读取增强服务实例信息失败"), code_num=4313082)
    UNSUPPORTED_OPERATION = ErrorCode(_("增强服务暂时不支持该操作"))
    # 部署
    CANNOT_GET_DEPLOYMENT = ErrorCode(_("查询部署信息失败"), code_num=4311001)
    CANNOT_GET_DEPLOYMENT_PHASES = ErrorCode(_("查询部署阶段信息失败"), code_num=4311002)
    CANNOT_DEPLOY_APP = ErrorCode(_("部署失败"), code_num=4311003)
    CANNOT_DEPLOY_ONGOING_EXISTS = ErrorCode(_("部署失败，已有部署任务进行中，请刷新查看"), code_num=4311004)
    APP_NOT_RELEASED = ErrorCode(_("应用尚未在该环境发布过"), code_num=4311005)
    RESTRICT_ROLE_DEPLOY_ENABLED = ErrorCode(_("已开启部署权限控制，仅管理员可以操作"), code_num=4311006)
    CHANNEL_NOT_FOUND = ErrorCode(_("日志流管道不存在"), status_code=404, code_num=4311007)
    DEPLOY_INTERRUPTION_FAILED = ErrorCode(_("中止部署失败"), code_num=4311008)
    SVR_VERSION_CHECK_FAILED = ErrorCode(_("平台服务版本检测失败"), code_num=4311009)
    BUILD_DEBUG_STALE_DEPLOYMENT = ErrorCode(_("构建调试任务过期"), code_num=4311010)
    BUILD_DEBUG_UNAVAILABLE = ErrorCode(_("构建调试任务不可用"), code_num=4311011)
    # CI
    RESOURCE_NOT_READY_BEFORE_OAUTH = ErrorCode(_("CI 相关资源尚未创建，无法获取授权链接"))
    FAILED_TO_GET_OAUTH_URL = ErrorCode(_("获取授权链接失败"))
    # 代码仓库
    CANNOT_BIND_REPO = ErrorCode(_("仓库绑定失败"), code_num=4312001)
    CANNOT_GET_REPO = ErrorCode(_("无法获取源码信息"), code_num=4312002)
    NEED_TO_BIND_OAUTH_INFO = ErrorCode(_("尚未绑定 OAUTH 授权信息"), code_num=4312003)
    CANNOT_GET_REVISION = ErrorCode(_("无法获取代码版本"), code_num=4312004)
    CANNOT_MODIFY_REPO_BACKEND = ErrorCode(_("无法切换源码仓库类型"), code_num=4312005)
    CANNOT_CREATE_SVN_TAG = ErrorCode(_("无法创建 Svn tag"), code_num=4312006)
    UNSUPPORTED_SOURCE_TYPE = ErrorCode(_("未支持的源码类型"), code_num=4312007)
    UNSUPPORTED_SOURCE_ORIGIN = ErrorCode(_("未支持的源码来源"), code_num=4312008)
    PACKAGE_ALREADY_EXISTS = ErrorCode(_("源码包已存在"), code_num=4312009)
    MISSING_VERSION_INFO = ErrorCode(_("缺失版本信息"), code_num=4312010)
    OBJECT_STORE_EXCEPTION = ErrorCode(_("对象存储服务异常"), code_num=4312011)
    CANNOT_COMMIT_TO_REPOSITORY = ErrorCode(_("代码提交失败"), code_num=4312012)
    CANNOT_CREATE_CODEBASE_CONFIG = ErrorCode(_("创建代码库配置失败"))
    AI_AGENT_APP_REQUIRED = ErrorCode(_("仅 AI Agent 应用支持该操作"), status_code=403)
    APP_SPARK_APP_REQUIRED = ErrorCode(_("应用不归 AppSpark 管理"), status_code=403)
    APP_SPARK_MODULE_REQUIRED = ErrorCode(_("AppSpark 只能操作应用的默认模块"), status_code=403)
    # 独立增强服务实例（不归属于应用，由第三方系统直接申请）
    STANDALONE_SERVICE_NOT_CONFIGURED = ErrorCode(_("未给当前调用方配置该增强服务的方案"))
    STANDALONE_SERVICE_INSTANCE_NOT_FOUND = ErrorCode(_("增强服务实例不存在"), status_code=404)
    STANDALONE_SERVICE_KEY_CONFLICT = ErrorCode(_("该幂等键已用于申请该增强服务的其他方案"), status_code=409)
    SYSAPI_ENV_NOT_ALLOWED = ErrorCode(_("当前调用方不允许操作该环境"))
    # 应用态以用户身份签发 AccessToken 时, 用户与应用必须属于同一租户
    USER_APP_TENANT_MISMATCH = ErrorCode(_("用户与目标应用不属于同一租户"), status_code=403)
    # 部署配置
    BIND_RUNTIME_FAILED = ErrorCode(_("绑定运行时失败"), code_num=4313001)
    # 日志
    QUERY_LOG_FAILED = ErrorCode(_("查询日志失败"))
    QUERY_REQUEST_ERROR = ErrorCode(_("查询日志失败，请检查查询条件"))
    CUSTOM_COLLECTOR_NOT_EXISTED = ErrorCode(_("日志平台-「自定义上报」配置不存在"))
    CANNOT_DELETE_CUSTOM_COLLECTOR = ErrorCode(_("删除日志采集规则失败"))
    CUSTOM_COLLECTOR_UNSUPPORTED = ErrorCode(_("暂不支持自定义日志采集"))
    ES_NOT_CONFIGURED = ErrorCode(_("ElasticSearch 未配置"))
    # 权限管理
    CANNOT_MODIFY_ITEM = ErrorCode(_("当前项不允许变更"))
    # 迁移
    APP_NOT_DEPLOYED_IN_ANY_ENV = ErrorCode(_("应用尚未在任何环境部署"))
    LEGACY_MIGRATION_CONFIRMED_FAILED = ErrorCode(_("应用迁移确认, 切换入口失败"))
    APP_NOT_OFFLINE_IN_PAAS3 = ErrorCode(_("应用在新版开发者中心未完全下架"))
    APP_NOT_OFFLINE_IN_PAAS2 = ErrorCode(_("应用在旧版开发者中心未完全下架"))
    APP_MIGRATION_FAILED = ErrorCode(_("应用迁移失败"))
    APP_ROLLBACK_FAILED = ErrorCode(_("应用回滚失败"))
    APP_MIGRATION_CONFIRMED_FAILED = ErrorCode(_("应用迁移确认失败"))
    # 下架
    CANNOT_GET_OFFLINE = ErrorCode(_("查询下线信息失败"))
    CANNOT_OFFLINE_APP = ErrorCode(_("下线失败"))
    # 应用态下架单独给出这两种情况，调用方据此区分「环境本就没部署过」和「已有下架在进行」，不用解析文案
    OFFLINE_ENV_NOT_DEPLOYED = ErrorCode(_("没有找到对应的部署记录，不允许下架"))
    OFFLINE_ALREADY_IN_PROGRESS = ErrorCode(_("存在正在进行的下架任务，请勿重复操作"))
    # 市场上架
    RELEASED_MARKET_CONDITION_NOT_MET = ErrorCode(_("未满足应用市场服务开启条件"))
    # 资源 Metrics
    APP_METRICS_UNSUPPORTED = ErrorCode(_("应用资源 metrics 暂不支持"))
    CANNOT_FETCH_RESOURCE_METRICS = ErrorCode(_("无法获取应用资源 metrics"))
    # Monitor
    INIT_ALERT_RULES_FAILED = ErrorCode(_("初始化告警规则失败"))
    QUERY_ALERTS_FAILED = ErrorCode(_("查询告警失败"))
    QUERY_ALARM_STRATEGIES_FAILED = ErrorCode(_("查询告警策略失败"))
    # 独立域名
    CANNOT_UPDATE_DOMAIN = ErrorCode(_("无法更新独立域名"))
    CANNOT_CREATE_DOMAIN = ErrorCode(_("无法添加独立域名"))
    CANNOT_DELETE_DOMAIN = ErrorCode(_("无法删除独立域名"))
    # 应用未开启引擎
    ENGINE_DISABLED = ErrorCode(_("应用引擎未开启"))
    # 访问量统计
    REQUEST_PA_FAIL = ErrorCode(_("访问量统计接口异常"))
    ERROR_UPDATING_TRACKING_STATUS = ErrorCode(_("更新统计功能状态失败"))
    # YAML文件导入
    NOT_YAML_FILE = ErrorCode(_("不是yaml文件"))
    ERROR_FILE_FORMAT = ErrorCode(_("文件格式错误"))
    # 文档填写
    DOC_TEMPLATE_ID_NOT_FOUND = ErrorCode(_("文档模板不存在"))
    # S-Mart 应用
    PREPARED_PACKAGE_NOT_FOUND = ErrorCode(_("没找到任何待创建的 S-Mart 应用包"), code_num=4314001)
    PREPARED_PACKAGE_ERROR = ErrorCode(_("预处理 S-Mart 应用包异常"))
    MISSING_DESCRIPTION_INFO = ErrorCode(_("缺失应用描述文件"), code_num=4314002)
    FAILED_TO_HANDLE_APP_DESC = ErrorCode(_("分析应用描述文件异常"), code_num=4314003)
    FAILED_TO_PUSH_IMAGE = ErrorCode(_("访问容器镜像仓库异常"), code_num=4314004)
    FILE_CORRUPTED_ERROR = ErrorCode(_("S-Mart 应用源码文件损坏"))
    PACKAGE_NOT_FOUND = ErrorCode(_("找不到指定的应用包"))
    # 构建 S-Mart 软件包应用
    CANNOT_BUILD_ONGOING_EXISTS = ErrorCode(_("构建失败，已有构建任务进行中，请刷新查看"))
    NOT_FOUND_SMART_BUILD = ErrorCode(_("找不到指定的 S-Mart 包构建记录"))
    SMART_BUILD_INTERRUPTION_FAILED = ErrorCode(_("中止构建失败"))
    ARTIFACT_NOT_FOUND = ErrorCode(_("制品不存在"))
    CANNOT_GET_SMART_BUILD_PHASES = ErrorCode(_("无法获取 S-Mart 构建的阶段信息"))
    # 对外接口异常
    CANNOT_GET_BK_USER_CREDENTIAL = ErrorCode(_("无法获取用户凭证"))
    # 上游登录服务不可用
    USER_LOGIN_SERVICE_UNAVAILABLE = ErrorCode(_("用户登录服务暂不可用，请稍后重试"), status_code=503)
    # Oauth 相关错误
    OAUTH_UNKNOWN_BACKEND_NAME = ErrorCode(_("Oauth 后端类型无效"))
    # Feature Flag 相关错误
    FEATURE_FLAG_DISABLED = ErrorCode(_("暂不支持该功能"))
    # 请求第三方接口错误
    REMOTE_REQUEST_ERROR = ErrorCode(_("请求第三方接口错误"))
    # 云API配置错误
    CLOUDAPI_PATH_ERROR = ErrorCode(_("云API相关接口路径错误"))
    CLOUDAPI_REGION_NOT_FOUND = ErrorCode(_("云API中Region对应的用户类型未配置"))

    # 蓝鲸插件（bk_plugin）相关
    APP_IS_NOT_BK_PLUGIN = ErrorCode(_("应用不是“蓝鲸插件”类型"))
    UNABLE_TO_SET_DISTRIBUTORS = ErrorCode(_("无法设置插件使用方，请稍候重试"))
    DISTRIBUTOR_NOT_FOUND = ErrorCode(_("插件使用方不存在"))
    UNABLE_TO_GRANT_DISTRIBUTOR = ErrorCode(_("无法授权插件使用方，请稍候重试"))
    UNABLE_TO_REVOKE_DISTRIBUTOR = ErrorCode(_("无法撤销插件使用方，请稍候重试"))
    # 应用模板相关
    NORMAL_TMPL_NOT_FOUND = ErrorCode(_("指定的应用模板不存在或不可用"))
    UNKNOWN_TEMPLATE = ErrorCode(_("无效的应用模板"))
    CANNOT_CREATE_TMPL = ErrorCode(_("创建应用模板失败"))

    # 创建应用相关
    CREATE_LESSCODE_APP_ERROR = ErrorCode(_("创建蓝鲸运维开发平台应用错误"))
    CREATE_APP_FAILED = ErrorCode(_("创建应用失败"))
    REPO_ACCESS_TOKEN_PERM_DENIED = ErrorCode(_("没有权限操作代码仓库"))
    REPO_DEFAULT_SCOPE_PERMISSION_ERROR = ErrorCode(_("没有权限在默认空间创建仓库"))

    # Admin 相关
    CONTROLLER_INTERNAL_ERROR = ErrorCode(_("engine 服务错误"))

    # 权限中心相关
    INITIALIZE_APP_MEMBERS_ERROR = ErrorCode(_("初始化应用成员信息失败"))
    CREATE_APP_MEMBERS_ERROR = ErrorCode(_("添加应用成员失败"))
    UPDATE_APP_MEMBERS_ERROR = ErrorCode(_("修改应用成员失败"))
    DELETE_APP_MEMBERS_ERROR = ErrorCode(_("删除应用成员失败"))

    # BCS 组件相关
    EGRESS_SPEC_NOT_FOUND = ErrorCode(_("指定环境的 Egress 配置不存在"))

    # 平台升级提醒
    ACTION_NOT_AVAILABLE = ErrorCode(_("因该功能正在升级改造，操作暂不可用。"), status_code=503)
    MODIFY_UNSUPPORTED = ErrorCode(_("暂不支持修改该配置"))

    # workloads error code
    # Custom Domain Start
    DELETE_CUSTOM_DOMAIN_FAILED = ErrorCode("删除独立域名失败")
    CREATE_CUSTOM_DOMAIN_FAILED = ErrorCode("创建独立域名失败")
    UPDATE_CUSTOM_DOMAIN_FAILED = ErrorCode("修改独立域名失败")

    TXT_FILE_UNSUPPORTED = ErrorCode(_("仅云原生应用支持配置 txt 校验文件"))
    TXT_FILE_UNSUPPORTED_IN_ENV = ErrorCode(_("当前环境不支持配置 txt 校验文件"))
    SYNC_TXT_FILE_FAILED = ErrorCode(_("txt 校验文件访问集群失败，请稍候重试"))
    TXT_FILE_HOST_NOT_READY = ErrorCode(_("该域名尚未在集群中生效，请稍候重试"))

    ERROR_UPDATING_PROC_SERVICE = ErrorCode("无法更新进程服务")
    ERROR_UPDATING_PROC_INGRESS = ErrorCode("无法更新主入口")

    # Credentials
    CREATE_CREDENTIALS_FAILED = ErrorCode("Failed to create credentials")

    # Manifest
    IMPORT_MANIFEST_FAILED = ErrorCode(_("导入应用模型失败"))

    # 应用集群
    CANNOT_CREATE_CLUSTER = ErrorCode(_("无法创建应用集群"))
    CANNOT_UPDATE_CLUSTER = ErrorCode(_("无法更新应用集群"))
    CANNOT_DELETE_CLUSTER = ErrorCode(_("无法删除应用集群"))
    # 集群组件
    CANNOT_UPSERT_CLUSTER_COMPONENT = ErrorCode(_("无法更新集群组件"))
    CANNOT_GET_CLUSTER_STATUS = ErrorCode(_("无法获取集群状态"))
    # 集群 e2b 沙箱配置
    CANNOT_DELETE_CLUSTER_E2B_CONFIG = ErrorCode(_("无法删除集群 e2b 沙箱配置"))

    # dev sandbox
    DEV_SANDBOX_CREATE_FAILED = ErrorCode(_("创建开发沙箱失败"))
    DEV_SANDBOX_ALREADY_EXISTS = ErrorCode(_("开发沙箱已存在"), status_code=409)
    DEV_SANDBOX_NOT_FOUND = ErrorCode(_("指定的开发沙箱不存在"), status_code=404)
    DEV_SANDBOX_COUNT_OVER_LIMIT = ErrorCode(_("开发沙箱总数量超过上限"))
    DEV_SANDBOX_API_ERROR = ErrorCode(_("开发沙箱 API 请求异常"))

    # Agent sandbox
    AGENT_SANDBOX_CREATE_FAILED = ErrorCode(_("创建 Agent 沙箱失败"))
    AGENT_SANDBOX_ALREADY_EXISTS = ErrorCode(_("Agent 沙箱已存在"), status_code=409)
    AGENT_SANDBOX_DELETE_FAILED = ErrorCode(_("删除 Agent 沙箱失败"))
    AGENT_SANDBOX_FILE_OPERATION_FAILED = ErrorCode(_("Agent 沙箱文件操作失败"))
    AGENT_SANDBOX_PROCESS_OPERATION_FAILED = ErrorCode(_("Agent 沙箱进程操作失败"))
    AGENT_SANDBOX_PROCESS_EXEC_TIMEOUT = ErrorCode(_("Agent 沙箱进程执行超时"), status_code=408)
    AGENT_SANDBOX_SERVICE_NOT_READY = ErrorCode(_("Agent 沙箱服务未就绪"), status_code=502)
    AGENT_SANDBOX_DAEMON_API_ERROR = ErrorCode(_("Agent 沙箱守护进程 API 异常"), status_code=500)
    AGENT_SANDBOX_IMAGE_VALIDATE_FAILED = ErrorCode(_("Agent 沙箱快照镜像验证失败"), status_code=400)
    AGENT_SANDBOX_ACTIVE_COUNT_LIMIT_EXCEEDED = ErrorCode(
        _("存活的 Agent 沙箱数量已达应用上限（{limit}），请先删除不再使用的沙箱"), status_code=400
    )
    AGENT_SANDBOX_RESOURCE_LIMIT_EXCEEDED = ErrorCode(
        _("申请的 Agent 沙箱资源超出应用上限（CPU {cpu} 核，内存 {memory} GB）"), status_code=400
    )
    AGENT_SANDBOX_NOT_RUNNING = ErrorCode(_("Agent 沙箱未在运行中"), status_code=409)
    AGENT_SANDBOX_WEB_CONSOLE_FAILED = ErrorCode(_("创建 Agent 沙箱 WebConsole 会话失败"))

    # Agent sandbox volume file (persistence)
    AGENT_SANDBOX_FILE_NOT_FOUND = ErrorCode(_("Agent 沙箱文件不存在"), status_code=404)
    AGENT_SANDBOX_FILE_TOO_LARGE = ErrorCode(_("Agent 沙箱文件过大"), status_code=413)
    AGENT_SANDBOX_FILE_NOT_PREVIEWABLE = ErrorCode(_("Agent 沙箱文件不可预览"), status_code=415)
    AGENT_SANDBOX_ARCHIVE_FAILED = ErrorCode(_("Agent 沙箱文件归档失败"))

    # Agent sandbox volume
    AGENT_SANDBOX_VOLUME_NOT_FOUND = ErrorCode(_("Volume 不存在"), status_code=404)
    AGENT_SANDBOX_VOLUME_ALREADY_EXISTS = ErrorCode(_("Volume 已存在"), status_code=409)
    AGENT_SANDBOX_VOLUME_CREATE_FAILED = ErrorCode(_("Volume 创建失败"))
    AGENT_SANDBOX_VOLUME_DELETE_FAILED = ErrorCode(_("Volume 删除失败"), status_code=500)
    AGENT_SANDBOX_VOLUME_IN_USE = ErrorCode(_("Volume 仍被沙箱挂载，无法删除"), status_code=409)
    AGENT_SANDBOX_VOLUME_SHARE_LIMIT_EXCEEDED = ErrorCode(_("Volume 授权应用数量已达上限"), status_code=400)

    # Agent sandbox e2b compatibility
    AGENT_SANDBOX_E2B_API_KEY_QUOTA_EXCEEDED = ErrorCode(
        _("e2b API Key 数量已达上限，请先吊销不再使用的 Key"), status_code=400
    )
    AGENT_SANDBOX_E2B_API_KEY_CREATE_FAILED = ErrorCode(_("e2b API Key 签发失败"))
    AGENT_SANDBOX_E2B_NO_AVAILABLE_CLUSTER = ErrorCode(_("暂无可用的 e2b 沙箱集群"), status_code=503)
    AGENT_SANDBOX_E2B_SANDBOX_NOT_FOUND = ErrorCode(_("e2b 沙箱不存在"), status_code=404)
    AGENT_SANDBOX_E2B_SERVICE_UNAVAILABLE = ErrorCode(_("e2b 沙箱服务暂不可用，请稍后重试"), status_code=503)
    AGENT_SANDBOX_E2B_TEMPLATE_NOT_FOUND = ErrorCode(_("e2b 沙箱模板不存在"), status_code=404)
    AGENT_SANDBOX_E2B_TEMPLATE_ALREADY_EXISTS = ErrorCode(_("模板标识已被占用，请更换"), status_code=409)
    AGENT_SANDBOX_E2B_TEMPLATE_ID_TOO_LONG = ErrorCode(
        _("模板标识过长，当前应用最多 {max_length} 个字符"), status_code=400
    )
    AGENT_SANDBOX_E2B_APP_CODE_TOO_LONG = ErrorCode(_("应用 ID 过长，无法创建自定义模板"), status_code=400)
    AGENT_SANDBOX_E2B_TEMPLATE_QUOTA_EXCEEDED = ErrorCode(
        _("自定义模板数量已达上限，请先删除不再使用的模板"), status_code=400
    )
    AGENT_SANDBOX_E2B_TEMPLATE_IN_USE = ErrorCode(
        _("模板下还有未销毁的沙箱，删除模板会连带销毁它们，请先销毁沙箱"), status_code=409
    )

    CANNOT_CREATE_RESERVED_PREFIX_AUTH_CODE = ErrorCode(_("生成保留前缀授权码失败"))
    CANNOT_DELETE_USED_RESERVED_PREFIX_AUTH_CODE = ErrorCode(_("已使用的保留前缀授权码不能被删除"))

    def dump(self, fh=None):
        """A function to dump ErrorCodes as markdown table."""
        attrs = [attr for attr in dir(self) if attr.isupper()]
        table = {}
        for attr in attrs:
            code = getattr(self, attr)
            if code.code_num == -1:
                continue
            table[code.code_num] = code.message

        print(_("| 错误码 | 描述 |"), file=fh)
        print("| - | - |", file=fh)
        for code_num, message in sorted(table.items()):
            print(f"| {code_num} | {message} |", file=fh)


error_codes = ErrorCodes()
