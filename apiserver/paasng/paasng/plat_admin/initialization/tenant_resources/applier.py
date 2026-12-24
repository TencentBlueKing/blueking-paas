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

"""按 YAML 配置为租户写入集群、增强服务方案 / 资源池、绑定策略与日志配置"""

import json
import logging
from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from blue_krill.data_types.enum import StrStructuredEnum
from django.db import transaction
from django.db.models import Q

from paas_wl.infras.cluster.components import get_default_component_configs
from paas_wl.infras.cluster.constants import ClusterTokenType, ClusterType
from paas_wl.infras.cluster.models import (
    APIServer,
    Cluster,
    ClusterAllocationPolicy,
    ClusterAppImageRegistry,
    ClusterComponent,
    ClusterElasticSearchConfig,
)
from paas_wl.infras.resources.base.base import invalidate_global_configuration_pool
from paas_wl.workloads.networking.entrance.constants import AddressType
from paasng.accessories.log.models import TenantLogConfig
from paasng.accessories.servicehub.binding_policy.manager import SvcBindingPolicyManager
from paasng.accessories.servicehub.exceptions import ServiceObjNotFound
from paasng.accessories.servicehub.local.manager import LocalServiceObj
from paasng.accessories.servicehub.manager import mixed_plan_mgr, mixed_service_mgr
from paasng.accessories.servicehub.services import NOTSET, PlanObj, ServiceObj
from paasng.accessories.services.models import Plan, PreCreatedInstance
from paasng.plat_mgt.infras.clusters.k8s import check_k8s_accessible
from paasng.plat_mgt.infras.services.serializers import PlanUpsertInputSLZ
from paasng.platform.modules.constants import ExposedURLType

if TYPE_CHECKING:
    from paas_wl.infras.cluster.entities import AllocationPolicy

logger = logging.getLogger(__name__)


class ApplyError(Exception):
    """预检失败，不会写入任何数据"""


class Action(StrStructuredEnum):
    CREATE = "create"
    UPDATE = "update"
    SKIP = "skip"
    FAILED = "failed"


@dataclass(frozen=True)
class Record:
    kind: str
    target: str
    action: Action
    detail: str = ""


class ResourceApplier(ABC):
    """单类租户资源的写入器（只新建缺失数据，不修改或删除已有数据）"""

    def __init__(self, tenant_id: str):
        self.tenant_id = tenant_id

    def preflight(self) -> None:  # noqa: B027
        """写入前预检，失败抛出 ApplyError"""

    @abstractmethod
    def apply(self, dry_run: bool) -> Iterator[Record]:
        """计算变更并在非 dry_run 时写入，逐条 yield 变更记录"""


class ClusterApplier(ResourceApplier):
    def __init__(self, tenant_id: str, clusters: list[dict[str, Any]]):
        super().__init__(tenant_id)
        self.clusters = clusters

    def preflight(self) -> None:
        for data in self.clusters:
            if Cluster.objects.filter(name=data["name"]).exists():
                continue
            if not check_k8s_accessible(data["api_servers"], data["ca"], data["cert"], data["key"], data["token"]):
                raise ApplyError(f"cluster {data['name']} is not accessible, please check api servers and credentials")

    def apply(self, dry_run: bool) -> Iterator[Record]:
        created = False
        for data in self.clusters:
            name = data["name"]
            if Cluster.objects.filter(name=name).exists():
                yield Record("cluster", name, Action.SKIP, "already exists")
                continue

            yield Record("cluster", name, Action.CREATE)
            if dry_run:
                continue
            with transaction.atomic(using="workloads"):
                self._create_cluster(data)
            created = True

        if created:
            invalidate_global_configuration_pool()

    def _create_cluster(self, data: dict[str, Any]) -> None:
        cluster = Cluster.objects.create(
            name=data["name"],
            tenant_id=self.tenant_id,
            type=ClusterType.NORMAL,
            token_type=ClusterTokenType.SERVICE_ACCOUNT,
            available_tenant_ids=data["available_tenant_ids"],
            description=data["description"],
            exposed_url_type=(
                ExposedURLType.SUBPATH if data["app_address_type"] == AddressType.SUBPATH else ExposedURLType.SUBDOMAIN
            ),
            ingress_config=data["ingress_config"],
            annotations=data["annotations"],
            ca_data=data["ca"],
            cert_data=data["cert"],
            key_data=data["key"],
            token_value=data["token"],
            default_tolerations=data["tolerations"],
            default_node_selector=data["node_selector"],
            container_log_dir=data["container_log_dir"],
            component_preferred_namespace=data["component_preferred_namespace"],
            component_image_registry=data["component_image_registry"],
            feature_flags=data["feature_flags"],
        )
        APIServer.objects.bulk_create(
            [APIServer(cluster=cluster, host=host, tenant_id=cluster.tenant_id) for host in data["api_servers"]]
        )
        ClusterComponent.objects.bulk_create(
            [
                ClusterComponent(cluster=cluster, name=cfg["name"], required=cfg["required"])
                for cfg in get_default_component_configs()
            ]
        )
        if es_cfg := data.get("elastic_search_config"):
            ClusterElasticSearchConfig.objects.create(cluster=cluster, tenant_id=cluster.tenant_id, **es_cfg)
        if image_registry := data.get("app_image_registry"):
            ClusterAppImageRegistry.objects.create(cluster=cluster, tenant_id=cluster.tenant_id, **image_registry)


class SharedClusterApplier(ResourceApplier):
    def __init__(self, tenant_id: str, shared_clusters: list[str]):
        super().__init__(tenant_id)
        self.shared_clusters = shared_clusters

    def preflight(self) -> None:
        for name in self.shared_clusters:
            if not Cluster.objects.filter(name=name).exists():
                raise ApplyError(f"shared cluster {name} does not exist")

    def apply(self, dry_run: bool) -> Iterator[Record]:
        for name in self.shared_clusters:
            cluster = Cluster.objects.get(name=name)
            if self.tenant_id in cluster.available_tenant_ids:
                yield Record("shared_cluster", name, Action.SKIP, "tenant already available")
                continue

            yield Record("shared_cluster", name, Action.UPDATE, f"append {self.tenant_id} to available tenants")
            if dry_run:
                continue
            cluster.available_tenant_ids = [*cluster.available_tenant_ids, self.tenant_id]
            cluster.save(update_fields=["available_tenant_ids", "updated"])


class ClusterAllocationPolicyApplier(ResourceApplier):
    def __init__(self, tenant_id: str, policy_data: dict[str, Any] | None, extra_clusters: set[str]):
        super().__init__(tenant_id)
        self.policy_data = policy_data
        self.extra_clusters = extra_clusters

    def preflight(self) -> None:
        if not self.policy_data:
            return

        used_names = self._collect_cluster_names(self.policy_data)
        available_names = self.extra_clusters | set(
            Cluster.objects.filter(
                Q(tenant_id=self.tenant_id) | Q(available_tenant_ids__contains=self.tenant_id)
            ).values_list("name", flat=True)
        )
        if unknown := used_names - available_names:
            raise ApplyError(
                f"clusters {', '.join(sorted(unknown))} in allocation policy do not exist or are not available"
            )

    def apply(self, dry_run: bool) -> Iterator[Record]:
        if not self.policy_data:
            return
        if ClusterAllocationPolicy.objects.filter(tenant_id=self.tenant_id).exists():
            yield Record("cluster_allocation_policy", self.tenant_id, Action.SKIP, "already exists")
            return

        yield Record("cluster_allocation_policy", self.tenant_id, Action.CREATE)
        if not dry_run:
            ClusterAllocationPolicy.objects.create(tenant_id=self.tenant_id, **self.policy_data)

    @staticmethod
    def _collect_cluster_names(policy_data: dict[str, Any]) -> set[str]:
        policies: list[AllocationPolicy] = [p.policy for p in policy_data["allocation_precedence_policies"]]
        if policy_data["allocation_policy"]:
            policies.append(policy_data["allocation_policy"])

        names: set[str] = set()
        for policy in policies:
            names |= set(policy.clusters or [])
            for clusters in (policy.env_clusters or {}).values():
                names |= set(clusters)
        return names


class ServiceApplier(ResourceApplier):
    """增强服务写入器（方案、资源池实例、绑定策略），单个服务失败隔离"""

    def __init__(self, tenant_id: str, services_data: dict[str, dict[str, Any]]):
        super().__init__(tenant_id)
        self.services_data = services_data
        self._services: dict[str, ServiceObj] = {}

    def preflight(self) -> None:
        self._services = {}
        for name, svc_data in self.services_data.items():
            try:
                service = mixed_service_mgr.find_by_name(name, include_invisible=True)
            except ServiceObjNotFound:
                raise ApplyError(f"service {name} does not exist")

            if not self._is_pool_service(service) and any(p["pre_created_instances"] for p in svc_data["plans"]):
                raise ApplyError(f"service {name} is not a resource pool service, pre_created_instances not allowed")

            if policy := svc_data.get("binding_policy"):
                existing = {p.name: p for p in service.get_plans_by_tenant_id(self.tenant_id, is_active=NOTSET)}
                active = {n for n, p in existing.items() if p.is_active}
                active |= {p["name"] for p in svc_data["plans"] if p["is_active"] and p["name"] not in existing}
                if unknown := set(self._policy_plan_names(policy)) - active:
                    raise ApplyError(
                        f"plans {', '.join(sorted(unknown))} in binding policy of service {name} "
                        "do not exist or are inactive"
                    )
            self._services[name] = service

    def apply(self, dry_run: bool) -> Iterator[Record]:
        for name, svc_data in self.services_data.items():
            service = self._services.get(name) or mixed_service_mgr.find_by_name(name, include_invisible=True)
            try:
                with transaction.atomic():
                    records = list(self._apply_service(service, svc_data, dry_run))
            except Exception as e:
                logger.exception("failed to apply service %s for tenant %s", service.name, self.tenant_id)
                yield Record("service", service.name, Action.FAILED, str(e))
            else:
                yield from records

    def _apply_service(self, service: ServiceObj, svc_data: dict[str, Any], dry_run: bool) -> Iterator[Record]:
        for plan_data in svc_data["plans"]:
            yield self._apply_plan(service, plan_data, dry_run)

        # 远程服务的方案在 store 中刷新，需要重新获取服务对象
        service = mixed_service_mgr.get(service.uuid)
        if self._is_pool_service(service):
            for plan_data in svc_data["plans"]:
                yield from self._apply_pre_created_instances(service, plan_data, dry_run)

        if record := self._apply_binding_policy(service, svc_data, dry_run):
            yield record

    def _apply_plan(self, service: ServiceObj, plan_data: dict[str, Any], dry_run: bool) -> Record:
        target = f"{service.name}/{plan_data['name']}"
        if self._find_plan(service, plan_data["name"]) is not None:
            return Record("plan", target, Action.SKIP, "already exists")

        if not dry_run:
            slz = PlanUpsertInputSLZ(data=plan_data)
            slz.is_valid(raise_exception=True)
            mixed_plan_mgr.create(service, plan_data={**slz.validated_data, "tenant_id": self.tenant_id})
        return Record("plan", target, Action.CREATE)

    def _apply_pre_created_instances(
        self, service: ServiceObj, plan_data: dict[str, Any], dry_run: bool
    ) -> Iterator[Record]:
        if not plan_data["pre_created_instances"]:
            return

        plan_obj = self._find_plan(service, plan_data["name"])
        plan = Plan.objects.get(uuid=plan_obj.uuid) if plan_obj else None
        existing = self._count_existing_instances(plan) if plan else Counter()

        for idx, (identity, ins_data) in enumerate(self._merge_instances(plan_data["pre_created_instances"])):
            display = identity if "host" in ins_data["credentials"] else f"#{idx}"
            target = f"{service.name}/{plan_data['name']}/{display}"
            # 只补足缺少的数量，多出的实例不会删除
            missing = ins_data["count"] - existing[identity]
            if missing <= 0:
                yield Record("pre_created_instance", target, Action.SKIP, "already exists")
                continue

            if not dry_run:
                assert plan is not None
                for _ in range(missing):
                    PreCreatedInstance.objects.create(
                        plan=plan,
                        tenant_id=plan.tenant_id,
                        config=ins_data["config"],
                        credentials=json.dumps(ins_data["credentials"]),
                        allocation_type=ins_data["allocation_type"],
                        binding_policy=ins_data.get("binding_policy") or {},
                    )
            yield Record("pre_created_instance", target, Action.CREATE, f"{missing} instance(s)")

    def _apply_binding_policy(self, service: ServiceObj, svc_data: dict[str, Any], dry_run: bool) -> Record | None:
        mgr = SvcBindingPolicyManager(service, self.tenant_id)
        if mgr.get_comb_cfg() is not None:
            return Record("binding_policy", service.name, Action.SKIP, "already exists")

        policy = svc_data.get("binding_policy") or {"plans": [p["name"] for p in svc_data["plans"] if p["is_active"]]}
        if not self._policy_plan_names(policy):
            return None

        if not dry_run:
            name_to_id = {p.name: p.uuid for p in service.get_plans_by_tenant_id(self.tenant_id, is_active=NOTSET)}
            if plans := policy.get("plans"):
                mgr.set_uniform(plans=[name_to_id[n] for n in plans])
            else:
                env_plans = {env: [name_to_id[n] for n in names] for env, names in policy["env_plans"].items()}
                mgr.set_uniform(env_plans=env_plans)
        return Record("binding_policy", service.name, Action.CREATE)

    def _find_plan(self, service: ServiceObj, name: str) -> PlanObj | None:
        plans = service.get_plans_by_tenant_id(self.tenant_id, is_active=NOTSET)
        return next((p for p in plans if p.name == name), None)

    @staticmethod
    def _is_pool_service(service: ServiceObj) -> bool:
        return isinstance(service, LocalServiceObj) and service.provider_name == "pool"

    @staticmethod
    def _policy_plan_names(policy: dict[str, Any]) -> list[str]:
        if plans := policy.get("plans"):
            return list(plans)
        return [n for names in (policy.get("env_plans") or {}).values() for n in names]

    @staticmethod
    def _instance_identity(credentials: dict[str, Any]) -> str:
        """资源池实例以连接地址作为唯一标识，没有地址时使用完整凭证"""
        if "host" in credentials:
            return f"{credentials['host']}:{credentials.get('port', '')}"
        return json.dumps(credentials, sort_keys=True)

    @classmethod
    def _merge_instances(cls, instances: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
        """同一实例在 YAML 中出现多次时合并为一条并累加 count"""
        merged: dict[str, dict[str, Any]] = {}
        for ins in instances:
            identity = cls._instance_identity(ins["credentials"])
            if identity in merged:
                merged[identity]["count"] += ins["count"]
            else:
                merged[identity] = {**ins}
        return list(merged.items())

    @classmethod
    def _count_existing_instances(cls, plan: Plan) -> Counter[str]:
        return Counter(
            cls._instance_identity(json.loads(creds))
            for creds in PreCreatedInstance.objects.filter(plan=plan).values_list("credentials", flat=True)
        )


class LogConfigApplier(ResourceApplier):
    def __init__(self, tenant_id: str, log_config: dict[str, Any] | None):
        super().__init__(tenant_id)
        self.log_config = log_config

    def apply(self, dry_run: bool) -> Iterator[Record]:
        if not self.log_config:
            return
        if TenantLogConfig.objects.filter(tenant_id=self.tenant_id).exists():
            yield Record("log_config", self.tenant_id, Action.SKIP, "already exists")
            return

        yield Record("log_config", self.tenant_id, Action.CREATE)
        if not dry_run:
            TenantLogConfig.objects.create(tenant_id=self.tenant_id, **self.log_config)


class TenantResourcesApplier:
    """租户资源 YAML 应用器：统筹各资源 Applier 的预检与写入

    执行顺序：全部预检（任一失败则不写入） -> 集群 -> 共享集群 -> 集群分配策略 -> 增强服务 -> 日志配置。
    """

    def __init__(self, tenant_id: str, data: dict[str, Any]):
        self.tenant_id = tenant_id
        extra_clusters = {c["name"] for c in data["clusters"]} | set(data["shared_clusters"])
        self.appliers: list[ResourceApplier] = [
            ClusterApplier(tenant_id, data["clusters"]),
            SharedClusterApplier(tenant_id, data["shared_clusters"]),
            ClusterAllocationPolicyApplier(tenant_id, data.get("cluster_allocation_policy"), extra_clusters),
            ServiceApplier(tenant_id, data["services"]),
            LogConfigApplier(tenant_id, data.get("log_config")),
        ]

    def run(
        self,
        dry_run: bool = True,
        on_record: Callable[[Record], None] | None = None,
    ) -> list[Record]:
        for applier in self.appliers:
            applier.preflight()

        records: list[Record] = []
        for applier in self.appliers:
            for record in applier.apply(dry_run=dry_run):
                records.append(record)
                if on_record:
                    on_record(record)
        return records
