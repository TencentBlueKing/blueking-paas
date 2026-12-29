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

"""Clusternet Subscription CRD 模型与构造器。

沿用 cnative/specs/crd 中 pydantic BaseModel + to_deployable() 的声明式 CRD 写法，
确保序列化与反序列化字段结构显式可见、类型可校验。
"""

from typing import Any, Literal, Sequence

from pydantic import BaseModel, Field

from paas_wl.infras.federation.constants import (
    CLUSTERNET_CLUSTER_NAME_LABEL_KEY,
    SUBSCRIPTION_CATEGORY_ALLOWED_KINDS,
    ClusternetApiVersion,
    FederationSchedulingStrategy,
    SubscriptionCategory,
)
from paas_wl.infras.federation.labels import (
    SubscriptionOwnerScope,
    build_namespace_subscription_labels,
    build_subscription_labels,
)
from paas_wl.infras.federation.names import build_namespace_subscription_name, require_non_empty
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
    feeds: list[SubscriptionFeed] = Field(..., min_items=1)


class Subscription(BaseModel):
    """Clusternet Subscription CRD 资源模型"""

    apiVersion: str = ClusternetApiVersion.APPS_V1ALPHA1.value
    kind: Literal["Subscription"] = "Subscription"
    metadata: SubscriptionMetadata
    spec: SubscriptionSpec

    def to_deployable(self) -> dict[str, Any]:
        """导出可下发的 K8s manifest（自动剔除 None 字段）"""
        return self.dict(exclude_none=True)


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
    category = SubscriptionCategory(category)
    strategy = FederationSchedulingStrategy(scheduling_strategy)

    if category == SubscriptionCategory.NAMESPACE:
        raise ValueError("Use build_namespace_subscription for Namespace Subscription")
    if not feeds:
        raise ValueError("Subscription feeds must not be empty")
    if category != SubscriptionCategory.BKAPP and strategy != FederationSchedulingStrategy.REPLICATION:
        raise ValueError(f"Only BkApp Subscription may use {strategy.value}; {category.value} must use Replication")

    allowed_kinds = SUBSCRIPTION_CATEGORY_ALLOWED_KINDS[category]
    invalid_kinds = [f.kind for f in feeds if f.kind not in allowed_kinds]
    if invalid_kinds:
        raise ValueError(
            f"Subscription category {category.value!r} does not allow feed kinds {invalid_kinds}; "
            f"allowed: {sorted(allowed_kinds)}"
        )

    targets = _normalize_target_cluster_names(target_cluster_names)
    if category == SubscriptionCategory.EPHEMERAL_POD and len(targets) != 1:
        raise ValueError("Ephemeral pod Subscription must target exactly 1 member cluster")

    return Subscription(
        metadata=SubscriptionMetadata(
            name=require_non_empty(name, "name"),
            namespace=require_non_empty(namespace, "namespace"),
            labels=build_subscription_labels(scope, category, resource_type=resource_type),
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
    target_ns = require_non_empty(namespace, "namespace")
    sub_ns = require_non_empty(subscription_namespace, "subscription_namespace")
    targets = _normalize_target_cluster_names(target_cluster_names)
    sub_name = normalize_k8s_dns_label(name) if name.strip() else build_namespace_subscription_name(target_ns)
    return Subscription(
        metadata=SubscriptionMetadata(
            name=sub_name,
            namespace=sub_ns,
            labels=build_namespace_subscription_labels(),
        ),
        spec=SubscriptionSpec(
            schedulingStrategy=FederationSchedulingStrategy.REPLICATION.value,
            subscribers=[_build_subscriber(targets)],
            feeds=[SubscriptionFeed(apiVersion="v1", kind="Namespace", name=target_ns)],
        ),
    )
