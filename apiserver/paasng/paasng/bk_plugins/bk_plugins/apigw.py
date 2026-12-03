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

"""API Gateway related functionalities"""

import logging
from typing import Collection, Dict, List, Optional, Tuple

from bkapi.bk_apigateway.client import Client
from bkapi_client_core.exceptions import BKAPIError, RequestException
from django.conf import settings
from typing_extensions import Protocol

from paasng.accessories.cloudapi_v2.apigateway.clients import ApiGatewayClient
from paasng.accessories.cloudapi_v2.apigateway.exceptions import ApiGatewayServiceError
from paasng.core.tenant.constants import API_HERDER_TENANT_ID
from paasng.infras.oauth2.utils import get_oauth2_client_secret
from paasng.platform.applications.models import Application

from .exceptions import PluginApiGatewayServiceError
from .models import BkPluginDistributor

logger = logging.getLogger(__name__)


def safe_sync_apigw(plugin_app: Application):
    """Sync a plugin's API Gateway resource, ignore errors"""
    try:
        gw_service = PluginDefaultAPIGateway(plugin_app)
        id_ = gw_service.sync()
    except PluginApiGatewayServiceError:
        logger.exception('Unable to sync API Gateway resource for "%s"', plugin_app)
    else:
        # Authorisation of pre_distributors after creation of gateway
        if pre_distributors := plugin_app.bk_plugin_profile.pre_distributors:
            for distributor in pre_distributors:
                try:
                    logger.info("Granting permissions on distributer: %s, plugin: %s", distributor, plugin_app)
                    gw_service.grant(distributor)
                except PluginApiGatewayServiceError:
                    logger.exception("grant permissions error on %s", distributor)

        # After marking a gateway as synchronised, gateway creation and pre-authorisation will no longer be performed
        plugin_app.bk_plugin_profile.mark_synced(id_, gw_service.gw_name)


def safe_sync_apigw_maintainers(plugin_app: Application):
    """全量刷新插件网关的维护者名单，忽略错误

    与 safe_sync_apigw 不同：本函数仅用于成员变更后刷新 maintainers，不做建网关、
    预设 distributor 授权与 mark_synced。仅当网关已创建（is_synced 为真）时才调用 sync()
    全量覆盖 maintainers；网关未创建则直接跳过，不主动建网关。
    """
    profile = plugin_app.bk_plugin_profile
    # 网关尚未创建（未首次部署）时跳过，不主动建网关
    if not profile.is_synced:
        logger.info("Gateway for %s is not synced yet, skip refreshing maintainers.", plugin_app.code)
        return

    try:
        PluginDefaultAPIGateway(plugin_app).sync()
    except PluginApiGatewayServiceError:
        logger.exception('Unable to refresh API Gateway maintainers for "%s"', plugin_app.code)


def safe_remove_apigw_maintainers(plugin_app: Application, usernames: Collection[str]):
    """成员减少后, 从插件网关的维护者名单中移除这些成员, 忽略错误

    网关的 sync 更新分支只对 maintainers 做并集, 无法通过 sync 完成 "移除",
    因此成员减少的场景必须显式调用网关的删除接口.

    网关维护人名单的唯一口径是 Application.get_developers(), 因此仍在该名单内的人
    (例如更换角色, 或本来兼任开发者) 继续保留, 不做移除.

    :param usernames: 本次被移除了部分角色的用户
    """
    profile = plugin_app.bk_plugin_profile
    # 网关尚未创建时无需删除, 首次 sync 只会写入当时的名单
    if not profile.is_synced:
        logger.info("Gateway for %s is not synced yet, skip removing maintainers.", plugin_app.code)
        return

    maintainers = set(plugin_app.get_developers())
    to_remove = [username for username in usernames if username not in maintainers]
    if not to_remove:
        return

    try:
        deleted = ApiGatewayClient(tenant_id=plugin_app.tenant_id).delete_gateway_maintainers(
            gateway_name=profile.api_gw_name,
            maintainers=to_remove,
        )
    except ApiGatewayServiceError:
        # 兼容未升级的网关 (接口不存在时返回 404), 记录日志后放弃, 不阻塞成员变更主流程
        logger.exception('Unable to remove API Gateway maintainers %s for "%s"', to_remove, plugin_app.code)
        return

    logger.info("Removed API Gateway maintainers %s of %s", deleted, plugin_app.code)


def safe_update_gateway_status(plugin_app: Application, enabled: bool):
    """update a plugin's API Gateway status, ignore errors"""
    try:
        gw_service = PluginDefaultAPIGateway(plugin_app)
        gw_service.update_gateway_status(enabled)
    except PluginApiGatewayServiceError:
        logger.exception("Unable to update gateway status to %s for '%s'", enabled, plugin_app)


def set_distributors(plugin_app: Application, distributors: Collection[BkPluginDistributor]):
    """Set a plugin's distributors, this operation will update the related API Gateway permissions

    :raises: RuntimeError when operation fail to proceed
    """
    # Grant permissions: Check if plugin has related API Gateway resource first
    profile = plugin_app.bk_plugin_profile

    # Sync API Gateway resource on demand
    if not profile.is_synced:
        logger.info("Syncing api-gw resource for %s, triggered by setting distributor.", plugin_app)
        safe_sync_apigw(plugin_app)

    if not profile.api_gw_id:
        logger.error(
            'Unable to set distributor for "%s", no related API Gateway resource can be found', plugin_app.code
        )
        raise RuntimeError("no related API Gateway resource")

    old_distributors = set(plugin_app.distributors.all())
    distributors_set = set(distributors)
    to_added, to_removed = distributors_set - old_distributors, old_distributors - distributors_set

    # Perform grant, handle added distributors
    gw_service = PluginDefaultAPIGateway(plugin_app)
    for distributor in to_added:
        try:
            logger.info("Granting permissions on distributer: %s, plugin: %s", distributor, plugin_app)
            gw_service.grant(distributor)
        except PluginApiGatewayServiceError as e:
            raise RuntimeError(f"grant permissions error on {distributor}, detail: {e}")

    # Perform revoke, handle removed distributors
    for distributor in to_removed:
        try:
            logger.info("Revoking permissions on distributer: %s, plugin: %s", distributor, plugin_app)
            gw_service.revoke(distributor)
        except PluginApiGatewayServiceError as e:
            raise RuntimeError(f"revoke permissions error on {distributor}, detail: {e}")

    # Modify records in database only when all previous actions finished
    plugin_app.distributors.set(distributors)


def set_distributors_atomically(plugin_app: Application, distributors: Collection[BkPluginDistributor]):
    """Set a plugin's distributors, this operation will update the related API Gateway permissions

    Unlike `set_distributors` (fail-fast on error), gateway changes are
    compensated on failure here, because gateway calls cannot join the
    caller's DB transaction.

    :raises: RuntimeError when operation fail to proceed
    """
    # Grant permissions: Check if plugin has related API Gateway resource first
    profile = plugin_app.bk_plugin_profile
    if not profile.is_synced:
        logger.info("Syncing api-gw resource for %s, triggered by setting distributor.", plugin_app)
        safe_sync_apigw(plugin_app)

    # Sync API Gateway resource on demand
    if not profile.api_gw_id:
        logger.error(
            'Unable to set distributor for "%s", no related API Gateway resource can be found', plugin_app.code
        )
        raise RuntimeError("no related API Gateway resource")

    old_distributors = set(plugin_app.distributors.all())
    distributors_set = set(distributors)
    to_added, to_removed = distributors_set - old_distributors, old_distributors - distributors_set

    # Perform grant, handle added distributors
    gw_service = PluginDefaultAPIGateway(plugin_app)
    granted: List[BkPluginDistributor] = []
    revoked: List[BkPluginDistributor] = []
    try:
        for distributor in to_added:
            logger.info("Granting permissions on distributer: %s, plugin: %s", distributor, plugin_app)
            gw_service.grant(distributor)
            granted.append(distributor)

        for distributor in to_removed:
            logger.info("Revoking permissions on distributer: %s, plugin: %s", distributor, plugin_app)
            gw_service.revoke(distributor)
            revoked.append(distributor)
    except PluginApiGatewayServiceError as e:
        logger.exception("Unable to set distributors for %s, compensating gateway operations", plugin_app)
        _compensate_gateway_changes(gw_service, granted, revoked)
        raise RuntimeError(f"set distributors error on {plugin_app.code}, detail: {e}")

    # Modify records in database only when all previous actions finished
    plugin_app.distributors.set(distributors)


def _compensate_gateway_changes(
    gw_service: "PluginDefaultAPIGateway",
    granted: List[BkPluginDistributor],
    revoked: List[BkPluginDistributor],
):
    """Revert executed gateway changes; only gateway side, DB is rolled back by the caller."""
    for distributor in granted:
        try:
            gw_service.revoke(distributor)
        except PluginApiGatewayServiceError:
            logger.exception(
                "Compensation failed: unable to revoke distributor %s, gateway permission may be inconsistent",
                distributor.code_name,
            )
    for distributor in revoked:
        try:
            gw_service.grant(distributor)
        except PluginApiGatewayServiceError:
            logger.exception(
                "Compensation failed: unable to re-grant distributor %s, gateway permission may be inconsistent",
                distributor.code_name,
            )


def _handle_distributor_operation(
    plugin_app: Application,
    distributor: BkPluginDistributor,
    operation: str,
):
    """插件使用方授权/取消授权操作

    :param plugin_app: 插件应用
    :param distributor: 插件使用方
    :param operation: 操作类型（grant/revoke）
    :raises: RuntimeError
    """
    profile = plugin_app.bk_plugin_profile

    # 需确保已经在 API 网关中创建网关，才能进行授权相关操作
    if not profile.is_synced:
        logger.info("Syncing api-gw resource for %s, triggered by %s operation.", plugin_app.code, operation)
        safe_sync_apigw(plugin_app)

    if not profile.api_gw_id:
        logger.error(
            'Unable to set distributor for "%s", no related API Gateway resource can be found', plugin_app.code
        )
        raise RuntimeError("no related API Gateway resource")

    gw_service = PluginDefaultAPIGateway(plugin_app)
    try:
        logger.info("%sing permissions on distributor: %s, plugin: %s", operation, distributor, plugin_app.code)
        # 调用 API 网关接口实现授权、取消授权
        getattr(gw_service, operation)(distributor)

    except PluginApiGatewayServiceError as e:
        logger.exception("%sing permissions on distributor: %s, plugin: %s", operation, distributor, plugin_app.code)
        raise RuntimeError(
            f"{operation} permissions error on {distributor} for plugin({plugin_app.code}), detail: {e}"
        )


def grant_distributor(plugin_app: Application, distributor: BkPluginDistributor):
    """给单个插件使用方授权

    :param plugin_app: 插件应用
    :param distributor: 插件使用方
    :raises: RuntimeError
    """
    if distributor in plugin_app.distributors.all():
        logger.info("Distributor %s already has permissions on plugin %s, skip grant", distributor, plugin_app.code)
        return

    _handle_distributor_operation(plugin_app, distributor, "grant")
    # 更新数据库记录
    plugin_app.distributors.add(distributor)


def revoke_distributor(plugin_app: Application, distributor: BkPluginDistributor):
    """取消单个插件使用方的 API 网关权限

    :param plugin_app: 插件应用
    :param distributor: 插件使用方
    :raises: RuntimeError
    """
    if distributor not in plugin_app.distributors.all():
        logger.info("Distributor %s does not have permissions on plugin %s, skip revoke", distributor, plugin_app.code)
        return

    _handle_distributor_operation(plugin_app, distributor, "revoke")
    # 更新数据库记录
    plugin_app.distributors.remove(distributor)


class PluginApiGWClient(Protocol):
    """Describes protocols of calling API Gateway management service"""

    def sync_api(self, *args, **kwargs) -> Dict: ...

    def grant_permissions(self, *args, **kwargs) -> Dict: ...

    def revoke_permissions(self, *args, **kwargs) -> Dict: ...

    def update_gateway_status(self, *args, **kwargs) -> Dict: ...


class PluginDefaultAPIGateway:
    """Manage the default BK API Gateway resource for a Plugin object, actions include
    "sync(create) gateway", "grant or revoke permissions of some plugin distributors" etc.

    :param plugin_app: the application object of plugin
    :param client: client object for calling API Gateway's management APIs, if not given, will
        generate a default one.
    """

    description_tmp = "This gateway is related with blueking plugin: {plugin_code}, do not modify."
    grant_dimension = "api"

    def __init__(self, plugin_app: Application, client: Optional[PluginApiGWClient] = None):
        self.plugin_app = plugin_app
        self.client = client or self._make_api_client()
        self._user_auth_type = getattr(settings, "BK_PLUGIN_APIGW_SERVICE_USER_AUTH_TYPE", "default")
        self.set_gw_name()

    def set_gw_name(self):
        """Set the name of API Gateway resource, it will be used for later processing"""
        profile = self.plugin_app.bk_plugin_profile
        # When name is absent in plugin profile, generate a new name
        # WARN: The default value for gateway name should not exceeds 20 characters long.
        # WARN: BlueKing official product gateways use the prefix bk- and need to be distinguished from them.
        self.gw_name = profile.api_gw_name or f"bp-{self.plugin_app.code}"

    def sync(self) -> int:
        """Sync API gateway resource, if the gateway resource doesn't exist yet, create it.

        :returns: id of gateway resource
        :raise: PluginApiGatewayServiceError when unable to sync
        """
        # "bk_username" or "accessToken" is not required for calling "sync_api". When the API call was
        # succeeded, a new API Gateway will be created and it will be bound with given "bk_app_code".
        # If you want to make any further modifications to the API Gateway, the identical "bk_app_code"
        # must be provided.
        description = self.description_tmp.format(plugin_code=self.plugin_app.code)
        try:
            ret = self.client.sync_api(
                path_params={"api_name": self.gw_name},
                data={
                    "name": self.gw_name,
                    "description": description,
                    "maintainers": self._get_maintainers(),
                    "user_auth_type": self._user_auth_type,
                    # Make it public and available by setting "status" and "is_public"
                    "status": 1,
                    "is_public": True,
                },
            )
        except (RequestException, BKAPIError) as e:
            raise PluginApiGatewayServiceError(f"sync gateway resource error, detail: {e}")
        return ret["data"]["id"]

    def grant(self, distributor: BkPluginDistributor):
        """Grant permissions on given distributor

        :raise: PluginApiGatewayServiceError when unable to grant permissions
        """
        try:
            self.client.grant_permissions(
                path_params={"api_name": self.gw_name},
                data={"target_app_code": distributor.bk_app_code, "grant_dimension": self.grant_dimension},
            )
        except (RequestException, BKAPIError) as e:
            raise PluginApiGatewayServiceError(f"grant permissions error, detail: {e}")

    def revoke(self, distributor: BkPluginDistributor):
        """Revoke permissions on given distributor

        :raise: PluginApiGatewayServiceError when unable to revoke permissions
        """
        try:
            self.client.revoke_permissions(
                path_params={"api_name": self.gw_name},
                # INFO: "revoke" supports plural form: "target_app_codes" while "grant" only allows a single
                # "target_app_code"
                data={"target_app_codes": [distributor.bk_app_code], "grant_dimension": self.grant_dimension},
            )
        except (RequestException, BKAPIError) as e:
            raise PluginApiGatewayServiceError(f"revoke permissions error, detail: {e}")

    def update_gateway_status(self, enabled: bool):
        """Update gateway status to enabled or not

        :raise: PluginApiGatewayServiceError when unable to update gateway status
        """
        try:
            self.client.update_gateway_status(
                path_params={"api_name": self.gw_name}, data={"status": 1 if enabled else 0}
            )
        except (RequestException, BKAPIError) as e:
            raise PluginApiGatewayServiceError(f"update gateway status error, detail: {e}")

    def _get_maintainers(self) -> List[str]:
        """Get plugin's maintainer list"""
        return self.plugin_app.get_developers()

    def _make_api_client(self) -> PluginApiGWClient:
        """Make a client object for requesting"""
        client = Client(endpoint=settings.BK_API_URL_TMPL, stage=settings.BK_PLUGIN_APIGW_SERVICE_STAGE)
        bk_app_code, bk_app_secret = self._get_credentials()
        client.update_bkapi_authorization(bk_app_code=bk_app_code, bk_app_secret=bk_app_secret)
        # API 网关的请求头中都需要添加 租户 ID
        client.update_headers(
            {
                API_HERDER_TENANT_ID: self.plugin_app.tenant_id,
            }
        )
        return client.api

    def _get_credentials(self) -> Tuple[str, str]:
        """Get the application's (code, secret) pair"""
        secret = get_oauth2_client_secret(self.plugin_app.code)
        return self.plugin_app.code, secret
