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
from collections import defaultdict
from dataclasses import dataclass
from typing import Optional

from django.conf import settings
from django.db import transaction

from paas_wl.bk_app.cnative.specs.models import AppModelDeploy
from paas_wl.bk_app.processes.processes import ProcessManager
from paasng.accessories.publish.entrance.exposer import env_is_deployed, get_exposed_url
from paasng.accessories.publish.market.constant import ProductSourceUrlType
from paasng.accessories.publish.market.models import MarketConfig
from paasng.core.tenant.constants import AppTenantMode
from paasng.core.tenant.user import DEFAULT_TENANT_ID
from paasng.core.tenant.utils import AppTenantInfo
from paasng.infras.oauth2.exceptions import BkOauthClientCodeConflictError
from paasng.infras.oauth2.utils import create_oauth2_client
from paasng.platform.applications.constants import AppEnvironment, ApplicationType, DeployPolicy
from paasng.platform.applications.models import Application, ModuleEnvironment
from paasng.platform.applications.permissions import ensure_can_create_cloud_native_app
from paasng.platform.applications.signals import post_create_application
from paasng.platform.applications.specs import AppSpecs
from paasng.platform.engine.models.deployment import Deployment
from paasng.platform.modules.constants import ModuleName, SourceOrigin
from paasng.platform.modules.models import Module
from paasng.utils.error_codes import error_codes

logger = logging.getLogger(__name__)


def create_default_module(
    application: Application,
    language: str = "",
    source_init_template: str = "",
    source_origin: SourceOrigin = SourceOrigin.AUTHORIZED_VCS,
) -> Module:
    """Create the default module for application

    :param language: programming language of source init template
    :param source_init_template: source init template name, when it's empty, all source template related steps will be
        skipped.
    :param source_origin: The origin of module's source code
    """
    language = language or application.language
    module = Module.objects.create(
        application=application,
        name=ModuleName.DEFAULT.value,
        is_default=True,
        region=application.region,
        owner=application.owner,
        creator=application.creator,
        # Extra fields
        source_origin=source_origin.value,
        language=language,
        source_init_template=source_init_template,
        tenant_id=application.tenant_id,
    )
    return module


def create_application(
    code: str,
    name: str,
    name_en: str,
    app_type: str,
    operator: str,
    is_plugin_app: bool,
    is_ai_agent_app: bool = False,
    deploy_policy: str = DeployPolicy.DEFAULT.value,
    app_tenant_info: AppTenantInfo | None = None,
):
    """创建 Application 模型"""
    if ApplicationType(app_type) == ApplicationType.CLOUD_NATIVE:
        ensure_can_create_cloud_native_app(operator)

    if not app_tenant_info:
        app_tenant_info = AppTenantInfo(
            app_tenant_mode=AppTenantMode.GLOBAL, app_tenant_id="", tenant_id=DEFAULT_TENANT_ID
        )

    # TODO: region 参数已废弃, 未来版本将删除, 现在的应用创建流程中, 只会使用默认的 region
    default_region = settings.DEFAULT_REGION_NAME
    application = Application.objects.create(
        type=app_type,
        owner=operator,
        creator=operator,
        region=default_region,
        code=code,
        name=name,
        name_en=name_en,
        is_plugin_app=is_plugin_app,
        is_ai_agent_app=is_ai_agent_app,
        deploy_policy=deploy_policy,
        app_tenant_mode=app_tenant_info.app_tenant_mode.value,
        app_tenant_id=app_tenant_info.app_tenant_id,
        tenant_id=app_tenant_info.tenant_id,
    )
    try:
        create_oauth2_client(application.code, application.app_tenant_mode, application.app_tenant_id)
    except BkOauthClientCodeConflictError:
        logger.warning(f"OAuth2 client code conflict for application {application.code}")
        raise error_codes.CANNOT_CREATE_APP_BKAUTH_CONFLICT.f(code=application.code)

    return application


def create_market_config(
    application: Application,
    source_url_type: ProductSourceUrlType,
    source_tp_url: Optional[str] = None,
    prefer_https: bool = False,
) -> MarketConfig:
    """创建市场模型"""
    app_specs = AppSpecs(application)
    # Create market related data after application created, to avoid market related data be covered
    confirm_required_when_publish = app_specs.confirm_required_when_publish
    return MarketConfig.objects.create(
        application=application,
        # 即使启用应用市场服务, 但新创建App时, 应用推广信息未填写, 因此设置为 False, 后续由开发者在应用推广页面重新打开
        enabled=False,
        # 当 auto_enable_when_deploy 为 True 时, 部署后即自动上架到市场; 否则就不会
        auto_enable_when_deploy=not confirm_required_when_publish,
        source_module=application.get_default_module(),
        source_url_type=source_url_type.value,
        source_tp_url=source_tp_url or "",
        prefer_https=prefer_https,
    )


@transaction.atomic
def create_third_app(
    code: str,
    name: str,
    name_en: str,
    operator: str,
    app_tenant_info: Optional[AppTenantInfo] = None,
    market_params: Optional[dict] = None,
    is_ai_agent_app: bool = False,
) -> Application:
    """创建第三方（外链）应用, 支持创建特殊的 AI Agent 第三方（外链）应用"""
    if market_params is None:
        market_params = {}

    application = create_application(
        code=code,
        name=name,
        name_en=name_en,
        app_type=ApplicationType.ENGINELESS_APP.value,
        operator=operator,
        is_plugin_app=False,
        is_ai_agent_app=is_ai_agent_app,
        app_tenant_info=app_tenant_info,
    )
    create_default_module(application)

    post_create_application.send(sender=create_third_app, application=application)

    create_market_config(
        application=application,
        # 外链应用, 基于第三方访问地址进行访问
        source_url_type=ProductSourceUrlType.THIRD_PARTY,
        source_tp_url=market_params.get("source_tp_url", ""),
    )
    return application


def get_app_overview(application: Application) -> dict:
    """普通应用、云原生应用的概览信息
    包含：每个模块下各个环境的访问地址和进程信息

    :returns: 示例 {
            'module_name': {
                'is_default': True,
                'envs': {
                    'stag': {
                        "is_deployed": True, # 是否部署
                        "exposed_link": {
                            "url": "http://apps.example.com/appid--stag/"
                        },
                        "processes": [
                            {
                                "web": {
                                    "name": "web",
                                    "target_replicas": 5, # 进程数
                                }
                            },
                        ]
                        "deployment": {
                            "operator": "admin",
                            "deploy_time": "2023-03-14 16:15:19"
                        }
                    },
                    'prod': {
                        "is_deployed": False, # 未部署，则不需要展示该模块的访问地址等信息
                        ....
                    }
                }
            }
        }
    """
    data = {}
    # 查询所有的模块
    modules = application.modules.all().order_by("-is_default", "-created")
    for module in modules:
        module_info = {"is_default": module.is_default, "envs": {}}
        # 查看模块下每个环境的访问地址和进程信息
        for env in AppEnvironment.get_values():
            module_env = module.get_envs(environment=env)
            # 检查当前环境是否已部署
            is_deployed = env_is_deployed(module_env)
            exposed_link = get_exposed_url(module_env)

            # 进程信息
            _specs = ProcessManager(module_env).list_processes_specs()
            specs = [{spec["name"]: spec} for spec in _specs]

            latest_dp = None
            if is_deployed:
                latest_dp = get_latest_deployment_basic_info(application, module_env)

            module_info["envs"][env] = {
                "is_deployed": is_deployed,
                "exposed_link": {"url": exposed_link.address if exposed_link else None},
                "processes": specs,
                "deployment": latest_dp,
            }

        data[module.name] = module_info
    return data


def get_latest_deployment_basic_info(application: Application, env: ModuleEnvironment) -> Optional[dict]:
    """获取应用的最近部署信息"""
    if application.type == ApplicationType.CLOUD_NATIVE.value:
        try:
            latest_dp = AppModelDeploy.objects.filter_by_env(env).latest("created")
        except AppModelDeploy.DoesNotExist:
            return None
    else:
        try:
            latest_dp = Deployment.objects.filter_by_env(env=env).latest_succeeded()
        except Deployment.DoesNotExist:
            return None

    # AppModelDeploy 和 Deployment 表中基本信息内容（operator、created）字段定义一致
    return {
        "operator": latest_dp.operator.username,
        "deploy_time": latest_dp.created.isoformat(sep=" ", timespec="seconds"),
    }


@dataclass
class ResQuotasAggregation:
    app: Application

    def get_resource_quotas(self) -> dict:
        quotas: dict = {"prod": defaultdict(int), "stag": defaultdict(int)}
        for app_env in self.app.get_app_envs():
            processes_specs = ProcessManager(app_env).list_processes_specs()

            for _specs in processes_specs:
                quotas[app_env.environment]["memory_total"] += (
                    _specs["resource_limit_quota"]["memory"] * _specs["target_replicas"]
                )
                quotas[app_env.environment]["cpu_total"] += (
                    _specs["resource_limit_quota"]["cpu"] * _specs["target_replicas"]
                )

        # cpu 的单位从默认的 m 转为 核
        cpu = sum([v["cpu_total"] for v in quotas.values()]) // 1000
        # 内存的单位从默认的 Mi 转为 G
        memory = sum([v["memory_total"] for v in quotas.values()]) // 1024
        return {"cpu": cpu, "memory": memory}
