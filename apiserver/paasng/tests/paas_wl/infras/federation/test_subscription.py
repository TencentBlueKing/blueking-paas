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
from pydantic import ValidationError

from paas_wl.infras.federation.constants import (
    AuxiliaryResourceType,
    EphemeralPodKind,
    FederationSchedulingStrategy,
    SubscriptionCategory,
)
from paas_wl.infras.federation.labels import (
    SubscriptionOwnerScope,
    build_env_subscription_selector_labels,
    build_subscription_labels,
)
from paas_wl.infras.federation.names import (
    build_auxiliary_subscription_name,
    build_bkapp_subscription_name,
    build_ephemeral_pod_subscription_name,
    build_namespace_subscription_name,
)
from paas_wl.infras.federation.subscription import (
    Subscription,
    SubscriptionFeed,
    SubscriptionSpec,
    build_namespace_subscription,
    build_subscription,
)
from paas_wl.utils.text import DNS_SAFE_PATTERN, K8S_NAME_MAX_LENGTH, normalize_k8s_dns_label

DNS_1123_RE = re.compile(DNS_SAFE_PATTERN)
SCOPE = SubscriptionOwnerScope(
    app_code="demo_app", module_name="default", environment="stag", wl_app_name="bkapp-demo_app-stag"
)


def test_subscription_names_are_valid_unique_and_collision_safe():
    wl = "bkapp-" + "a" * 50 + "-stag"
    names = [
        build_bkapp_subscription_name("bkapp-foo_bar-stag"),
        build_bkapp_subscription_name("bkapp-foo-bar-stag"),
        *(build_auxiliary_subscription_name(wl, t) for t in AuxiliaryResourceType),
        build_auxiliary_subscription_name(wl, AuxiliaryResourceType.MOUNT_CONFIGMAP, "cm-a"),
        build_auxiliary_subscription_name(wl, AuxiliaryResourceType.MOUNT_CONFIGMAP, "cm-b"),
        build_auxiliary_subscription_name("bkapp-demo-stag", AuxiliaryResourceType.MOUNT_CONFIGMAP, "cm-a-b"),
        build_auxiliary_subscription_name("bkapp-demo-stag", AuxiliaryResourceType.MOUNT_CONFIGMAP, "cm-a--b"),
        build_ephemeral_pod_subscription_name(EphemeralPodKind.SLUGBUILDER, "slug-1"),
        build_ephemeral_pod_subscription_name(EphemeralPodKind.PRE_RELEASE_HOOK, "hook-1"),
        build_namespace_subscription_name("bkapp-demo-stag"),
    ]
    assert len(set(names)) == len(names)
    assert all(DNS_1123_RE.match(name) for name in names)
    assert all(len(name) <= K8S_NAME_MAX_LENGTH for name in names)
    assert normalize_k8s_dns_label(f"  SUB-BKAPP-{wl}  ") == normalize_k8s_dns_label(f"sub-bkapp-{wl}")
    assert build_ephemeral_pod_subscription_name(EphemeralPodKind.PRE_RELEASE_HOOK, "job-1") == (
        "sub-pre-release-hook-job-1"
    )

    with pytest.raises(ValueError, match="must not be empty"):
        build_bkapp_subscription_name("   ")


def test_env_selector_matches_ownership_labels():
    labels = build_subscription_labels(
        SCOPE,
        SubscriptionCategory.AUXILIARY,
        resource_type=AuxiliaryResourceType.DOMAIN_GROUP_MAPPING.value,
    )
    assert labels["app.kubernetes.io/managed-by"] == "bkpaas3"
    assert labels["bkapp.paas.bk.tencent.com/code"] == "demo_app"
    assert labels["bkapp.paas.bk.tencent.com/wl-app-name"] == SCOPE.wl_app_name
    selector = build_env_subscription_selector_labels(
        SCOPE.wl_app_name,
        category=SubscriptionCategory.AUXILIARY,
        resource_type=AuxiliaryResourceType.DOMAIN_GROUP_MAPPING.value,
    )
    assert selector.items() <= labels.items()

    with pytest.raises(ValueError, match="build_namespace_subscription_labels"):
        build_subscription_labels(SCOPE, SubscriptionCategory.NAMESPACE)

    with pytest.raises(ValueError, match="app_code must not be empty"):
        SubscriptionOwnerScope(app_code="  ", module_name="default", environment="stag", wl_app_name="bkapp-demo-stag")


def test_subscription_model_and_invariants():
    feed = SubscriptionFeed(apiVersion="paas.bk.tencent.com/v1alpha2", kind="BkApp", name="demo", namespace="ns-1")

    # BkApp Sub 允许 Dividing，且支持 to_deployable / parse_obj 往返
    bkapp_sub = build_subscription(
        name=build_bkapp_subscription_name(SCOPE.wl_app_name),
        namespace="ns-1",
        scope=SCOPE,
        category=SubscriptionCategory.BKAPP,
        feeds=[feed],
        target_cluster_names=["bcs-k8s-10001", "bcs-k8s-10002"],
        scheduling_strategy=FederationSchedulingStrategy.DIVIDING,
    )
    manifest = bkapp_sub.to_deployable()
    assert manifest["spec"]["schedulingStrategy"] == "Dividing"
    assert manifest["spec"]["feeds"] == [feed.dict(exclude_none=True)]
    assert Subscription.parse_obj(manifest) == bkapp_sub

    # 模型层也禁止空 feeds
    with pytest.raises(ValidationError):
        SubscriptionSpec(subscribers=[], feeds=[])

    # 非 BkApp Sub 禁止 Dividing
    secret_feed = SubscriptionFeed(apiVersion="v1", kind="Secret", name="img-cred", namespace="ns-1")
    with pytest.raises(ValueError, match="must use Replication"):
        build_subscription(
            name="sub-aux",
            namespace="ns-1",
            scope=SCOPE,
            category=SubscriptionCategory.AUXILIARY,
            feeds=[secret_feed],
            scheduling_strategy=FederationSchedulingStrategy.DIVIDING,
        )

    # category 与 feed.kind 不匹配时拒绝构造
    with pytest.raises(ValueError, match="does not allow feed kinds"):
        build_subscription(
            name="sub-wrong-kind",
            namespace="ns-1",
            scope=SCOPE,
            category=SubscriptionCategory.BKAPP,
            feeds=[secret_feed],
        )
    with pytest.raises(ValueError, match="does not allow feed kinds"):
        build_subscription(
            name="sub-aux-bkapp",
            namespace="ns-1",
            scope=SCOPE,
            category=SubscriptionCategory.AUXILIARY,
            feeds=[feed],
        )

    # 一次性 Pod Sub 强制单目标集群
    with pytest.raises(ValueError, match="exactly 1 member cluster"):
        build_subscription(
            name="sub-hook-1",
            namespace="ns-1",
            scope=SCOPE,
            category=SubscriptionCategory.EPHEMERAL_POD,
            feeds=[SubscriptionFeed(apiVersion="v1", kind="Pod", name="hook-1", namespace="ns-1")],
            target_cluster_names=["bcs-k8s-10001", "bcs-k8s-10002"],
        )

    # Namespace Sub 必须走专用构造器，且禁止空 feeds
    with pytest.raises(ValueError, match="build_namespace_subscription"):
        build_subscription(
            name="sub-ns-1",
            namespace="default",
            scope=SCOPE,
            category=SubscriptionCategory.NAMESPACE,
            feeds=[SubscriptionFeed(apiVersion="v1", kind="Namespace", name="ns-1")],
        )

    with pytest.raises(ValueError, match="must not be empty"):
        build_subscription(
            name="sub-empty",
            namespace="ns-1",
            scope=SCOPE,
            category=SubscriptionCategory.BKAPP,
            feeds=[],
        )

    # 空白目标集群禁止退化为全联邦，重复目标自动去重
    with pytest.raises(ValueError, match="empty values"):
        build_subscription(
            name="sub-blank-target",
            namespace="ns-1",
            scope=SCOPE,
            category=SubscriptionCategory.BKAPP,
            feeds=[feed],
            target_cluster_names=[" "],
        )
    with pytest.raises(ValueError, match="empty values"):
        build_namespace_subscription(namespace="bkapp-demo-stag", target_cluster_names=[" "])
    dedup_sub = build_namespace_subscription(
        namespace="bkapp-demo-stag",
        target_cluster_names=["bcs-k8s-10001", " bcs-k8s-10001 "],
    )
    assert dedup_sub.to_deployable()["spec"]["subscribers"][0]["clusterAffinity"]["matchExpressions"][0]["values"] == [
        "bcs-k8s-10001"
    ]

    # 未指定目标集群时 clusterAffinity 为空 dict（匹配联邦内全部成员）
    all_clusters_sub = build_subscription(
        name=build_auxiliary_subscription_name(SCOPE.wl_app_name, AuxiliaryResourceType.IMAGE_CREDENTIALS),
        namespace="ns-1",
        scope=SCOPE,
        category=SubscriptionCategory.AUXILIARY,
        feeds=[SubscriptionFeed(apiVersion="v1", kind="Secret", name="img-cred", namespace="ns-1")],
        resource_type=AuxiliaryResourceType.IMAGE_CREDENTIALS.value,
    )
    assert all_clusters_sub.to_deployable()["spec"]["subscribers"] == [{"clusterAffinity": {}}]


def test_namespace_subscription_isolated_from_env_cleanup():
    ns_sub = build_namespace_subscription(
        namespace="bkapp-demo-stag",
        target_cluster_names=["bcs-k8s-10001", "bcs-k8s-10002"],
    )
    manifest = ns_sub.to_deployable()
    assert manifest["metadata"]["name"] == "sub-ns-bkapp-demo-stag"
    assert manifest["metadata"]["namespace"] == "default"
    assert manifest["spec"]["schedulingStrategy"] == "Replication"
    # Cluster-scoped feed must not include an empty namespace field
    assert manifest["spec"]["feeds"] == [{"apiVersion": "v1", "kind": "Namespace", "name": "bkapp-demo-stag"}]

    # 自定义 name 同样经过 DNS-1123 规范化
    custom_sub = build_namespace_subscription(namespace="bkapp-demo-stag", name="Custom_Sub_Name")
    assert custom_sub.metadata.name == "custom0us0sub0us0name"

    # Env cleanup selector must never match Namespace Subscription labels
    env_selector = build_env_subscription_selector_labels(SCOPE.wl_app_name)
    assert not (env_selector.items() <= manifest["metadata"]["labels"].items())
