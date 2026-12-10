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

"""为项目开通、释放增强服务的预览实例。

预览实例是开发者中心的独立增强服务实例，建在为 AppSpark 配置的方案上，不挂在任何应用下；本服务只记
哪个项目的哪种服务用哪个实例。连接信息含密码，只透传给调用方，不落库也不进日志。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from http import HTTPStatus
from typing import TYPE_CHECKING

import httpx2
from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from app_spark_api.addons.constants import ADDON_SPECS, AddonKind, PreviewStatus
from app_spark_api.addons.exceptions import AddonNotConfiguredError, AddonUnavailableError
from app_spark_api.addons.models import ProjectAddon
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

if TYPE_CHECKING:
    from app_spark_api.core.projects.models import Project

logger = logging.getLogger(__name__)

ClientFactory = Callable[[], BkPaaSClient]

# 增强服务后端一时建不了或读不出实例，稍后重试可能成功。
_RETRYABLE_CODES = frozenset({CANNOT_PROVISION_INSTANCE_CODE, CANNOT_READ_INSTANCE_INFO_CODE})
# last_error 字段的长度上限。
_MAX_ERROR_LENGTH = 255


async def aensure_addon(
    project: Project,
    kind: AddonKind,
    *,
    operator: str | None = None,
    client_factory: ClientFactory | None = None,
) -> dict[str, str]:
    """为项目开通一种增强服务（已开通时直接取用），返回连接信息，幂等操作

    申请前先把记录标为 requesting。确定没建出实例时（本部署没配置）恢复成申请前的状态；结果未知时
    （超时、读不出实例、记录写入失败等）保持 requesting，删除项目时按幂等键找回实例再释放。

    :param project: 要开通服务的项目。
    :param kind: 服务类型。
    :param operator: 操作人用户名，只用于开发者中心记录。
    :param client_factory: 测试注入的开发者中心客户端工厂。
    :return: 连接用的环境变量，键名与正式环境注入应用的一致，含密码。
    :raises AddonNotConfiguredError: 本部署还不能开通该服务，要管理员处理。
    :raises AddonUnavailableError: 开发者中心这次没能给出实例，可以稍后重试。
    :raises BkPaaSApiError: 开发者中心回了上面两类之外的错误（如幂等键冲突），重试也没用，按内部错误处理。
    """
    previous_status = await sync_to_async(_mark_requesting)(project, kind)
    factory = client_factory or BkPaaSClient.from_settings
    try:
        async with factory() as client:
            instance = await _arequest_instance(client, project, kind, operator)
    except BkPaaSConfigurationError as exc:
        await _arecord_failure(project, kind, exc, status=previous_status or PreviewStatus.RELEASED)
        raise AddonNotConfiguredError(str(exc)) from exc
    except AddonNotConfiguredError as exc:
        await _arecord_failure(project, kind, exc, status=previous_status or PreviewStatus.RELEASED)
        raise
    except Exception as exc:
        await _arecord_failure(project, kind, exc, status=PreviewStatus.REQUESTING)
        raise

    await sync_to_async(_record_active)(project, kind, instance.instance_id, ADDON_SPECS[kind].plan)
    return instance.credentials


async def arelease_project_addons(project: Project, *, client_factory: ClientFactory | None = None) -> None:
    """可重入释放项目持有的全部预览实例。

    申请结果未知的记录先按幂等键找回实例再释放；开发者中心其实没建出实例时，找回这一步会先建一个，随即释放。

    :param project: 要释放实例的项目。
    :param client_factory: 测试注入的开发者中心客户端工厂。
    :raises BkPaaSError: 开发者中心拒绝释放、没配好对接或回了读不懂的响应。
    :raises httpx2.HTTPError: 连不上开发者中心。
    """
    records = [record async for record in ProjectAddon.objects.preview_unreleased().filter(project=project)]
    if not records:
        return

    factory = client_factory or BkPaaSClient.from_settings
    async with factory() as client:
        for record in records:
            instance_id = (
                record.preview_instance_id
                if record.preview_status == PreviewStatus.ACTIVE
                else await _arecover_instance_id(client, project, AddonKind(record.kind))
            )
            if instance_id:
                await client.release_standalone_instance(instance_id)
            await ProjectAddon.objects.amark_preview_released(record)
            logger.info("Released preview %s instance %s of project %s", record.kind, instance_id, project.pk)


def get_service_name(kind: AddonKind) -> str:
    """返回 kind 在本部署开发者中心的注册名。

    :param kind: 服务类型。
    :return: BKPAAS_ADDON_SERVICE_NAMES 中配置的名字，没配时用登记的默认名。
    """
    return settings.BKPAAS_ADDON_SERVICE_NAMES.get(kind.value) or ADDON_SPECS[kind].default_service_name


def build_preview_instance_key(project_id: str) -> str:
    """返回申请项目预览实例时用的幂等键。

    开发者中心按服务区分幂等键，同一项目的各种服务共用一个键。带前缀是给以后别的用途的实例留出空间。
    开发者中心限制幂等键最长 64 个字符，项目 ID 最长 20 个。
    """
    return f"preview-{project_id}"


async def _arequest_instance(
    client: BkPaaSClient, project: Project, kind: AddonKind, operator: str | None
) -> StandaloneServiceInstance:
    """向开发者中心申请项目的预览实例，按该由谁处理转换错误。

    :raises AddonNotConfiguredError: 本部署还不能开通该服务，这次请求肯定没建出实例。
    :raises AddonUnavailableError: 开发者中心这次没能给出实例，实例可能已经建好。
    :raises BkPaaSApiError: 其余错误原样抛出。
    """
    try:
        return await client.ensure_standalone_instance(
            get_service_name(kind),
            plan=ADDON_SPECS[kind].plan,
            key=build_preview_instance_key(project.pk),
            tenant_id=project.tenant_id,
            operator=operator,
        )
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


async def _arecover_instance_id(client: BkPaaSClient, project: Project, kind: AddonKind) -> str | None:
    """按幂等键找回申请结果未知的实例，开发者中心不可能有实例时返回 None。"""
    try:
        instance = await client.ensure_standalone_instance(
            get_service_name(kind),
            plan=ADDON_SPECS[kind].plan,
            key=build_preview_instance_key(project.pk),
            tenant_id=project.tenant_id,
        )
    except BkPaaSApiError as exc:
        # 本部署没配置该服务时建不出实例，之前那次申请也一样。
        if exc.code == STANDALONE_SERVICE_NOT_CONFIGURED_CODE:
            return None
        raise
    return instance.instance_id


def _mark_requesting(project: Project, kind: AddonKind) -> PreviewStatus | None:
    """把项目 kind 服务的记录标为 requesting

    同步，因为要开事务锁住记录。

    :return: 申请前的状态，记录是这次新建的时返回 None。
    """
    with transaction.atomic():
        record, created = ProjectAddon.objects.select_for_update().get_or_create(
            project=project,
            kind=kind,
            defaults={"preview_status": PreviewStatus.REQUESTING, "tenant_id": project.tenant_id},
        )
        if created:
            return None

        previous_status = PreviewStatus(record.preview_status)
        if previous_status != PreviewStatus.REQUESTING:
            record.preview_status = PreviewStatus.REQUESTING
            record.save(update_fields=["preview_status", "updated_at"])
        return previous_status


def _record_active(project: Project, kind: AddonKind, instance_id: str, plan: str) -> None:
    """把项目 kind 服务的记录指向 plan 上的 instance_id，第一次成功时写入开通时间。

    同步，因为要开事务锁住记录。
    """
    now = timezone.now()
    with transaction.atomic():
        record, _ = ProjectAddon.objects.select_for_update().get_or_create(
            project=project, kind=kind, defaults={"tenant_id": project.tenant_id}
        )
        if record.preview_instance_id != instance_id:
            logger.info("Enabled %s instance %s for project %s", kind, instance_id, project.pk)
        record.preview_status = PreviewStatus.ACTIVE
        record.preview_instance_id = instance_id
        record.preview_plan = plan
        record.enabled_at = record.enabled_at or now
        record.last_error = ""
        record.last_failed_at = None
        record.save()


async def _arecord_failure(project: Project, kind: AddonKind, exc: Exception, *, status: PreviewStatus) -> None:
    """记下这次申请失败的原因，并调整预览实例状态。

    status 为 requesting 时无条件写入：实例可能已经建好，不能被别的请求的结果覆盖成没有实例。其余状态只在
    记录仍是 requesting 时写回，免得把另一个请求刚确认的实例抹掉。记录失败只写日志，不掩盖原来的错误。
    """
    cause = exc.__cause__ or exc
    now = timezone.now()
    error_fields = {"last_error": f"{type(cause).__name__}: {cause}"[:_MAX_ERROR_LENGTH], "last_failed_at": now}
    records = ProjectAddon.objects.filter(project=project, kind=kind)
    try:
        if status == PreviewStatus.REQUESTING:
            await records.aupdate(preview_status=status, updated_at=now, **error_fields)
            return

        await records.aupdate(updated_at=now, **error_fields)
        await records.filter(preview_status=PreviewStatus.REQUESTING).aupdate(preview_status=status)
    except Exception:
        logger.exception("Unable to record the failed %s request of project %s", kind, project.pk)
