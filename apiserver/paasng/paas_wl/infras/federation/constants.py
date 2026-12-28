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

from blue_krill.data_types.enum import EnumField, StrStructuredEnum
from django.utils.translation import gettext_lazy as _


class ClusternetApiVersion(StrStructuredEnum):
    """Clusternet 各分组 CRD 对应的 apiVersion"""

    # 成员集群注册与健康状态管理资源：ManagedCluster
    CLUSTERS_V1BETA1 = "clusters.clusternet.io/v1beta1"
    # 联邦应用分发与同步状态回传资源：Subscription、Description
    APPS_V1ALPHA1 = "apps.clusternet.io/v1alpha1"


class FederationSchedulingStrategy(StrStructuredEnum):
    """Clusternet Subscription 的 spec.schedulingStrategy 调度策略

    - REPLICATION（全量复制）：将 spec.feeds 中的资源按原样（不修改副本数）完整下发到每一个匹配的成员集群；
      适用于无副本概念的附属资源（Secret / ConfigMap / DomainGroupMapping / BkLogConfig / ServiceMonitor）、
      Namespace、一次性 Pod，以及期望多集群各自运行完整副本数的应用部署。
    - DIVIDING（副本拆分）：由 Clusternet 调度器根据权重或集群容量将工作负载的 replicas 拆分成多份下发到各成员集群
      （所有成员集群的副本数之和等于总副本数）；本平台仅允许 BkApp 主资源使用该策略。
    """

    REPLICATION = EnumField("Replication", label=_("全量复制"))
    DIVIDING = EnumField("Dividing", label=_("副本拆分"))


# BCS / Clusternet standard annotations & labels
POD_CLUSTER_ID_ANNO_KEY = "bkbcs.tencent.com/cluster-id"
CLUSTERNET_CLUSTER_NAME_LABEL_KEY = "clusters.clusternet.io/cluster-name"
CLUSTERNET_CLUSTER_ID_LABEL_KEY = "clusters.clusternet.io/cluster-id"
CLUSTERNET_SUBS_UID_LABEL_KEY = "apps.clusternet.io/subs.uid"

# Platform-managed Subscription labels (app/module/env/wl_app reuse cnative.specs.constants)
FEDERATION_MANAGED_BY_LABEL_KEY = "app.kubernetes.io/managed-by"
FEDERATION_MANAGED_BY_VALUE = "bkpaas3"
FEDERATION_SUB_CATEGORY_LABEL_KEY = "bkapp.paas.bk.tencent.com/subscription-category"
FEDERATION_SUB_RESOURCE_TYPE_LABEL_KEY = "bkapp.paas.bk.tencent.com/subscription-resource-type"


class SubscriptionCategory(StrStructuredEnum):
    """按调度策略与生命周期区分的 4 类 Subscription。

    背景（Clusternet 核心概念）：
    - Subscription：联邦分发规则 CRD，声明「把哪些源资源按何种策略下发到哪些成员集群」；删除它会级联清理
      成员集群上的对应资源，Clusternet 也会为每个目标成员生成 Description 回传分发与运行状态。
    - feeds（spec.feeds）：Subscription 中待分发的源资源引用列表（apiVersion/kind/name/namespace），至少 1 项。

    分类设计：
    - BKAPP: 应用主资源，唯一允许使用 Dividing（按副本数拆分到各成员集群）的类别；
      部署就绪检测（WaitAppModelReady）也只追踪该 Sub 生成的 Description 状态。
    - AUXILIARY: 附属配置资源（Secret / ConfigMap / DomainGroupMapping / BkLogConfig 等）。
      1) 必须使用 Replication（全量复制）：附属资源没有副本概念，每个成员集群上的 Pod 都需要读到完整一份。
      2) 按资源类型各自独立建 Sub，而不合并到同一个共享 spec.feeds 的 Sub：
         - 避免并发写冲突：独立域名（DomainGroupMapping）会在部署流程之外被用户随时增删，而部署会同步更新
           挂载卷、服务发现、日志等资源；如果共用同一个 Subscription 的 spec.feeds，两条链路同时「读-改-写」
           会触发 resourceVersion 冲突或互相覆盖。
         - 避免空 feeds 限制：Clusternet 要求 Subscription.spec.feeds 至少包含 1 项，不允许置空；
           独立建 Sub 后，某类资源全部删除时可直接删除对应 Sub，由 Clusternet 级联清理子集群资源。
    - EPHEMERAL_POD: 构建 / Pre-Release Hook 一次性 Pod 的临时 Sub，强制单目标集群执行，结束后即删。
    - NAMESPACE: 联邦命名空间下发 Sub，不打 wl-app-name 标签，避免环境清理按标签批量删 Sub 时误删命名空间。
    """

    BKAPP = "bkapp"
    AUXILIARY = "auxiliary"
    EPHEMERAL_POD = "ephemeral-pod"
    NAMESPACE = "namespace"


SUBSCRIPTION_CATEGORY_ALLOWED_KINDS: dict[SubscriptionCategory, frozenset[str]] = {
    SubscriptionCategory.BKAPP: frozenset({"BkApp"}),
    SubscriptionCategory.AUXILIARY: frozenset(
        {"Secret", "ConfigMap", "DomainGroupMapping", "BkLogConfig", "ServiceMonitor"}
    ),
    SubscriptionCategory.EPHEMERAL_POD: frozenset({"Pod"}),
    SubscriptionCategory.NAMESPACE: frozenset({"Namespace"}),
}


class AuxiliaryResourceType(StrStructuredEnum):
    """应用环境的附属资源类型（每类按需独占 Subscription，增删互不干扰）"""

    # 镜像拉取凭证 Secret（随应用环境长期存在）
    IMAGE_CREDENTIALS = "image-cred"
    # DomainGroupMapping CRD（无暴露服务或独立域名全部移除时清理）
    DOMAIN_GROUP_MAPPING = "domain-group-mapping"
    # 服务发现 ConfigMap（未启用服务发现或清空配置时清理）
    SVC_DISC = "svc-disc"
    # 用户文件挂载卷 ConfigMap（按挂载卷粒度增删回收）
    MOUNT_CONFIGMAP = "mount-cm"
    # 增强服务 TLS 证书 Secret（解绑增强服务或关闭 TLS 时清理）
    ADDONS_TLS = "addons-tls"
    # BkLogConfig CRD（自定义日志采集规则关闭或删除时清理）
    BK_LOG_CONFIG = "bklog"
    # ServiceMonitor CRD（应用指标采集关闭时清理）
    SERVICE_MONITOR = "svc-monitor"


class EphemeralPodKind(StrStructuredEnum):
    """经临时单集群 Subscription 执行的一次性 Pod 类型"""

    SLUGBUILDER = "slugbuilder"
    PRE_RELEASE_HOOK = "pre-release-hook"
