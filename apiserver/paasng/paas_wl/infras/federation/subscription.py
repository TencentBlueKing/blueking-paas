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

import hashlib
import re
from typing import Any, Sequence

from attrs import define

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
    ClusternetApiVersion,
    DeletableAuxiliaryType,
    EphemeralPodKind,
    FederationSchedulingStrategy,
    SubscriptionCategory,
)

K8S_NAME_MAX_LENGTH = 63
_HASH_LEN = 8
_DNS_INVALID_RE = re.compile(r"[^a-z0-9-]+")
_LABEL_INVALID_RE = re.compile(r"[^a-zA-Z0-9._-]+")


@define
class SubscriptionFeed:
    api_version: str
    kind: str
    name: str
    namespace: str = ""

    def to_manifest(self) -> dict[str, str]:
        manifest = {
            "apiVersion": self.api_version,
            "kind": self.kind,
            "name": self.name,
        }
        if self.namespace:
            manifest["namespace"] = self.namespace
        return manifest


@define
class SubscriptionOwnerScope:
    """平台自管 Subscription 的归属维度"""

    app_code: str
    module_name: str
    environment: str
    wl_app_name: str


def _truncate_with_hash(cleaned: str, raw: str, strip_chars: str) -> str:
    if len(cleaned) <= K8S_NAME_MAX_LENGTH:
        return cleaned
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:_HASH_LEN]  # noqa: S324
    prefix = cleaned[: K8S_NAME_MAX_LENGTH - _HASH_LEN - 1].rstrip(strip_chars)
    return f"{prefix}-{digest}"


def normalize_k8s_dns_label(raw: str) -> str:
    """将标识规范化为合法且确定性的 DNS-1123 名称（<= 63 字符，_ 转 0us0 防碰撞）"""
    cleaned = _DNS_INVALID_RE.sub("-", raw.strip().lower().replace("_", "0us0"))
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-")
    if not cleaned:
        raise ValueError("resource identifier must not be empty")
    return _truncate_with_hash(cleaned, raw, "-")


def normalize_k8s_label_value(raw: str) -> str:
    cleaned = _LABEL_INVALID_RE.sub("-", raw.strip()).strip("-_.")
    return _truncate_with_hash(cleaned, raw, "-_.") if cleaned else ""


def _require_non_empty(value: str, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} must not be empty")
    return stripped


def build_bkapp_subscription_name(wl_app_name: str) -> str:
    return normalize_k8s_dns_label(f"sub-bkapp-{_require_non_empty(wl_app_name, 'wl_app_name')}")


def build_permanent_auxiliary_subscription_name(wl_app_name: str) -> str:
    return normalize_k8s_dns_label(f"sub-aux-{_require_non_empty(wl_app_name, 'wl_app_name')}")


def build_deletable_auxiliary_subscription_name(
    wl_app_name: str,
    resource_type: DeletableAuxiliaryType,
    resource_name: str = "",
) -> str:
    slug = DeletableAuxiliaryType(resource_type).value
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
    labels = {
        FEDERATION_MANAGED_BY_LABEL_KEY: FEDERATION_MANAGED_BY_VALUE,
        BKAPP_CODE_ANNO_KEY: normalize_k8s_label_value(scope.app_code),
        MODULE_NAME_ANNO_KEY: normalize_k8s_label_value(scope.module_name),
        ENVIRONMENT_ANNO_KEY: normalize_k8s_label_value(scope.environment),
        WLAPP_NAME_ANNO_KEY: normalize_k8s_label_value(scope.wl_app_name),
        FEDERATION_SUB_CATEGORY_LABEL_KEY: SubscriptionCategory(category).value,
    }
    if resource_type:
        labels[FEDERATION_SUB_RESOURCE_TYPE_LABEL_KEY] = normalize_k8s_label_value(resource_type)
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
        WLAPP_NAME_ANNO_KEY: normalize_k8s_label_value(wl_app_name),
    }
    if category is not None:
        labels[FEDERATION_SUB_CATEGORY_LABEL_KEY] = SubscriptionCategory(category).value
    if resource_type:
        labels[FEDERATION_SUB_RESOURCE_TYPE_LABEL_KEY] = normalize_k8s_label_value(resource_type)
    return labels


def _build_cluster_affinity(targets: Sequence[str]) -> dict[str, Any]:
    if not targets:
        return {}
    return {
        "matchExpressions": [
            {"key": CLUSTERNET_CLUSTER_NAME_LABEL_KEY, "operator": "In", "values": list(targets)},
        ]
    }


def build_subscription_manifest(
    *,
    name: str,
    namespace: str,
    scope: SubscriptionOwnerScope,
    category: SubscriptionCategory,
    feeds: Sequence[SubscriptionFeed],
    target_cluster_names: Sequence[str] = (),
    scheduling_strategy: FederationSchedulingStrategy = FederationSchedulingStrategy.REPLICATION,
    resource_type: str = "",
) -> dict[str, Any]:
    """构造符合平台约束的应用级 Clusternet Subscription manifest"""
    cat = SubscriptionCategory(category)
    strategy = FederationSchedulingStrategy(scheduling_strategy)

    if cat == SubscriptionCategory.NAMESPACE:
        raise ValueError("Use build_namespace_subscription_manifest for Namespace Subscription")
    if not feeds:
        raise ValueError("Subscription feeds must not be empty")
    if cat != SubscriptionCategory.BKAPP and strategy != FederationSchedulingStrategy.REPLICATION:
        raise ValueError(f"Only BkApp Subscription may use {strategy.value}; {cat.value} must use Replication")

    targets = [c.strip() for c in target_cluster_names if c.strip()]
    if cat == SubscriptionCategory.EPHEMERAL_POD and len(targets) != 1:
        raise ValueError("Ephemeral pod Subscription must target exactly 1 member cluster")

    return {
        "apiVersion": ClusternetApiVersion.APPS_V1ALPHA1.value,
        "kind": "Subscription",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": build_subscription_labels(scope, cat, resource_type=resource_type),
        },
        "spec": {
            "schedulingStrategy": strategy.value,
            "subscribers": [{"clusterAffinity": _build_cluster_affinity(targets)}],
            "feeds": [feed.to_manifest() for feed in feeds],
        },
    }


def build_namespace_subscription_manifest(
    *,
    namespace: str,
    target_cluster_names: Sequence[str] = (),
    subscription_namespace: str = "default",
    name: str = "",
) -> dict[str, Any]:
    """构造下发 v1/Namespace 到成员集群的 Clusternet Subscription manifest"""
    target_ns = namespace.strip()
    if not target_ns:
        raise ValueError("namespace must not be empty")

    targets = [c.strip() for c in target_cluster_names if c.strip()]
    sub_name = name.strip() or build_namespace_subscription_name(target_ns)
    feed = SubscriptionFeed(api_version="v1", kind="Namespace", name=target_ns)
    return {
        "apiVersion": ClusternetApiVersion.APPS_V1ALPHA1.value,
        "kind": "Subscription",
        "metadata": {
            "name": sub_name,
            "namespace": subscription_namespace,
            "labels": build_namespace_subscription_labels(),
        },
        "spec": {
            "schedulingStrategy": FederationSchedulingStrategy.REPLICATION.value,
            "subscribers": [{"clusterAffinity": _build_cluster_affinity(targets)}],
            "feeds": [feed.to_manifest()],
        },
    }
