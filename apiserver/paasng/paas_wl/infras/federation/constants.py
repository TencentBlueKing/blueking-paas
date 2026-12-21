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
HOST_NS_CLUSTER_RANGE_ANNO_KEY = "federation.bkbcs.tencent.com/cluster-range"
CLUSTERNET_CLUSTER_NAME_LABEL_KEY = "clusters.clusternet.io/cluster-name"
CLUSTERNET_CLUSTER_ID_LABEL_KEY = "clusters.clusternet.io/cluster-id"
CLUSTERNET_SUBS_UID_LABEL_KEY = "apps.clusternet.io/subs.uid"

# Platform-managed Subscription ownership labels
FEDERATION_MANAGED_BY_LABEL_KEY = "paas.bk.tencent.com/managed-by"
FEDERATION_MANAGED_BY_VALUE = "bk-paas"
FEDERATION_APP_CODE_LABEL_KEY = "paas.bk.tencent.com/app-code"
FEDERATION_MODULE_NAME_LABEL_KEY = "paas.bk.tencent.com/module-name"
FEDERATION_ENVIRONMENT_LABEL_KEY = "paas.bk.tencent.com/environment"
FEDERATION_WL_APP_NAME_LABEL_KEY = "paas.bk.tencent.com/wl-app-name"
FEDERATION_SUB_CATEGORY_LABEL_KEY = "paas.bk.tencent.com/subscription-category"
FEDERATION_SUB_RESOURCE_TYPE_LABEL_KEY = "paas.bk.tencent.com/subscription-resource-type"


class SubscriptionCategory(StrStructuredEnum):
    """三类应用级 Subscription + 一次性 Pod 临时 Sub + 联邦命名空间 Sub"""

    BKAPP = "bkapp"
    PERMANENT_AUXILIARY = "permanent-auxiliary"
    DELETABLE_AUXILIARY = "deletable-auxiliary"
    EPHEMERAL_POD = "ephemeral-pod"
    NAMESPACE = "namespace"


class DeletableAuxiliaryType(StrStructuredEnum):
    """7 类可单独删除的附属资源，每类按需独占 Subscription"""

    DOMAIN_GROUP_MAPPING = "domain-group-mapping"
    SVC_DISC = "svc-disc"
    MOUNT_CONFIGMAP = "mount-cm"
    ADDONS_TLS = "addons-tls"
    DOMAIN_TLS = "domain-tls"
    BK_LOG_CONFIG = "bklog"
    SERVICE_MONITOR = "svc-monitor"


class EphemeralPodKind(StrStructuredEnum):
    SLUGBUILDER = "slugbuilder"
    PRE_RELEASE_HOOK = "hook"
