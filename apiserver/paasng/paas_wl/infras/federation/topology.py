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

"""联邦集群拓扑抽象与运行态 ManagedCluster 解析。

在 BCS 联邦架构下，PaaS 只连接 entry 集群而不直连成员集群，集群拓扑由两部分拼合而成：
- 配置态（FederationMemberMetadata）：录入联邦集群时在 PaaS DB 维护的成员业务字段
  （bcs_cluster_id / bcs_project_id / bk_biz_id），这些字段无法从 entry 查到，供 Web Console 与监控告警使用。
- 运行态（ManagedClusterStatus）：实时经 entry 读取 Clusternet ManagedCluster 得到的健康与心跳摘要。
- FederationTopology：按 bcs_cluster_id 关联配置态与运行态的统一视图，上层通过 FederationTopologyProvider 获取。
"""

import re
from abc import ABC, abstractmethod
from collections.abc import Mapping
from datetime import datetime
from typing import Any

import arrow
from attrs import Factory, define

from paas_wl.infras.federation.constants import (
    CLUSTERNET_CLUSTER_ID_LABEL_KEY,
    CLUSTERNET_CLUSTER_NAME_LABEL_KEY,
    ClusternetApiVersion,
    FederationSchedulingStrategy,
)
from paas_wl.infras.resources.base import crd
from paas_wl.infras.resources.base.base import EnhancedApiClient
from paasng.utils.dictx import get_items

_BCS_CLUSTER_ID_RE = re.compile(r"^BCS-[A-Z0-9]+-[A-Z0-9-]+$", re.IGNORECASE)


def _resolve_bcs_cluster_id(cluster_name: str) -> str:
    """从 ManagedCluster 的 cluster-name label / metadata.name 规范化提取 BCS Cluster ID"""
    candidate = cluster_name.strip()
    return candidate.upper() if _BCS_CLUSTER_ID_RE.match(candidate) else ""


def _parse_k8s_timestamp(raw: Any) -> datetime | None:
    """复用 arrow 解析 K8s RFC3339 时间戳为 UTC datetime，非法值返回 None"""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return arrow.get(raw.strip()).to("utc").datetime
    except (ValueError, arrow.parser.ParserError):
        return None


@define
class FederationMemberMetadata:
    """成员集群轻量业务元数据（仅存 entry 查不到的业务维度字段，不存 managed_cluster_name）"""

    bcs_cluster_id: str
    bcs_project_id: str = ""
    bk_biz_id: str = ""


@define
class ManagedClusterStatus:
    """运行态经 entry 读取的 Clusternet ManagedCluster 摘要"""

    name: str
    namespace: str
    cluster_id: str = ""
    apiserver_url: str = ""
    bcs_cluster_id: str = ""
    is_ready: bool = False
    heartbeat_frequency_seconds: int = 0
    last_observed_time: datetime | None = None
    labels: dict[str, str] = Factory(dict)

    def matches_bcs_cluster_id(self, bcs_cluster_id: str) -> bool:
        target = bcs_cluster_id.strip().lower()
        if not target:
            return False
        return self.bcs_cluster_id.lower() == target or self.name.lower() == target


@define
class FederationTopology:
    """联邦集群拓扑：配置态成员元数据 + 运行态 ManagedCluster 列表"""

    cluster_name: str
    members: list[FederationMemberMetadata] = Factory(list)
    managed_clusters: list[ManagedClusterStatus] = Factory(list)
    scheduling_strategy: FederationSchedulingStrategy = FederationSchedulingStrategy.REPLICATION

    def get_member_metadata(self, bcs_cluster_id: str) -> FederationMemberMetadata | None:
        target = bcs_cluster_id.strip().lower()
        if not target:
            return None
        return next((m for m in self.members if m.bcs_cluster_id.lower() == target), None)

    def find_managed_cluster(self, bcs_cluster_id: str) -> ManagedClusterStatus | None:
        return next((mc for mc in self.managed_clusters if mc.matches_bcs_cluster_id(bcs_cluster_id)), None)


def parse_managed_cluster(raw: Any) -> ManagedClusterStatus:
    """将 Clusternet ManagedCluster（ResourceInstance 或 dict）解析为 ManagedClusterStatus"""
    data = raw.to_dict() if hasattr(raw, "to_dict") else raw
    if not isinstance(data, Mapping):
        data = {}
    else:
        data = dict(data)

    raw_labels = get_items(data, "metadata.labels")
    labels = {str(k): str(v) for k, v in raw_labels.items()} if isinstance(raw_labels, Mapping) else {}

    cluster_name_label = labels.get(CLUSTERNET_CLUSTER_NAME_LABEL_KEY, "")
    name = str(get_items(data, "metadata.name") or cluster_name_label or "")
    conditions = get_items(data, "status.conditions") or []
    is_ready = any(
        isinstance(c, Mapping) and c.get("type") == "Ready" and str(c.get("status")) == "True" for c in conditions
    )
    raw_freq = get_items(data, "status.heartbeatFrequencySeconds")

    return ManagedClusterStatus(
        name=name,
        namespace=str(get_items(data, "metadata.namespace") or name),
        cluster_id=str(get_items(data, "spec.clusterId") or labels.get(CLUSTERNET_CLUSTER_ID_LABEL_KEY) or ""),
        apiserver_url=str(get_items(data, "status.apiserverURL") or ""),
        bcs_cluster_id=_resolve_bcs_cluster_id(cluster_name_label or name),
        is_ready=is_ready,
        heartbeat_frequency_seconds=(
            int(raw_freq) if isinstance(raw_freq, (int, float)) and not isinstance(raw_freq, bool) else 0
        ),
        last_observed_time=_parse_k8s_timestamp(get_items(data, "status.lastObservedTime")),
        labels=labels,
    )


def list_managed_clusters_by_client(client: EnhancedApiClient) -> list[ManagedClusterStatus]:
    """经 entry 客户端列出所有 ManagedCluster"""
    items = crd.ManagedCluster(client, api_version=ClusternetApiVersion.CLUSTERS_V1BETA1.value).ops_batch.list().items
    return [parse_managed_cluster(item) for item in items]


class FederationTopologyProvider(ABC):
    """联邦拓扑与成员元数据查询接口"""

    @abstractmethod
    def get_member_metadata_list(self, cluster_name: str) -> list[FederationMemberMetadata]: ...

    @abstractmethod
    def list_managed_clusters(self, cluster_name: str) -> list[ManagedClusterStatus]: ...

    @abstractmethod
    def get_topology(self, cluster_name: str) -> FederationTopology: ...
