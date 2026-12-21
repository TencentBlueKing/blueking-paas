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

from abc import ABC, abstractmethod
from typing import Mapping, Sequence

from attrs import Factory, define

from paas_wl.infras.federation.constants import HOST_NS_CLUSTER_RANGE_ANNO_KEY


class FederationNamespaceNotReadyError(Exception):
    """联邦命名空间不存在或未完成 cluster-range / 成员集群同步"""


@define
class NamespaceProvisionResult:
    namespace: str
    created: bool
    cluster_range: list[str] = Factory(list)


def parse_cluster_range_annotation(annotations: Mapping[str, str] | None) -> list[str]:
    """解析 Host 命名空间上的 federation.bkbcs.tencent.com/cluster-range 注解"""
    raw = (annotations or {}).get(HOST_NS_CLUSTER_RANGE_ANNO_KEY, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


class FederationNamespaceProvisioner(ABC):
    """联邦命名空间准备抽象（通过 entry 下发 Namespace + Subscription，同时兼容预建校验；实现必须跳过 wait_for_default_sa）"""

    @abstractmethod
    def ensure_namespace(
        self,
        cluster_name: str,
        namespace: str,
        target_clusters: Sequence[str] = (),
        *,
        timeout_seconds: int = 30,
    ) -> NamespaceProvisionResult: ...
