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

"""为项目开通、释放增强服务的预览实例，并查询预览 / 正式环境的连接信息。

预览实例是开发者中心的独立增强服务实例，建在为 AppSpark 配置的方案上，不挂在任何应用下；本服务只记
哪个项目的哪种服务用哪个实例。正式实例在发布部署后由开发者中心分配。连接信息含密码，只透传给调用方，
不落库也不进日志。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from http import HTTPStatus
from typing import TYPE_CHECKING

import attrs
import httpx2
from asgiref.sync import sync_to_async

from app_spark_api.addons.constants import AddonKind, PreviewStatus
from app_spark_api.addons.entities import MysqlConnection
from app_spark_api.addons.exceptions import AddonNotConfiguredError, AddonUnavailableError
from app_spark_api.addons.models import ProjectAddon
from app_spark_api.addons.specs import get_addon_spec
from app_spark_api.infras.bk_paas import (
    CANNOT_PROVISION_INSTANCE_CODE,
    CANNOT_READ_INSTANCE_INFO_CODE,
    STANDALONE_SERVICE_NOT_CONFIGURED_CODE,
    BkPaaSApiError,
    BkPaaSClient,
    BkPaaSConfigurationError,
    BkPaaSUnavailableError,
    StandaloneServiceInstance,
)
from app_spark_api.publication.models import BkPaaSAppBinding

if TYPE_CHECKING:
    from typing import Any

    from app_spark_api.core.projects.models import Project

logger = logging.getLogger(__name__)

# 增强服务后端一时建不了或读不出实例，稍后重试可能成功。
_RETRYABLE_CODES = frozenset({CANNOT_PROVISION_INSTANCE_CODE, CANNOT_READ_INSTANCE_INFO_CODE})

# 与应用模板 config/settings.py 一致：优先 MYSQL_*，再 GCS_MYSQL_*。
_MYSQL_FIELD_SUFFIXES = ("HOST", "PORT", "NAME", "USER", "PASSWORD")
_MYSQL_ENV_PREFIXES = ("MYSQL", "GCS_MYSQL")


@attrs.frozen
class MysqlConnectionState:
    """某一环境的 MySQL 连接查询结果。含密码与管理入口凭证，不进 repr。"""

    status: str
    host: str | None = None
    port: int | None = None
    name: str | None = None
    username: str | None = None
    password: str | None = attrs.field(default=None, repr=False)
    admin_url: str | None = attrs.field(default=None, repr=False)

    @classmethod
    def empty(cls, status: str) -> MysqlConnectionState:
        return cls(status=status)

    @classmethod
    def from_connection(
        cls, status: str, connection: MysqlConnection, admin_url: str | None = None
    ) -> MysqlConnectionState:
        return cls(
            status=status,
            host=connection.host,
            port=connection.port,
            name=connection.name,
            username=connection.username,
            password=connection.password,
            admin_url=admin_url,
        )


@attrs.frozen
class MysqlAddonState:
    """项目 MySQL 增强服务的开通状态与两端连接信息。"""

    enabled: bool
    preview: MysqlConnectionState
    prod: MysqlConnectionState


async def aensure_addon(project: Project, kind: AddonKind, *, operator: str | None = None) -> dict[str, str]:
    """为项目开通一种增强服务（已开通时直接取用），返回连接信息，幂等操作

    申请前先把记录标为 requesting。确定没建出实例时（本部署没配置）恢复成申请前的状态；结果未知时
    （超时、读不出实例、记录写入失败等）保持 requesting，删除项目时按幂等键找回实例再释放。

    :param project: 要开通服务的项目。
    :param kind: 服务类型。
    :param operator: 操作人用户名，只用于开发者中心记录。
    :return: 连接用的环境变量，键名与正式环境注入应用的一致，含密码。
    :raises AddonNotConfiguredError: 本部署还不能开通该服务，要管理员处理。
    :raises AddonUnavailableError: 开发者中心这次没能给出实例，可以稍后重试。
    :raises BkPaaSApiError: 开发者中心回了上面两类之外的错误（如幂等键冲突），重试也没用，按内部错误处理。
    """
    return await PreviewInstance(project, kind).aensure(operator=operator)


async def aget_preview_addon_env(project: Project, kind: AddonKind) -> dict[str, str] | None:
    """为 Runtime 读取已申请的预览实例凭据，不创建实例或修改申请记录。

    :param project: 会话所属项目。
    :param kind: 增强服务类型。
    :return: 预览实例的连接环境变量。未申请或已释放时返回 None。
    :raises AddonNotConfiguredError: 当前部署未配置开发者中心。
    :raises AddonUnavailableError: 申请结果尚未确定，或暂时无法读取凭据。
    """
    record = await ProjectAddon.objects.afind(project, kind)
    if record is None or record.preview_status == PreviewStatus.RELEASED:
        return None
    if record.preview_status != PreviewStatus.ACTIVE or not record.preview_instance_id:
        raise AddonUnavailableError("Preview instance is not ready")

    instance = await _aget_preview_instance(record)
    if instance is None:
        return None
    if not instance.credentials or (kind == AddonKind.MYSQL and parse_mysql_connection(instance.credentials) is None):
        raise AddonUnavailableError("Incomplete preview credentials")
    return instance.credentials


async def aget_mysql_addon(project: Project) -> MysqlAddonState:
    """查询项目是否启用了 MySQL，以及预览 / 正式环境的连接信息。

    只读：不会申请或刷新实例。正式环境仅在项目已发布到开发者中心且已分配实例时有连接信息。
    """
    record = await ProjectAddon.objects.afind(project, AddonKind.MYSQL)
    enabled = record is not None and record.enabled_at is not None
    preview = await _aget_preview_mysql(record)
    prod = await _aget_prod_mysql(project, enabled=enabled)
    return MysqlAddonState(enabled=enabled, preview=preview, prod=prod)


def parse_mysql_connection(env: Mapping[str, str]) -> MysqlConnection | None:
    """从 MYSQL_* / GCS_MYSQL_* 环境变量解析连接字段；缺一组或不完整时返回 None。"""

    for prefix in _MYSQL_ENV_PREFIXES:
        values = {suffix: env.get(f"{prefix}_{suffix}") or "" for suffix in _MYSQL_FIELD_SUFFIXES}
        if not any(values.values()):
            continue
        if not all(values.values()):
            return None
        try:
            port = int(values["PORT"])
        except ValueError:
            return None
        return MysqlConnection(
            host=values["HOST"],
            port=port,
            name=values["NAME"],
            username=values["USER"],
            password=values["PASSWORD"],
        )
    return None


def _extract_admin_url(config: Mapping[str, Any] | None) -> str | None:
    if not isinstance(config, Mapping):
        return None
    admin_url = config.get("admin_url")
    return admin_url if isinstance(admin_url, str) and admin_url else None


def _active_or_unavailable(
    credentials: Mapping[str, str],
    project_id: object,
    environment: str,
    config: Mapping[str, Any] | None = None,
) -> MysqlConnectionState:
    """凭据完整时返回 active，否则记日志并返回 unavailable。"""
    connection = parse_mysql_connection(credentials)
    if connection is None:
        logger.warning("%s MySQL credentials of project %s are incomplete", environment, project_id)
        return MysqlConnectionState.empty("unavailable")
    return MysqlConnectionState.from_connection("active", connection, admin_url=_extract_admin_url(config))


async def _aget_preview_instance(record: ProjectAddon) -> StandaloneServiceInstance | None:
    """按已记录的实例 ID 只读查询，开发者中心确认实例不存在时返回 None。"""
    try:
        async with BkPaaSClient.from_settings() as client:
            return await client.get_standalone_instance(record.preview_instance_id)
    except BkPaaSConfigurationError as exc:
        raise AddonNotConfiguredError("Cannot configure the developer center client") from exc
    except (BkPaaSUnavailableError, BkPaaSApiError, httpx2.HTTPError) as exc:
        raise AddonUnavailableError("Could not read the preview instance") from exc


async def _aget_preview_mysql(record: ProjectAddon | None) -> MysqlConnectionState:
    # 申请中优先于开通时间：首次申请时 enabled_at 仍为空，也要报 requesting。
    if record is None or (record.preview_status != PreviewStatus.REQUESTING and record.enabled_at is None):
        return MysqlConnectionState.empty("not_enabled")

    status = PreviewStatus(record.preview_status)
    if status == PreviewStatus.REQUESTING:
        return MysqlConnectionState.empty("requesting")
    if status != PreviewStatus.ACTIVE or not record.preview_instance_id:
        return MysqlConnectionState.empty("released")

    try:
        instance = await _aget_preview_instance(record)
    except AddonNotConfiguredError, AddonUnavailableError:
        logger.exception("Unable to read preview MySQL of project %s", record.project_id)
        return MysqlConnectionState.empty("unavailable")

    if instance is None:
        return MysqlConnectionState.empty("released")
    return _active_or_unavailable(
        instance.credentials, config=instance.config, project_id=record.project_id, environment="Preview"
    )


async def _aget_prod_mysql(project: Project, *, enabled: bool) -> MysqlConnectionState:
    if not enabled:
        return MysqlConnectionState.empty("not_enabled")

    try:
        binding = await BkPaaSAppBinding.objects.aget(project=project)
    except BkPaaSAppBinding.DoesNotExist:
        return MysqlConnectionState.empty("not_published")

    try:
        service_name = get_addon_spec(AddonKind.MYSQL).service_name
    except AddonNotConfiguredError:
        return MysqlConnectionState.empty("unavailable")

    try:
        async with BkPaaSClient.from_settings() as client:
            service_credentials = await client.get_service_credentials(
                binding.app_code, binding.module_name, service_name, environment="prod"
            )
    except BkPaaSConfigurationError, BkPaaSUnavailableError, BkPaaSApiError, httpx2.HTTPError:
        logger.exception("Unable to read production MySQL of project %s", project.pk)
        return MysqlConnectionState.empty("unavailable")

    if not service_credentials or not service_credentials.credentials:
        return MysqlConnectionState.empty("not_provisioned")
    return _active_or_unavailable(
        service_credentials.credentials,
        config=service_credentials.config,
        project_id=project.pk,
        environment="Production",
    )


async def arelease_project_addons(project: Project) -> None:
    """可重入释放项目持有的全部预览实例。

    :param project: 要释放实例的项目。
    :raises BkPaaSError: 开发者中心拒绝释放、没配好对接或回了读不懂的响应。
    :raises httpx2.HTTPError: 连不上开发者中心。
    """
    records = [record async for record in ProjectAddon.objects.preview_unreleased().filter(project=project)]
    if not records:
        return

    async with BkPaaSClient.from_settings() as client:
        for record in records:
            await PreviewInstance(project, AddonKind(record.kind)).arelease(client, record)


class PreviewInstance:
    """项目某种服务在开发者中心的预览实例。

    幂等键为 preview-<项目 ID>：开发者中心按服务区分幂等键，同一项目的各种服务共用一个键；带前缀是给以后
    别的用途的实例留出空间。开发者中心限制幂等键最长 64 个字符，项目 ID 最长 20 个。
    """

    def __init__(self, project: Project, kind: AddonKind):
        self.project = project
        self.kind = kind
        self.key = f"preview-{project.pk}"

    async def aensure(self, *, operator: str | None = None) -> dict[str, str]:
        """申请实例并按结果更新记录，见 aensure_addon。"""
        # 本部署没配该服务时直接失败，不写 requesting，也避免误打开发者中心。
        spec = get_addon_spec(self.kind)
        previous_status = await sync_to_async(ProjectAddon.objects.mark_requesting)(self.project, self.kind)
        try:
            async with BkPaaSClient.from_settings() as client:
                instance = await self._arequest(client, operator)
        except BkPaaSConfigurationError as exc:
            await self._arecord_failure(exc, status=previous_status or PreviewStatus.RELEASED)
            raise AddonNotConfiguredError(str(exc)) from exc
        except AddonNotConfiguredError as exc:
            await self._arecord_failure(exc, status=previous_status or PreviewStatus.RELEASED)
            raise
        except Exception as exc:
            await self._arecord_failure(exc, status=PreviewStatus.REQUESTING)
            raise

        await sync_to_async(ProjectAddon.objects.mark_active)(self.project, self.kind, instance.instance_id, spec.plan)
        return instance.credentials

    async def arelease(self, client: BkPaaSClient, record: ProjectAddon) -> None:
        """释放 record 对应的实例，并把记录标为 released。

        持有实例的按实例 ID 释放；申请结果未知的先按幂等键找回实例再释放，开发者中心其实没建出实例时，
        找回这一步会先建一个，随即释放。
        """
        instance_id: str | None
        if record.preview_status == PreviewStatus.ACTIVE:
            instance_id = record.preview_instance_id
        else:
            try:
                instance_id = await self._arecover_instance_id(client)
            except AddonNotConfiguredError:
                instance_id = None
        if instance_id:
            await client.release_standalone_instance(instance_id)
        await ProjectAddon.objects.amark_preview_released(record)
        logger.info("Released preview %s instance %s of project %s", self.kind, instance_id, self.project.pk)

    async def _arequest(self, client: BkPaaSClient, operator: str | None) -> StandaloneServiceInstance:
        """向开发者中心申请实例，按该由谁处理转换错误。

        :raises AddonNotConfiguredError: 本部署还不能开通该服务，这次请求肯定没建出实例。
        :raises AddonUnavailableError: 开发者中心这次没能给出实例，实例可能已经建好。
        :raises BkPaaSApiError: 其余错误原样抛出。
        """
        try:
            return await self._aensure_remote(client, operator)
        except BkPaaSApiError as exc:
            if exc.code == STANDALONE_SERVICE_NOT_CONFIGURED_CODE or exc.status_code in (
                HTTPStatus.UNAUTHORIZED,
                HTTPStatus.FORBIDDEN,
            ):
                raise AddonNotConfiguredError(str(exc)) from exc
            if exc.code in _RETRYABLE_CODES or exc.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR:
                raise AddonUnavailableError(str(exc)) from exc
            # 其余错误原样抛出。
            raise
        except (BkPaaSUnavailableError, httpx2.HTTPError) as exc:
            raise AddonUnavailableError(str(exc)) from exc

    async def _arecover_instance_id(self, client: BkPaaSClient) -> str | None:
        """按幂等键找回申请结果未知的实例，开发者中心不可能有实例时返回 None。"""
        try:
            instance = await self._aensure_remote(client)
        except BkPaaSApiError as exc:
            # 本部署没配置该服务时建不出实例，之前那次申请也一样。无权限等其他错误不能说明没有实例。
            if exc.code == STANDALONE_SERVICE_NOT_CONFIGURED_CODE:
                return None
            raise
        return instance.instance_id

    async def _aensure_remote(self, client: BkPaaSClient, operator: str | None = None) -> StandaloneServiceInstance:
        """按幂等键向开发者中心申请实例，错误原样抛出。

        :raises AddonNotConfiguredError: 为配置对应的 addon。
        """
        spec = get_addon_spec(self.kind)
        return await client.ensure_standalone_instance(
            spec.service_name,
            plan=spec.plan,
            key=self.key,
            tenant_id=self.project.tenant_id,
            operator=operator,
        )

    async def _arecord_failure(self, exc: Exception, *, status: PreviewStatus) -> None:
        await ProjectAddon.objects.arecord_failure(self.project, self.kind, exc, status=status)
