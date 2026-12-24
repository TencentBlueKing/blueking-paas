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

from datetime import datetime, timezone
from unittest import mock

from paas_wl.infras.federation.constants import ClusternetApiVersion
from paas_wl.infras.federation.topology import (
    FederationMemberMetadata,
    FederationTopology,
    list_managed_clusters_by_client,
    parse_managed_cluster,
)
from paas_wl.infras.resources.base import crd
from tests.paas_wl.infras.federation.fakes import FakeFederationTopologyProvider

SAMPLE_MCLS = {
    "metadata": {
        "name": "bcs-k8s-10001",
        "namespace": "bcs-k8s-10001",
        "labels": {
            "clusters.clusternet.io/cluster-alias-name": "uat",
            "clusters.clusternet.io/cluster-id": "58570d23-8c8f-42c7-994c-fe5b0cc33e62",
            "clusters.clusternet.io/cluster-name": "bcs-k8s-10001",
        },
    },
    "spec": {"clusterId": "58570d23-8c8f-42c7-994c-fe5b0cc33e62"},
    "status": {
        "apiserverURL": "https://bcs-api.example.com/clusters/BCS-K8S-10001/",
        "heartbeatFrequencySeconds": 180,
        "lastObservedTime": "2026-12-17T07:07:49Z",
        "conditions": [{"type": "Ready", "status": "True"}],
    },
}


def test_parse_managed_cluster_and_topology_lookup():
    mc = parse_managed_cluster(SAMPLE_MCLS)
    assert mc.name == "bcs-k8s-10001"
    assert mc.bcs_cluster_id == "BCS-K8S-10001"
    assert mc.is_ready is True
    assert mc.heartbeat_frequency_seconds == 180
    assert mc.last_observed_time == datetime(2026, 12, 17, 7, 7, 49, tzinfo=timezone.utc)
    assert mc.matches_bcs_cluster_id("BCS-K8S-10001")
    assert not mc.matches_bcs_cluster_id("BCS-K8S-10002")

    topology = FederationTopology(
        cluster_name="fed-entry",
        members=[FederationMemberMetadata(bcs_cluster_id="BCS-K8S-10001", bcs_project_id="proj-a")],
        managed_clusters=[mc],
    )
    provider = FakeFederationTopologyProvider([topology])
    assert provider.get_topology("fed-entry").find_managed_cluster("bcs-k8s-10001") is mc
    member = provider.get_topology("fed-entry").get_member_metadata("bcs-k8s-10001")
    assert member is not None
    assert member.bcs_project_id == "proj-a"


def test_parse_managed_cluster_edge_cases():
    class FakeResourceInstance:
        def to_dict(self):
            return {
                "metadata": {
                    "name": "bcs-k8s-10002",
                    "namespace": "bcs-k8s-10002",
                    "labels": {"clusters.clusternet.io/cluster-id": "uuid-from-label"},
                },
                "status": {
                    "apiserverURL": "https://bcs-api.example.com/clusters/entry/",
                    "heartbeatFrequencySeconds": True,
                    "lastObservedTime": "2026-02-30T07:07:49Z",
                    "conditions": [{"type": "Ready", "status": "False"}],
                },
            }

    mc = parse_managed_cluster(FakeResourceInstance())
    assert mc.bcs_cluster_id == "BCS-K8S-10002"
    assert mc.cluster_id == "uuid-from-label"
    assert not mc.matches_bcs_cluster_id("entry")
    assert mc.is_ready is False
    assert mc.heartbeat_frequency_seconds == 0
    assert mc.last_observed_time is None

    # 非 BCS 命名且无 cluster-name label 时，bcs_cluster_id 为空
    non_bcs = parse_managed_cluster({"metadata": {"name": "custom-member"}})
    assert non_bcs.bcs_cluster_id == ""


def test_list_managed_clusters_by_client_and_crd_kinds():
    assert crd.ManagedCluster.kind == "ManagedCluster"
    assert crd.Subscription.kind == "Subscription"
    assert crd.Description.kind == "Description"

    fake_client = mock.MagicMock()
    with mock.patch("paas_wl.infras.federation.topology.crd.ManagedCluster") as mock_crd_cls:
        mock_crd_cls.return_value.ops_batch.list.return_value.items = [SAMPLE_MCLS]
        clusters = list_managed_clusters_by_client(fake_client)

    mock_crd_cls.assert_called_once_with(fake_client, api_version=ClusternetApiVersion.CLUSTERS_V1BETA1.value)
    assert len(clusters) == 1
    assert clusters[0].bcs_cluster_id == "BCS-K8S-10001"
