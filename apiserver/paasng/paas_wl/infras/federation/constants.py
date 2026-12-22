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
    CLUSTERS_V1BETA1 = "clusters.clusternet.io/v1beta1"
    APPS_V1ALPHA1 = "apps.clusternet.io/v1alpha1"


class FederationSchedulingStrategy(StrStructuredEnum):
    REPLICATION = EnumField("Replication", label=_("全量复制"))
    DIVIDING = EnumField("Dividing", label=_("副本拆分"))


# BCS / Clusternet standard annotations & labels
POD_CLUSTER_ID_ANNO_KEY = "bkbcs.tencent.com/cluster-id"
CLUSTERNET_CLUSTER_NAME_LABEL_KEY = "clusters.clusternet.io/cluster-name"
CLUSTERNET_CLUSTER_ID_LABEL_KEY = "clusters.clusternet.io/cluster-id"
CLUSTERNET_SUBS_UID_LABEL_KEY = "apps.clusternet.io/subs.uid"

# Platform-managed Subscription labels (app/module/env/wl_app reuse cnative.specs.constants)
FEDERATION_MANAGED_BY_LABEL_KEY = "app.kubernetes.io/managed-by"
FEDERATION_MANAGED_BY_VALUE = "bk-paas3"
FEDERATION_SUB_CATEGORY_LABEL_KEY = "bkapp.paas.bk.tencent.com/subscription-category"
FEDERATION_SUB_RESOURCE_TYPE_LABEL_KEY = "bkapp.paas.bk.tencent.com/subscription-resource-type"


class SubscriptionCategory(StrStructuredEnum):
    """按代码约束区分的 4 类 Subscription：

    - BKAPP: 主资源，唯一允许 Dividing 策略，部署等待器仅追踪该 Sub 下的 Description
    - AUXILIARY: 附属资源，必须 Replication；按资源类型独立 Sub（不共用 feeds，避免部署与部署外域名/证书操作并发冲突，且删 Sub 即可级联清理子集群资源，不受空 feeds 限制）
    - EPHEMERAL_POD: 构建/Hook 一次性 Pod 临时 Sub，强制单目标集群，执行完即删
    - NAMESPACE: 命名空间下发 Sub，不打 wl-app-name 标签，防止环境清理按标签删 Sub 时误删命名空间
    """

    BKAPP = "bkapp"
    AUXILIARY = "auxiliary"
    EPHEMERAL_POD = "ephemeral-pod"
    NAMESPACE = "namespace"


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
    # 独立域名 HTTPS 证书 Secret（部署外增删域名/证书时实时同步与清理）
    DOMAIN_TLS = "domain-tls"
    # BkLogConfig CRD（自定义日志采集规则关闭或删除时清理）
    BK_LOG_CONFIG = "bklog"
    # ServiceMonitor CRD（应用指标采集关闭时清理）
    SERVICE_MONITOR = "svc-monitor"


class EphemeralPodKind(StrStructuredEnum):
    """经临时单集群 Subscription 执行的一次性 Pod 类型"""

    SLUGBUILDER = "slugbuilder"
    PRE_RELEASE_HOOK = "hook"
