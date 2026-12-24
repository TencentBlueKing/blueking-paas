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

"""Clusternet Subscription CRD 模型、命名与归属标签规范。

沿用 cnative/specs/crd 中 pydantic BaseModel + to_deployable() 的声明式 CRD 写法，
确保序列化与反序列化字段结构显式可见、类型可校验。
"""

from typing import Any, Literal, Sequence

from attrs import define
from pydantic import BaseModel, Field

from paas_wl.bk_app.cnative.specs.constants import (
    BKAPP_CODE_ANNO_KEY,
    ENVIRONMENT_ANNO_KEY,
    MODULE_NAME_ANNO_KEY,
    WLAPP_NAME_ANNO_KEY,
)
from paas_wl.infras.federation.constants import (
    CLUSTERNET_CLUSTER_NAME_LABEL_KEY,
    FEDERATION_MANAGED_BY_LABEL_KEY,
    FEDERATION_MANAGED_BY_VALUE,
    FEDERATION_SUB_CATEGORY_LABEL_KEY,
    FEDERATION_SUB_RESOURCE_TYPE_LABEL_KEY,
    AuxiliaryResourceType,
    ClusternetApiVersion,
    EphemeralPodKind,
    FederationSchedulingStrategy,
    SubscriptionCategory,
)
from paas_wl.utils.text import normalize_k8s_dns_label


class SubscriptionMetadata(BaseModel):
    name: str
    namespace: str
    labels: dict[str, str] = Field(default_factory=dict)


class SubscriptionFeed(BaseModel):
    """Subscription 分发的单个资源引用（集群作用域资源如 Namespace 时 namespace 为 None）"""

    apiVersion: str
    kind: str
    name: str
    namespace: str | None = None


class ClusterAffinityExpression(BaseModel):
    key: str
    operator: Literal["In"] = "In"
    values: list[str]


class ClusterAffinity(BaseModel):
    """目标成员集群亲和性；matchExpressions 为 None 时表示匹配联邦内全部成员集群"""

    matchExpressions: list[ClusterAffinityExpression] | None = None


class Subscriber(BaseModel):
    clusterAffinity: ClusterAffinity = Field(default_factory=ClusterAffinity)


class SubscriptionSpec(BaseModel):
    schedulingStrategy: str = FederationSchedulingStrategy.REPLICATION.value
    subscribers: list[Subscriber]
    feeds: list[SubscriptionFeed]


class Subscription(BaseModel):
    """Clusternet Subscription CRD 资源模型"""

    apiVersion: str = ClusternetApiVersion.APPS_V1ALPHA1.value
    kind: Literal["Subscription"] = "Subscription"
    metadata: SubscriptionMetadata
    spec: SubscriptionSpec

    def to_deployable(self) -> dict[str, Any]:
        """导出可下发的 K8s manifest（自动剔除 None 字段）"""
        return self.dict(exclude_none=True)


@define
class SubscriptionOwnerScope:
    """平台自管 Subscription 的归属维度"""

    app_code: str
    module_name: str
    environment: str
    wl_app_name: str


def _require_non_empty(value: str, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} must not be empty")
    return stripped


def build_bkapp_subscription_name(wl_app_name: str) -> str:
    return normalize_k8s_dns_label(f"sub-bkapp-{_require_non_empty(wl_app_name, 'wl_app_name')}")


def build_auxiliary_subscription_name(
    wl_app_name: str,
    resource_type: AuxiliaryResourceType,
    resource_name: str = "",
) -> str:
    slug = AuxiliaryResourceType(resource_type).value
    suffix = f"-{resource_name.strip()}" if resource_name.strip() else ""
    return normalize_k8s_dns_label(f"sub-{slug}-{_require_non_empty(wl_app_name, 'wl_app_name')}{suffix}")


def build_ephemeral_pod_subscription_name(pod_kind: EphemeralPodKind, pod_name: str) -> str:
    return normalize_k8s_dns_label(
        f"sub-{EphemeralPodKind(pod_kind).value}-{_require_non_empty(pod_name, 'pod_name')}"
    )


def build_namespace_subscription_name(namespace: str) -> str:
    return normalize_k8s_dns_label(f"sub-ns-{_require_non_empty(namespace, 'namespace')}")


def build_namespace_subscription_labels() -> dict[str, str]:
    """构造联邦命名空间 Subscription 的 label（不带 wl-app-name，防止 env 清理链路误删命名空间）"""
    return {
        FEDERATION_MANAGED_BY_LABEL_KEY: FEDERATION_MANAGED_BY_VALUE,
        FEDERATION_SUB_CATEGORY_LABEL_KEY: SubscriptionCategory.NAMESPACE.value,
    }


def build_subscription_labels(
    scope: SubscriptionOwnerScope,
    category: SubscriptionCategory,
    *,
    resource_type: str = "",
) -> dict[str, str]:
    cat = SubscriptionCategory(category)
    if cat == SubscriptionCategory.NAMESPACE:
        raise ValueError("Use build_namespace_subscription_labels for Namespace Subscription")
    labels = {
        FEDERATION_MANAGED_BY_LABEL_KEY: FEDERATION_MANAGED_BY_VALUE,
        BKAPP_CODE_ANNO_KEY: scope.app_code,
        MODULE_NAME_ANNO_KEY: scope.module_name,
        ENVIRONMENT_ANNO_KEY: scope.environment,
        WLAPP_NAME_ANNO_KEY: scope.wl_app_name,
        FEDERATION_SUB_CATEGORY_LABEL_KEY: cat.value,
    }
    if resource_type:
        labels[FEDERATION_SUB_RESOURCE_TYPE_LABEL_KEY] = resource_type
    return labels


def build_env_subscription_selector_labels(
    wl_app_name: str,
    *,
    category: SubscriptionCategory | None = None,
    resource_type: str = "",
) -> dict[str, str]:
    """构造按 env（wl_app）批量查询/清理平台自管 Subscription 的 label dict"""
    labels = {
        FEDERATION_MANAGED_BY_LABEL_KEY: FEDERATION_MANAGED_BY_VALUE,
        WLAPP_NAME_ANNO_KEY: wl_app_name,
    }
    if category is not None:
        labels[FEDERATION_SUB_CATEGORY_LABEL_KEY] = SubscriptionCategory(category).value
    if resource_type:
        labels[FEDERATION_SUB_RESOURCE_TYPE_LABEL_KEY] = resource_type
    return labels


def _normalize_target_cluster_names(target_cluster_names: Sequence[str]) -> list[str]:
    targets = [c.strip() for c in target_cluster_names]
    if any(not c for c in targets):
        raise ValueError("target_cluster_names must not contain empty values")
    return list(dict.fromkeys(targets))


def _build_subscriber(targets: Sequence[str]) -> Subscriber:
    if not targets:
        return Subscriber()
    return Subscriber(
        clusterAffinity=ClusterAffinity(
            matchExpressions=[
                ClusterAffinityExpression(key=CLUSTERNET_CLUSTER_NAME_LABEL_KEY, values=list(targets)),
            ]
        )
    )


def build_subscription(
    *,
    name: str,
    namespace: str,
    scope: SubscriptionOwnerScope,
    category: SubscriptionCategory,
    feeds: Sequence[SubscriptionFeed],
    target_cluster_names: Sequence[str] = (),
    scheduling_strategy: FederationSchedulingStrategy = FederationSchedulingStrategy.REPLICATION,
    resource_type: str = "",
) -> Subscription:
    """构造符合平台约束的应用级 Clusternet Subscription"""
    cat = SubscriptionCategory(category)
    strategy = FederationSchedulingStrategy(scheduling_strategy)

    if cat == SubscriptionCategory.NAMESPACE:
        raise ValueError("Use build_namespace_subscription for Namespace Subscription")
    if not feeds:
        raise ValueError("Subscription feeds must not be empty")
    if cat != SubscriptionCategory.BKAPP and strategy != FederationSchedulingStrategy.REPLICATION:
        raise ValueError(f"Only BkApp Subscription may use {strategy.value}; {cat.value} must use Replication")

    targets = _normalize_target_cluster_names(target_cluster_names)
    if cat == SubscriptionCategory.EPHEMERAL_POD and len(targets) != 1:
        raise ValueError("Ephemeral pod Subscription must target exactly 1 member cluster")

    return Subscription(
        metadata=SubscriptionMetadata(
            name=name,
            namespace=namespace,
            labels=build_subscription_labels(scope, cat, resource_type=resource_type),
        ),
        spec=SubscriptionSpec(
            schedulingStrategy=strategy.value,
            subscribers=[_build_subscriber(targets)],
            feeds=list(feeds),
        ),
    )


def build_namespace_subscription(
    *,
    namespace: str,
    target_cluster_names: Sequence[str] = (),
    subscription_namespace: str = "default",
    name: str = "",
) -> Subscription:
    """构造下发 v1/Namespace 到成员集群的 Clusternet Subscription"""
    target_ns = _require_non_empty(namespace, "namespace")
    targets = _normalize_target_cluster_names(target_cluster_names)
    sub_name = name.strip() or build_namespace_subscription_name(target_ns)
    return Subscription(
        metadata=SubscriptionMetadata(
            name=sub_name,
            namespace=subscription_namespace,
            labels=build_namespace_subscription_labels(),
        ),
        spec=SubscriptionSpec(
            schedulingStrategy=FederationSchedulingStrategy.REPLICATION.value,
            subscribers=[_build_subscriber(targets)],
            feeds=[SubscriptionFeed(apiVersion="v1", kind="Namespace", name=target_ns)],
        ),
    )
