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

"""Handlers triggered by Django signals(events)"""

import logging

from django.dispatch import receiver

from paasng.platform.applications.models import Application, ModuleEnvironment
from paasng.platform.applications.signals import (
    application_member_updated,
    module_environment_offline_success,
    post_create_application,
)
from paasng.platform.engine.constants import AppEnvName
from paasng.platform.engine.models import Deployment, OfflineOperation
from paasng.platform.engine.signals import pre_appenv_deploy, pre_appenv_offline

from .apigw import get_profile_or_none, safe_sync_apigw, safe_update_gateway_status
from .models import BkPluginProfile, is_bk_plugin
from .tasks import remove_plugin_apigw_maintainers, sync_plugin_apigw_maintainers

logger = logging.getLogger(__name__)


@receiver(post_create_application)
def on_plugin_app_created(sender, application: Application, **kwargs):
    """Do extra jobs after a plugin was created"""
    if not is_bk_plugin(application):
        logger.debug('Initializing plugin: "%s" is not plugin type, will not proceed.', application)
        return

    profile, _ = BkPluginProfile.objects.get_or_create_by_application(application)  # Create profile object

    # 创建插件时，将预设插件使用方信息存储到 DB 中
    if distributor_codes := kwargs.get("extra_fields", {}).get("distributor_codes"):
        profile.pre_distributor_codes = distributor_codes
        profile.save()


@receiver(pre_appenv_deploy)
def on_pre_deployment(sender, deployment: Deployment, **kwargs):
    """Sync plugin's API-Gateway resource when application was deployed"""
    application = deployment.app_environment.module.application
    if not is_bk_plugin(application):
        logger.debug('Syncing plugin\'s api-gw resource: "%s" is not plugin type, will not proceed.', application)
        return

    profile = get_profile_or_none(application)
    if profile is None:
        return

    if not profile.is_synced:
        logger.info("Syncing api-gw resource for %s, triggered by deployment.", application)
        safe_sync_apigw(application)
        return

    # 网关已同步过时, 部署开始时将其重新启用, 保证下架停用后再次部署可以恢复入口
    logger.info("Enabling api-gw resource for %s, triggered by deployment.", application)
    safe_update_gateway_status(application, enabled=True)


@receiver(pre_appenv_offline)
def on_pre_offline(sender, env: ModuleEnvironment, **kwargs):
    """Disable plugin's API-Gateway resource when application's prod env was archived"""
    application = env.application
    if not is_bk_plugin(application):
        logger.debug('Disabling plugin\'s api-gw resource: "%s" is not plugin type, will not proceed.', application)
        return

    # 仅正式环境下架才停用网关, 预发布等其他环境不影响网关状态
    if not env.is_production():
        return

    # 应用还有其他仍在运行的正式环境时, 停用网关会影响其他模块的线上流量
    other_prod_envs = application.envs.filter(environment=AppEnvName.PROD.value).exclude(pk=env.pk)
    if any(other_env.is_running() for other_env in other_prod_envs):
        logger.info(
            "Application %s still has other running prod environments, skip disabling api-gw resource.",
            application.code,
        )
        return

    logger.info("Disabling api-gw resource for %s, triggered by offline.", application)
    safe_update_gateway_status(application, enabled=False)


@receiver(module_environment_offline_success)
def on_offline_succeeded(sender, offline_instance: OfflineOperation, **kwargs):
    """Disable plugin's API-Gateway resource after a prod env was archived successfully.

    This is a re-check after the archive succeeds: when multiple prod envs are archived concurrently,
    the pre-offline handler may skip disabling the gateway because the other env is still running.
    Calling the status API again is safe because it is idempotent.
    """
    if not offline_instance.has_succeeded():
        return

    env = offline_instance.app_environment
    application = env.application
    if not is_bk_plugin(application):
        logger.debug('Disabling plugin\'s api-gw resource: "%s" is not plugin type, will not proceed.', application)
        return

    # 仅正式环境下架成功才触发停用网关
    if not env.is_production():
        return

    # 应用还有其他仍在运行的正式环境时, 停用网关会影响其他模块的线上流量
    other_prod_envs = application.envs.filter(environment=AppEnvName.PROD.value).exclude(pk=env.pk)
    if any(other_env.is_running() for other_env in other_prod_envs):
        logger.info(
            "Application %s still has other running prod environments, skip disabling api-gw resource.",
            application.code,
        )
        return

    logger.info("Disabling api-gw resource for %s, triggered by offline success.", application)
    safe_update_gateway_status(application, enabled=False)


@receiver(application_member_updated)
def on_plugin_member_updated(sender, application: Application, **kwargs):
    """插件应用成员变更后，异步刷新其 API 网关维护者名单"""
    if not is_bk_plugin(application):
        logger.debug('Syncing apigw maintainers: "%s" is not plugin type, will not proceed.', application)
        return

    # 异步全量覆盖同步，不阻塞成员变更主流程
    sync_plugin_apigw_maintainers.delay(application.code)

    # 网关 sync 只对 maintainers 做并集, 成员减少时无法移除, 需额外调用删除接口.
    # 仅成员减少的调用方会传入该参数, 新增成员无需处理.
    if removed_usernames := kwargs.get("removed_usernames"):
        remove_plugin_apigw_maintainers.delay(application.code, removed_usernames)
