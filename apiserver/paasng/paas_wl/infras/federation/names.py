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

"""Clusternet Subscription 命名构造规范"""

from paas_wl.infras.federation.constants import AuxiliaryResourceType, EphemeralPodKind
from paas_wl.utils.text import normalize_k8s_dns_label


def require_non_empty(value: str, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} must not be empty")
    return stripped


def build_bkapp_subscription_name(wl_app_name: str) -> str:
    return normalize_k8s_dns_label(f"sub-bkapp-{require_non_empty(wl_app_name, 'wl_app_name')}")


def build_auxiliary_subscription_name(
    wl_app_name: str,
    resource_type: AuxiliaryResourceType,
    resource_name: str = "",
) -> str:
    slug = AuxiliaryResourceType(resource_type).value
    suffix = f"-{resource_name.strip()}" if resource_name.strip() else ""
    return normalize_k8s_dns_label(f"sub-{slug}-{require_non_empty(wl_app_name, 'wl_app_name')}{suffix}")


def build_ephemeral_pod_subscription_name(pod_kind: EphemeralPodKind, pod_name: str) -> str:
    return normalize_k8s_dns_label(f"sub-{EphemeralPodKind(pod_kind).value}-{require_non_empty(pod_name, 'pod_name')}")


def build_namespace_subscription_name(namespace: str) -> str:
    return normalize_k8s_dns_label(f"sub-ns-{require_non_empty(namespace, 'namespace')}")
