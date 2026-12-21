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

"""独立增强服务实例：不归属于开发者中心应用，由第三方系统直接申请和管理的增强服务实例

有的系统需要在没有开发者中心应用时就使用增强服务，例如 AppSpark 项目在首次发布前就要用 MySQL。
这类实例只使用为归属方配置的专用方案，不经过应用模块的绑定流程，也不参与常规的方案选择。
优先使用远程服务的幂等创建接口，不支持时由 apiserver 预登记实例 ID，按 ID 找回申请结果。

apiserver 只记录实例的归属方（owner），实例在归属方内部分配给谁由归属方自己记录。归属方申请时提供的键（key）
是一个幂等键：同一归属方、同一服务下相同的键对应同一个实例，以便归属方重试或并发申请时不重复创建。
"""

import logging
import uuid
from dataclasses import dataclass
from typing import Dict, Optional

import arrow
from django.conf import settings
from django.utils import timezone

from paasng.accessories.servicehub.exceptions import (
    ProvisionInstanceError,
    ServiceObjNotFound,
    StandaloneServiceKeyConflict,
    StandaloneServicePlanNotConfigured,
    SvcInstanceDeleteError,
    SvcInstanceNotAvailableError,
    SvcInstanceNotFound,
)
from paasng.accessories.servicehub.models import StandaloneServiceInstance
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

# 系统 API 调用方只能操作自己角色对应归属方的实例，新的归属方接入时在此登记
CLIENT_ROLE_OWNERS: Dict[ClientRole, str] = {
    ClientRole.APP_SPARK: "app_spark",
}


def get_owner_by_client_role(role: ClientRole) -> Optional[str]:
    """Get the owner of the system API client role, return None if the role is not registered as an owner."""
    return CLIENT_ROLE_OWNERS.get(role)


@dataclass
class StandaloneServiceInstanceInfo:
    """The instance and its credentials, the keys of credentials are identical to the env variables
    injected into the application."""

    instance_id: str
    credentials: Dict[str, str]


@dataclass
class StandaloneServicePlan:
    """The plan used by an owner.

    :param params_tmpl: The extra provision params templates.
    """

    plan_id: str
    params_tmpl: Dict[str, str]

    def check_binding(self, record: StandaloneServiceInstance, service_name: str):
        """同一个键在实例释放前不能换方案。"""
        if not _is_same_uuid(record.plan_id, self.plan_id):
            raise StandaloneServiceKeyConflict(
                f"key {record.key} has been used with plan {record.plan_id} of service {service_name}"
            )


class StandaloneServiceInstanceManager:
    """Manage the standalone service instances of an owner.

    :param owner: The owner of the instances, see `CLIENT_ROLE_OWNERS`.
    """

    def __init__(self, owner: str):
        self.owner = owner
        self.store = get_remote_store()
        self.service_mgr = RemoteServiceMgr(self.store)

    def ensure(
        self, service_name: str, plan_name: str, key: str, tenant_id: str, operator: str = ""
    ) -> StandaloneServiceInstanceInfo:
        """Provision the instance of the key if it does not exist, then return its credentials.

        The instance is registered by the service ID, so that it's still found after the service is renamed.

        A missing instance is recreated only if its previous creation was confirmed.

        :param plan_name: The name of the plan configured for the owner, see `settings.STANDALONE_SERVICE_PLANS`.
        :param key: The idempotency key provided by the owner, the same key maps to the same instance of a service,
            and it can't be used with another plan of the service until the instance is released.
        :raises StandaloneServicePlanNotConfigured: When the service is not found or the plan is not configured.
        :raises StandaloneServiceKeyConflict: When the key has been used with another plan of the service.
        :raises ProvisionInstanceError: When unable to provision the instance.
        :raises SvcInstanceNotAvailableError: When unable to retrieve the instance.
        """
        service = self._find_service(service_name)
        plan = self._get_plan(service, plan_name)
        record = StandaloneServiceInstance.objects.filter(owner=self.owner, service_id=service.uuid, key=key).first()
        if record:
            plan.check_binding(record, service.name)
            try:
                return self._get_info(record)
            except SvcInstanceNotFound:
                self._discard(record)

        record = self._provision(service, plan, key, tenant_id, operator)
        try:
            return self._get_info(record)
        except SvcInstanceNotFound as e:
            raise SvcInstanceNotAvailableError(f"instance {record.instance_id} not found after provisioning") from e

    def get(self, instance_id: str) -> Optional[StandaloneServiceInstanceInfo]:
        """Get the instance, return None if it's not an instance of current owner.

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
        """Delete the instance and its registration, do nothing if it's not an instance of current owner.

        The record is kept when the deletion fails, so that the caller can retry.

        :raises SvcInstanceDeleteError: When unable to delete the instance.
        """
        record = self._get_record(instance_id)
        if not record:
            return

        try:
            if record.provisioning:
                # 创建还在执行时 DELETE 也可能返回 404，不能据此解除占用，否则会留下无人管理的实例。
                self._get_info(record)
            client = self._get_client(str(record.service_id))
            # 同步删除：异步删除只标记待删除，实际回收依赖 apiserver 按应用解绑记录（UnboundRemoteServiceEngineAppAttachment）
            # 执行的定时任务，独立实例没有这类记录，异步删除的资源不会被回收
            client.delete_instance_synchronously(str(record.instance_id))
        except RClientResponseError as e:
            if e.status_code != 404:
                logger.exception("Unable to delete the service instance %s of %s", record.instance_id, self.owner)
                raise SvcInstanceDeleteError(f"unable to delete instance {record.instance_id}") from e
            logger.info("The service instance %s has already been deleted", record.instance_id)
        except Exception as e:
            logger.exception("Unable to delete the service instance %s of %s", record.instance_id, self.owner)
            raise SvcInstanceDeleteError(f"unable to delete instance {record.instance_id}") from e

        record.delete()
        logger.info("Released the service instance %s of %s", record.instance_id, self.owner)

    def _discard(self, record: StandaloneServiceInstance):
        logger.warning(
            "The service instance %s of %s no longer exists in the remote service, discard the registration",
            record.instance_id,
            self.owner,
        )
        record.delete()

    def _get_record(self, instance_id: str) -> Optional[StandaloneServiceInstance]:
        try:
            instance_uuid = uuid.UUID(instance_id)
        except ValueError:
            return None
        return StandaloneServiceInstance.objects.filter(owner=self.owner, instance_id=instance_uuid).first()

    def _find_service(self, service_name: str) -> RemoteServiceObj:
        """Find the remote service by name.

        :raises StandaloneServicePlanNotConfigured: When the service is not found.
        """
        try:
            return self.service_mgr.find_by_name(service_name)
        except ServiceObjNotFound as e:
            raise StandaloneServicePlanNotConfigured(f"remote service {service_name} not found") from e

    def _get_plan(self, service: RemoteServiceObj, plan_name: str) -> StandaloneServicePlan:
        """Get the plan of the service by name among the plans whose owners include the current owner,
        see `settings.STANDALONE_SERVICE_PLANS`.

        NOTE: The standalone plans are ordinary plans of the remote service, they are listed together with the
        plans for applications and are not isolated in code. Operators must make sure they are not configured
        in the binding policies of applications, otherwise they will be exposed to ordinary users.

        :raises StandaloneServicePlanNotConfigured: When the plan is not configured for the owner, multiple plans
            with the name are configured for the owner, or the service/plan is unavailable.
        """
        confs = [
            conf
            for conf in (settings.STANDALONE_SERVICE_PLANS or {}).get(service.name) or []
            if conf.get("name") == plan_name and self.owner in (conf.get("owners") or [])
        ]
        if not confs:
            raise StandaloneServicePlanNotConfigured(
                f"plan {plan_name} of service {service.name} is not configured for owner {self.owner}"
            )
        if len(confs) > 1:
            raise StandaloneServicePlanNotConfigured(
                f"multiple plans named {plan_name} of service {service.name} are configured for owner {self.owner}"
            )
        conf = confs[0]
        plan_id = conf.get("plan_id")

        plan = next((p for p in service.get_plans() if _is_same_uuid(p.uuid, plan_id)), None)
        if not plan:
            raise StandaloneServicePlanNotConfigured(f"active plan {plan_id} not found in service {service.name}")
        if not self.store.get_source_config(str(service.uuid)).is_ready:
            raise StandaloneServicePlanNotConfigured(f"remote service {service.name} is not ready")

        return StandaloneServicePlan(plan_id=str(plan.uuid), params_tmpl=conf.get("params") or {})

    def _provision(
        self, service: RemoteServiceObj, plan: StandaloneServicePlan, key: str, tenant_id: str, operator: str
    ) -> StandaloneServiceInstance:
        """Provision the instance and register it."""
        service_id, service_name = str(service.uuid), service.name
        params = self._render_params(plan.params_tmpl, key, tenant_id, operator)

        # 低版本增强服务不支持幂等处理，由 apiserver 兼容处理
        if not service.supports_idempotent_provision():
            return self._provision_legacy(service, plan, key, tenant_id, params)

        try:
            client = self._get_client(service_id)
            instance_id = client.idempotent_provision_instance(service_id, plan.plan_id, params=params)["uuid"]
        except Exception as e:
            logger.exception("Unable to provision the service instance of %s/%s", self.owner, service_name)
            raise ProvisionInstanceError(f"unable to provision instance for service {service_name}") from e

        # 建实例成功但写入失败时，下次申请会通过幂等键找回同一实例，不会重复创建
        record, created = StandaloneServiceInstance.objects.get_or_create(
            owner=self.owner,
            service_id=service_id,
            key=key,
            defaults={"tenant_id": tenant_id, "plan_id": plan.plan_id, "instance_id": instance_id},
        )
        if created:
            logger.info("Provisioned the service instance %s for %s/%s", instance_id, self.owner, service_name)
        elif not _is_same_uuid(record.instance_id, instance_id):
            logger.warning(
                "The service instance of %s/%s/%s is registered as %s, but the remote service returned %s",
                self.owner,
                service_name,
                key,
                record.instance_id,
                instance_id,
            )
        return record

    def _provision_legacy(
        self, service: RemoteServiceObj, plan: StandaloneServicePlan, key: str, tenant_id: str, params: Dict[str, str]
    ) -> StandaloneServiceInstance:
        """普通接口先执行 Provider 分配资源，再写远端实例表。仅抢到登记的请求可以发起 POST。"""
        service_id = str(service.uuid)
        client = self._get_client(service_id)
        record, created = StandaloneServiceInstance.objects.get_or_create(
            owner=self.owner,
            service_id=service_id,
            key=key,
            defaults={
                "tenant_id": tenant_id,
                "plan_id": plan.plan_id,
                "instance_id": uuid.uuid4(),
                "provisioning": True,
            },
        )
        if not created:
            plan.check_binding(record, service.name)
            return record

        instance_id = str(record.instance_id)
        try:
            client.provision_instance(service_id, plan.plan_id, instance_id, params=params)
        except Exception as e:
            # 鉴权、服务或方案查找失败时还没有执行 Provider；超时、5xx 等结果未知时只能按原 ID 查询。
            if isinstance(e, RClientResponseError) and e.status_code in (401, 403, 404):
                record.delete()
            logger.exception("Unable to provision legacy instance %s of %s/%s", instance_id, self.owner, service.name)
            raise ProvisionInstanceError(f"unable to provision instance for service {service.name}") from e
        return record

    def _render_params(self, params_tmpl: Dict[str, str], key: str, tenant_id: str, operator: str) -> Dict[str, str]:
        params = {
            name: safe_jinja2.StrFormatCompatTemplate(tmpl).render(
                owner=self.owner, key=key, tenant_id=tenant_id, operator=operator
            )
            for name, tmpl in params_tmpl.items()
        }
        if operator:
            params.setdefault("operator", operator)
        # 远程服务按 engine_app_name 识别实例，加上归属方前缀以免不同归属方的键冲突，且不允许被配置覆盖
        params["engine_app_name"] = f"{self.owner}-{key}"
        return params

    def _get_info(self, record: StandaloneServiceInstance) -> StandaloneServiceInstanceInfo:
        service_id, instance_id = str(record.service_id), str(record.instance_id)
        try:
            service = self.service_mgr.get(service_id)
            instance_data = self._get_client(service_id).retrieve_instance(instance_id)
        except Exception as e:
            if isinstance(e, RClientResponseError) and e.status_code == 404:
                if record.provisioning:
                    # 创建中和结果未知均不能当作实例已被删除。重试只查询预留 UUID，不再发起创建。
                    raise SvcInstanceNotAvailableError(f"instance {instance_id} provisioning not confirmed") from e
                raise SvcInstanceNotFound(f"instance {instance_id} not found in remote service") from e
            logger.exception("Unable to retrieve the service instance %s of %s", instance_id, self.owner)
            raise SvcInstanceNotAvailableError(f"unable to retrieve instance {instance_id}") from e

        if not _is_same_uuid(instance_data.get("uuid"), instance_id):
            raise SvcInstanceNotAvailableError(f"uuid in data does not match instance {instance_id}")

        if record.provisioning:
            StandaloneServiceInstance.objects.filter(pk=record.pk, provisioning=True).update(
                provisioning=False, updated=timezone.now()
            )

        created = instance_data.get("created")
        instance = create_svc_instance_obj_from_remote(
            uuid=instance_id,
            credentials=instance_data["credentials"],
            config=instance_data.get("config") or {},
            tenant_id=instance_data.get("tenant_id", record.tenant_id),
            field_prefix=service.name,
            create_time=arrow.get(created).datetime if created else timezone.now(),
        )
        return StandaloneServiceInstanceInfo(
            instance_id=instance_id, credentials={key: str(value) for key, value in instance.credentials.items()}
        )

    def _get_client(self, service_id: str) -> RemoteServiceClient:
        return RemoteServiceClient(self.store.get_source_config(service_id))


def _is_same_uuid(a, b) -> bool:
    try:
        return uuid.UUID(str(a)) == uuid.UUID(str(b))
    except ValueError:
        return False
