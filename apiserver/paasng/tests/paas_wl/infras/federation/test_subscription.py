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

import re

import pytest

from paas_wl.infras.federation.constants import (
    DeletableAuxiliaryType,
    EphemeralPodKind,
    FederationSchedulingStrategy,
    SubscriptionCategory,
)
from paas_wl.infras.federation.subscription import (
    K8S_NAME_MAX_LENGTH,
    SubscriptionFeed,
    SubscriptionOwnerScope,
    build_bkapp_subscription_name,
    build_deletable_auxiliary_subscription_name,
    build_env_subscription_selector_labels,
    build_ephemeral_pod_subscription_name,
    build_namespace_subscription_manifest,
    build_namespace_subscription_name,
    build_permanent_auxiliary_subscription_name,
    build_subscription_labels,
    build_subscription_manifest,
    normalize_k8s_dns_label,
)

DNS_1123_RE = re.compile(r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")
SCOPE = SubscriptionOwnerScope(
    app_code="demo_app", module_name="default", environment="stag", wl_app_name="bkapp-demo_app-stag"
)


def test_subscription_names_are_valid_unique_and_collision_safe():
    wl = "bkapp-" + "a" * 50 + "-stag"
    names = [
        build_bkapp_subscription_name("bkapp-foo_bar-stag"),
        build_bkapp_subscription_name("bkapp-foo-bar-stag"),
        build_permanent_auxiliary_subscription_name(wl),
        *(build_deletable_auxiliary_subscription_name(wl, t) for t in DeletableAuxiliaryType),
        build_deletable_auxiliary_subscription_name(wl, DeletableAuxiliaryType.MOUNT_CONFIGMAP, "cm-a"),
        build_deletable_auxiliary_subscription_name(wl, DeletableAuxiliaryType.MOUNT_CONFIGMAP, "cm-b"),
        build_ephemeral_pod_subscription_name(EphemeralPodKind.SLUGBUILDER, "slug-1"),
        build_ephemeral_pod_subscription_name(EphemeralPodKind.PRE_RELEASE_HOOK, "hook-1"),
        build_namespace_subscription_name("bkapp-demo-stag"),
    ]
    assert len(set(names)) == len(names)
    assert all(DNS_1123_RE.match(name) for name in names)
    assert all(len(name) <= K8S_NAME_MAX_LENGTH for name in names)
    # Deterministic truncation for long identifiers
    assert normalize_k8s_dns_label(f"sub-bkapp-{wl}") == normalize_k8s_dns_label(f"sub-bkapp-{wl}")

    with pytest.raises(ValueError, match="must not be empty"):
        build_bkapp_subscription_name("   ")


def test_env_selector_matches_ownership_labels():
    labels = build_subscription_labels(
        SCOPE,
        SubscriptionCategory.DELETABLE_AUXILIARY,
        resource_type=DeletableAuxiliaryType.DOMAIN_GROUP_MAPPING.value,
    )
    assert labels["app.kubernetes.io/managed-by"] == "bk-paas3"
    assert labels["bkapp.paas.bk.tencent.com/code"] == "demo_app"
    assert labels["bkapp.paas.bk.tencent.com/wl-app-name"] == SCOPE.wl_app_name
    selector = build_env_subscription_selector_labels(
        SCOPE.wl_app_name,
        category=SubscriptionCategory.DELETABLE_AUXILIARY,
        resource_type=DeletableAuxiliaryType.DOMAIN_GROUP_MAPPING.value,
    )
    assert selector.items() <= labels.items()


def test_subscription_manifest_invariants():
    feed = SubscriptionFeed(api_version="paas.bk.tencent.com/v1alpha2", kind="BkApp", name="demo", namespace="ns-1")

    # BkApp Sub 允许 Dividing
    bkapp_sub = build_subscription_manifest(
        name=build_bkapp_subscription_name(SCOPE.wl_app_name),
        namespace="ns-1",
        scope=SCOPE,
        category=SubscriptionCategory.BKAPP,
        feeds=[feed],
        target_cluster_names=["bcs-k8s-10001", "bcs-k8s-10002"],
        scheduling_strategy=FederationSchedulingStrategy.DIVIDING,
    )
    assert bkapp_sub["spec"]["schedulingStrategy"] == "Dividing"
    assert bkapp_sub["spec"]["feeds"] == [feed.to_manifest()]

    # 非 BkApp Sub 禁止 Dividing
    with pytest.raises(ValueError, match="must use Replication"):
        build_subscription_manifest(
            name="sub-aux",
            namespace="ns-1",
            scope=SCOPE,
            category=SubscriptionCategory.DELETABLE_AUXILIARY,
            feeds=[feed],
            scheduling_strategy=FederationSchedulingStrategy.DIVIDING,
        )

    # 一次性 Pod Sub 强制单目标集群
    with pytest.raises(ValueError, match="exactly 1 member cluster"):
        build_subscription_manifest(
            name="sub-hook-1",
            namespace="ns-1",
            scope=SCOPE,
            category=SubscriptionCategory.EPHEMERAL_POD,
            feeds=[SubscriptionFeed(api_version="v1", kind="Pod", name="hook-1", namespace="ns-1")],
            target_cluster_names=["bcs-k8s-10001", "bcs-k8s-10002"],
        )

    # Namespace Sub 必须走专用构造器，且禁止空 feeds
    with pytest.raises(ValueError, match="build_namespace_subscription_manifest"):
        build_subscription_manifest(
            name="sub-ns-1",
            namespace="default",
            scope=SCOPE,
            category=SubscriptionCategory.NAMESPACE,
            feeds=[SubscriptionFeed(api_version="v1", kind="Namespace", name="ns-1")],
        )

    with pytest.raises(ValueError, match="must not be empty"):
        build_subscription_manifest(
            name="sub-empty",
            namespace="ns-1",
            scope=SCOPE,
            category=SubscriptionCategory.BKAPP,
            feeds=[],
        )

    # 未指定目标集群时 clusterAffinity 为空 dict（匹配联邦内全部成员）
    all_clusters_sub = build_subscription_manifest(
        name=build_permanent_auxiliary_subscription_name(SCOPE.wl_app_name),
        namespace="ns-1",
        scope=SCOPE,
        category=SubscriptionCategory.PERMANENT_AUXILIARY,
        feeds=[SubscriptionFeed(api_version="v1", kind="Secret", name="img-cred", namespace="ns-1")],
    )
    assert all_clusters_sub["spec"]["subscribers"] == [{"clusterAffinity": {}}]


def test_namespace_subscription_manifest_isolated_from_env_cleanup():
    ns_sub = build_namespace_subscription_manifest(
        namespace="bkapp-demo-stag",
        target_cluster_names=["bcs-k8s-10001", "bcs-k8s-10002"],
    )
    assert ns_sub["metadata"]["name"] == "sub-ns-bkapp-demo-stag"
    assert ns_sub["metadata"]["namespace"] == "default"
    assert ns_sub["spec"]["schedulingStrategy"] == "Replication"
    # Cluster-scoped feed must not include an empty namespace field
    assert ns_sub["spec"]["feeds"] == [{"apiVersion": "v1", "kind": "Namespace", "name": "bkapp-demo-stag"}]

    # Env cleanup selector must never match Namespace Subscription labels
    env_selector = build_env_subscription_selector_labels(SCOPE.wl_app_name)
    assert not (env_selector.items() <= ns_sub["metadata"]["labels"].items())
