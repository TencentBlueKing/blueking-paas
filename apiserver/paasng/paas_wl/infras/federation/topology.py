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

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from attrs import Factory, define

from paas_wl.infras.federation.constants import (
    CLUSTERNET_CLUSTER_ID_LABEL_KEY,
    CLUSTERNET_CLUSTER_NAME_LABEL_KEY,
    ClusternetApiVersion,
    FederationSchedulingStrategy,
)
from paas_wl.infras.federation.utils import extract_bcs_cluster_id, parse_rfc3339_utc, to_k8s_dict
from paas_wl.infras.resources.base import crd
from paas_wl.infras.resources.base.base import EnhancedApiClient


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
        if self.bcs_cluster_id.lower() == target or self.name.lower() == target:
            return True
        path_segments = [seg.lower() for seg in urlparse(self.apiserver_url).path.split("/") if seg]
        return target in path_segments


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
    """将 Clusternet ManagedCluster（dict 或 ResourceInstance）解析为 ManagedClusterStatus"""
    data = to_k8s_dict(raw)
    metadata = to_k8s_dict(data.get("metadata"))
    spec = to_k8s_dict(data.get("spec"))
    status = to_k8s_dict(data.get("status"))
    labels = {str(k): str(v) for k, v in to_k8s_dict(metadata.get("labels")).items()}

    name = str(metadata.get("name") or labels.get(CLUSTERNET_CLUSTER_NAME_LABEL_KEY) or "")
    apiserver_url = str(status.get("apiserverURL") or "")
    is_ready = any(
        to_k8s_dict(c).get("type") == "Ready" and str(to_k8s_dict(c).get("status")) == "True"
        for c in (status.get("conditions") or [])
    )
    raw_freq = status.get("heartbeatFrequencySeconds")

    return ManagedClusterStatus(
        name=name,
        namespace=str(metadata.get("namespace") or name),
        cluster_id=str(spec.get("clusterId") or labels.get(CLUSTERNET_CLUSTER_ID_LABEL_KEY) or ""),
        apiserver_url=apiserver_url,
        bcs_cluster_id=extract_bcs_cluster_id(apiserver_url, name),
        is_ready=is_ready,
        heartbeat_frequency_seconds=(
            int(raw_freq) if isinstance(raw_freq, (int, float)) and not isinstance(raw_freq, bool) else 0
        ),
        last_observed_time=parse_rfc3339_utc(status.get("lastObservedTime")),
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
