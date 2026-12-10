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

from app_spark_api.addons.constants import ADDON_SPECS, AddonKind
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
)

if TYPE_CHECKING:
    from app_spark_api.core.projects.models import Project

logger = logging.getLogger(__name__)

ClientFactory = Callable[[], BkPaaSClient]

# 增强服务后端一时建不了或读不出实例，稍后重试可能成功。
_RETRYABLE_CODES = frozenset({CANNOT_PROVISION_INSTANCE_CODE, CANNOT_READ_INSTANCE_INFO_CODE})


async def aensure_addon(
    project: Project,
    kind: AddonKind,
    *,
    operator: str | None = None,
    client_factory: ClientFactory | None = None,
) -> dict[str, str]:
    """为项目开通一种增强服务（已开通时直接取用），返回连接信息，幂等操作

    :param project: 要开通服务的项目。
    :param kind: 服务类型。
    :param operator: 操作人用户名，只用于开发者中心记录。
    :param client_factory: 测试注入的开发者中心客户端工厂。
    :return: 连接用的环境变量，键名与正式环境注入应用的一致，含密码。
    :raises AddonNotConfiguredError: 本部署还不能开通该服务，要管理员处理。
    :raises AddonUnavailableError: 开发者中心这次没能给出实例，可以稍后重试。
    :raises BkPaaSApiError: 开发者中心回了上面两类之外的错误（如幂等键冲突），重试也没用，按内部错误处理。
    """
    spec = ADDON_SPECS[kind]
    factory = client_factory or BkPaaSClient.from_settings
    try:
        async with factory() as client:
            instance = await client.ensure_standalone_instance(
                get_service_name(kind),
                plan=spec.plan,
                key=build_preview_instance_key(project.pk),
                tenant_id=project.tenant_id,
                operator=operator,
            )
    except BkPaaSConfigurationError as exc:
        raise AddonNotConfiguredError(str(exc)) from exc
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

    await sync_to_async(_upsert_record)(project, kind, instance.instance_id, spec.plan)
    return instance.credentials


async def arelease_project_addons(project: Project, *, client_factory: ClientFactory | None = None) -> None:
    """可重入释放项目持有的全部预览实例。

    :param project: 要释放实例的项目。
    :param client_factory: 测试注入的开发者中心客户端工厂。
    :raises BkPaaSError: 开发者中心拒绝释放、没配好对接或回了读不懂的响应。
    :raises httpx2.HTTPError: 连不上开发者中心。
    """
    records = [record async for record in ProjectAddon.objects.holding_preview_instance().filter(project=project)]
    if not records:
        return

    factory = client_factory or BkPaaSClient.from_settings
    async with factory() as client:
        for record in records:
            await client.release_standalone_instance(record.preview_instance_id)
            await ProjectAddon.objects.amark_preview_released(project.pk, record.kind, record.preview_instance_id)
            logger.info(
                "Released preview %s instance %s of project %s", record.kind, record.preview_instance_id, project.pk
            )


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


def _upsert_record(project: Project, kind: AddonKind, instance_id: str, plan: str) -> None:
    """把项目 kind 服务的记录指向 plan 上的 instance_id，第一次用时创建记录。

    同步，因为要开事务锁住记录。
    """
    now = timezone.now()
    with transaction.atomic():
        record, created = ProjectAddon.objects.select_for_update().get_or_create(
            project=project,
            kind=kind,
            defaults={"preview_instance_id": instance_id, "preview_plan": plan, "tenant_id": project.tenant_id},
        )
        if created:
            logger.info("Enabled %s instance %s for project %s", kind, instance_id, project.pk)
            return

        update_fields = ["last_used_at", "updated_at"]
        record.last_used_at = now
        if (record.preview_instance_id, record.preview_plan) != (instance_id, plan):
            record.preview_instance_id = instance_id
            record.preview_plan = plan
            record.preview_released_at = None
            update_fields += ["preview_instance_id", "preview_plan", "preview_released_at"]
            logger.info("Enabled %s instance %s for project %s", kind, instance_id, project.pk)
        record.save(update_fields=update_fields)
