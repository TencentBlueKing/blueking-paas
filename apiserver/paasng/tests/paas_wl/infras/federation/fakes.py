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

from typing import Literal, Sequence

from paas_wl.infras.federation.namespace import (
    FederationNamespaceNotReadyError,
    FederationNamespaceProvisioner,
    NamespaceProvisionResult,
)
from paas_wl.infras.federation.topology import (
    FederationMemberMetadata,
    FederationTopology,
    FederationTopologyProvider,
    ManagedClusterStatus,
)


class FakeFederationTopologyProvider(FederationTopologyProvider):
    """供单测复用的内存联邦拓扑假实现"""

    def __init__(self, topologies: Sequence[FederationTopology] = ()):
        self._topologies: dict[str, FederationTopology] = {t.cluster_name: t for t in topologies}

    def get_member_metadata_list(self, cluster_name: str) -> list[FederationMemberMetadata]:
        return list(self.get_topology(cluster_name).members)

    def list_managed_clusters(self, cluster_name: str) -> list[ManagedClusterStatus]:
        return list(self.get_topology(cluster_name).managed_clusters)

    def get_topology(self, cluster_name: str) -> FederationTopology:
        return self._topologies[cluster_name]


class FakeFederationNamespaceProvisioner(FederationNamespaceProvisioner):
    """供单测复用的联邦命名空间假实现（支持 auto_create / require_precreated 两种模式）"""

    def __init__(self, mode: Literal["auto_create", "require_precreated"] = "auto_create"):
        self.mode = mode
        self._namespaces: dict[tuple[str, str], list[str]] = {}

    def precreate_namespace(self, cluster_name: str, namespace: str, cluster_range: Sequence[str] = ()) -> None:
        self._namespaces[(cluster_name, namespace)] = [c.strip() for c in cluster_range if c.strip()]

    def ensure_namespace(
        self,
        cluster_name: str,
        namespace: str,
        target_clusters: Sequence[str] = (),
        *,
        timeout_seconds: int = 30,
    ) -> NamespaceProvisionResult:
        key = (cluster_name, namespace)
        targets = [c.strip() for c in target_clusters if c.strip()]

        if self.mode == "require_precreated":
            if key not in self._namespaces:
                raise FederationNamespaceNotReadyError(f"Namespace {namespace!r} not ready on {cluster_name!r}")
            existing = self._namespaces[key]
            missing = [c for c in targets if c.lower() not in {e.lower() for e in existing}]
            if missing:
                raise FederationNamespaceNotReadyError(f"Namespace {namespace!r} missing clusters: {missing}")
            return NamespaceProvisionResult(namespace=namespace, created=False, cluster_range=list(existing))

        if key in self._namespaces:
            existing = self._namespaces[key]
            existing_lower = {e.lower() for e in existing}
            for target in targets:
                if target.lower() not in existing_lower:
                    existing.append(target)
                    existing_lower.add(target.lower())
            return NamespaceProvisionResult(namespace=namespace, created=False, cluster_range=list(existing))

        self._namespaces[key] = targets
        return NamespaceProvisionResult(namespace=namespace, created=True, cluster_range=list(targets))
