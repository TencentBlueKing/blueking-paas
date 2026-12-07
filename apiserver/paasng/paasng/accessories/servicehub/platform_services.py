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

"""第三方平台使用的增强服务实例

有的平台需要在没有开发者中心应用时就使用增强服务，例如 AppSpark 项目在首次发布前就要用 MySQL。
这类实例直接调用远程增强服务的幂等创建接口申请，只使用平台配置的专用方案，不经过应用模块的绑定流程，
也不参与常规的方案选择。

apiserver 只记录实例属于哪个平台，实例在平台内分配给谁由平台自己记录。平台申请时提供幂等键，
同一平台、同一服务下相同的幂等键对应同一个实例，以便平台重试或并发申请时不重复创建。
"""

import logging
import uuid
from dataclasses import dataclass
from typing import Dict, Optional

import arrow
from django.conf import settings
from django.utils import timezone

from paasng.accessories.servicehub.exceptions import (
    PlatformServicePlanNotConfigured,
    ProvisionInstanceError,
    ServiceObjNotFound,
    SvcInstanceDeleteError,
    SvcInstanceNotAvailableError,
    SvcInstanceNotFound,
)
from paasng.accessories.servicehub.models import PlatformServiceInstance
from paasng.accessories.servicehub.remote.client import RemoteServiceClient
from paasng.accessories.servicehub.remote.exceptions import RClientResponseError
from paasng.accessories.servicehub.remote.manager import (
    RemoteServiceMgr,
    RemoteServiceObj,
    create_svc_instance_obj_from_remote,
)
from paasng.accessories.servicehub.remote.store import get_remote_store
from paasng.infras.sysapi_client.constants import ClientRole
from paasng.utils import safe_jinja2

logger = logging.getLogger(__name__)

# 系统 API 调用方只能操作自己角色对应平台的实例，新平台接入时在此登记
CLIENT_ROLE_PLATFORMS: Dict[ClientRole, str] = {
    ClientRole.APP_SPARK: "app_spark",
}


def get_platform_by_client_role(role: ClientRole) -> Optional[str]:
    """Get the platform of the system API client role, return None if the role is not a platform."""
    return CLIENT_ROLE_PLATFORMS.get(role)


@dataclass
class PlatformServiceInstanceInfo:
    """The instance and its credentials, the keys of credentials are identical to the env variables
    injected into the application."""

    instance_id: str
    credentials: Dict[str, str]


@dataclass
class PlatformServicePlan:
    """The service and plan used by a platform.

    :param params_tmpl: The extra provision params templates.
    """

    service: RemoteServiceObj
    plan_id: str
    params_tmpl: Dict[str, str]


def get_platform_service_plan(platform: str, service_name: str) -> PlatformServicePlan:
    """Get the plan configured by `settings.PLATFORM_SERVICE_PLANS` for the platform and service.

    NOTE: The platform plans are ordinary plans of the remote service, they are listed together with the
    plans for applications and are not isolated in code. Operators must make sure they are not configured
    in the binding policies of applications, otherwise they will be exposed to ordinary users.

    :raises PlatformServicePlanNotConfigured: When the config is missing or the service/plan is unavailable.
    """
    conf = (settings.PLATFORM_SERVICE_PLANS or {}).get(platform, {}).get(service_name) or {}
    plan_id = conf.get("plan_id")
    if not plan_id:
        raise PlatformServicePlanNotConfigured(f"service {service_name} is not configured for platform {platform}")

    store = get_remote_store()
    service = find_remote_service(service_name)
    plan = next((p for p in service.get_plans() if _is_same_uuid(p.uuid, plan_id)), None)
    if not plan:
        raise PlatformServicePlanNotConfigured(f"active plan {plan_id} not found in service {service_name}")
    if not store.get_source_config(str(service.uuid)).is_ready:
        raise PlatformServicePlanNotConfigured(f"remote service {service_name} is not ready")
    # 相同幂等键的并发申请只建一个实例，依赖远程服务按幂等键创建实例
    if not service.supports_idempotent_provision():
        raise PlatformServicePlanNotConfigured(f"remote service {service_name} does not support idempotent provision")
    return PlatformServicePlan(service=service, plan_id=str(plan.uuid), params_tmpl=conf.get("params") or {})


def find_remote_service(service_name: str) -> RemoteServiceObj:
    """Find the remote service by name.

    :raises PlatformServicePlanNotConfigured: When the service is not found.
    """
    try:
        return RemoteServiceMgr(get_remote_store()).find_by_name(service_name)
    except ServiceObjNotFound as e:
        raise PlatformServicePlanNotConfigured(f"remote service {service_name} not found") from e


class PlatformServiceInstanceManager:
    """Manage the service instances of a third-party platform.

    :param platform: The platform, see `CLIENT_ROLE_PLATFORMS`.
    """

    def __init__(self, platform: str):
        self.platform = platform
        self.store = get_remote_store()

    def ensure(
        self, service_name: str, idempotency_key: str, tenant_id: str, operator: str = ""
    ) -> PlatformServiceInstanceInfo:
        """Provision the instance of the idempotency key if it does not exist, then return its credentials.

        The instance is registered by the service ID, so that it's still found after the service is renamed.

        If the registered instance no longer exists in the remote service, a new one is provisioned.

        :raises PlatformServicePlanNotConfigured: When the service is not found or the plan is not configured.
        :raises ProvisionInstanceError: When unable to provision the instance.
        :raises SvcInstanceNotAvailableError: When unable to retrieve the instance.
        """
        service = find_remote_service(service_name)
        record = PlatformServiceInstance.objects.filter(
            platform=self.platform, service_id=service.uuid, idempotency_key=idempotency_key
        ).first()
        if record:
            try:
                return self._get_info(record)
            except SvcInstanceNotFound:
                self._discard(record)

        record = self._provision(service_name, idempotency_key, tenant_id, operator)
        try:
            return self._get_info(record)
        except SvcInstanceNotFound as e:
            raise SvcInstanceNotAvailableError(f"instance {record.instance_id} not found after provisioning") from e

    def get(self, instance_id: str) -> Optional[PlatformServiceInstanceInfo]:
        """Get the instance, return None if it's not an instance of current platform.

        If the registered instance no longer exists in the remote service, the registration is discarded.

        :raises SvcInstanceNotAvailableError: When unable to retrieve the instance.
        """
        record = self._get_record(instance_id)
        if not record:
            return None
        try:
            return self._get_info(record)
        except SvcInstanceNotFound:
            self._discard(record)
            return None

    def release(self, instance_id: str):
        """Delete the instance and its registration, do nothing if it's not an instance of current platform.

        The record is kept when the deletion fails, so that the caller can retry.

        :raises SvcInstanceDeleteError: When unable to delete the instance.
        """
        record = self._get_record(instance_id)
        if not record:
            return

        try:
            client = self._get_client(str(record.service_id))
            # 同步删除：异步删除只标记待删除，实际回收依赖 apiserver 按应用解绑记录（UnboundRemoteServiceEngineAppAttachment）
            # 执行的定时任务，平台实例没有这类记录，异步删除的资源不会被回收
            client.delete_instance_synchronously(str(record.instance_id))
        except RClientResponseError as e:
            if e.status_code != 404:
                logger.exception("Unable to delete the service instance %s of %s", record.instance_id, self.platform)
                raise SvcInstanceDeleteError(f"unable to delete instance {record.instance_id}") from e
            logger.info("The service instance %s has already been deleted", record.instance_id)
        except Exception as e:
            logger.exception("Unable to delete the service instance %s of %s", record.instance_id, self.platform)
            raise SvcInstanceDeleteError(f"unable to delete instance {record.instance_id}") from e

        record.delete()
        logger.info("Released the service instance %s of %s", record.instance_id, self.platform)

    def _discard(self, record: PlatformServiceInstance):
        logger.warning(
            "The service instance %s of %s no longer exists in the remote service, discard the registration",
            record.instance_id,
            self.platform,
        )
        record.delete()

    def _get_record(self, instance_id: str) -> Optional[PlatformServiceInstance]:
        try:
            instance_uuid = uuid.UUID(instance_id)
        except ValueError:
            return None
        return PlatformServiceInstance.objects.filter(platform=self.platform, instance_id=instance_uuid).first()

    def _provision(
        self, service_name: str, idempotency_key: str, tenant_id: str, operator: str
    ) -> PlatformServiceInstance:
        """Provision the instance and register it."""
        plan = get_platform_service_plan(self.platform, service_name)
        service_id = str(plan.service.uuid)
        params = self._render_params(plan.params_tmpl, idempotency_key, tenant_id, operator)

        try:
            client = self._get_client(service_id)
            instance_id = client.idempotent_provision_instance(service_id, plan.plan_id, params=params)["uuid"]
        except Exception as e:
            logger.exception("Unable to provision the service instance of %s/%s", self.platform, service_name)
            raise ProvisionInstanceError(f"unable to provision instance for service {service_name}") from e

        # 建实例成功但写入失败时，下次申请会通过幂等键找回同一实例，不会重复创建
        record, created = PlatformServiceInstance.objects.get_or_create(
            platform=self.platform,
            service_id=service_id,
            idempotency_key=idempotency_key,
            defaults={"tenant_id": tenant_id, "plan_id": plan.plan_id, "instance_id": instance_id},
        )
        if created:
            logger.info("Provisioned the service instance %s for %s/%s", instance_id, self.platform, service_name)
        elif not _is_same_uuid(record.instance_id, instance_id):
            logger.warning(
                "The service instance of %s/%s/%s is registered as %s, but the remote service returned %s",
                self.platform,
                service_name,
                idempotency_key,
                record.instance_id,
                instance_id,
            )
        return record

    def _render_params(
        self, params_tmpl: Dict[str, str], idempotency_key: str, tenant_id: str, operator: str
    ) -> Dict[str, str]:
        params = {
            key: safe_jinja2.StrFormatCompatTemplate(tmpl).render(
                platform=self.platform, idempotency_key=idempotency_key, tenant_id=tenant_id, operator=operator
            )
            for key, tmpl in params_tmpl.items()
        }
        if operator:
            params.setdefault("operator", operator)
        # 远程服务按 engine_app_name 识别实例，加上平台前缀以免不同平台的幂等键冲突，且不允许被配置覆盖
        params["engine_app_name"] = f"{self.platform}-{idempotency_key}"
        return params

    def _get_info(self, record: PlatformServiceInstance) -> PlatformServiceInstanceInfo:
        service_id, instance_id = str(record.service_id), str(record.instance_id)
        try:
            service = RemoteServiceMgr(self.store).get(service_id)
            instance_data = self._get_client(service_id).retrieve_instance(instance_id)
        except Exception as e:
            if isinstance(e, RClientResponseError) and e.status_code == 404:
                raise SvcInstanceNotFound(f"instance {instance_id} not found in remote service") from e
            logger.exception("Unable to retrieve the service instance %s of %s", instance_id, self.platform)
            raise SvcInstanceNotAvailableError(f"unable to retrieve instance {instance_id}") from e

        if not _is_same_uuid(instance_data.get("uuid"), instance_id):
            raise SvcInstanceNotAvailableError(f"uuid in data does not match instance {instance_id}")

        created = instance_data.get("created")
        instance = create_svc_instance_obj_from_remote(
            uuid=instance_id,
            credentials=instance_data["credentials"],
            config=instance_data.get("config") or {},
            tenant_id=instance_data.get("tenant_id", record.tenant_id),
            field_prefix=service.name,
            create_time=arrow.get(created).datetime if created else timezone.now(),
        )
        return PlatformServiceInstanceInfo(
            instance_id=instance_id, credentials={key: str(value) for key, value in instance.credentials.items()}
        )

    def _get_client(self, service_id: str) -> RemoteServiceClient:
        return RemoteServiceClient(self.store.get_source_config(service_id))


def _is_same_uuid(a, b) -> bool:
    try:
        return uuid.UUID(str(a)) == uuid.UUID(str(b))
    except ValueError:
        return False
