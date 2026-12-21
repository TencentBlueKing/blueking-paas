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

import pytest

from paas_wl.infras.federation.constants import HOST_NS_CLUSTER_RANGE_ANNO_KEY
from paas_wl.infras.federation.fakes import FakeFederationNamespaceProvisioner
from paas_wl.infras.federation.namespace import FederationNamespaceNotReadyError, parse_cluster_range_annotation


def test_parse_cluster_range_annotation():
    assert parse_cluster_range_annotation({HOST_NS_CLUSTER_RANGE_ANNO_KEY: "bcs-k8s-10001, bcs-k8s-10002"}) == [
        "bcs-k8s-10001",
        "bcs-k8s-10002",
    ]
    assert parse_cluster_range_annotation(None) == []


def test_fake_namespace_provisioner_branches():
    # 分支 A：自动创建且幂等
    branch_a = FakeFederationNamespaceProvisioner(mode="auto_create")
    assert branch_a.ensure_namespace("fed", "ns-1", ["bcs-k8s-10001"]).created is True
    assert branch_a.ensure_namespace("fed", "ns-1", ["bcs-k8s-10001"]).created is False

    # 分支 B：未预建或缺成员时阻断，齐全时放行
    branch_b = FakeFederationNamespaceProvisioner(mode="require_precreated")
    with pytest.raises(FederationNamespaceNotReadyError):
        branch_b.ensure_namespace("fed", "ns-1", ["bcs-k8s-10001"])

    branch_b.precreate_namespace("fed", "ns-1", ["bcs-k8s-10001"])
    with pytest.raises(FederationNamespaceNotReadyError):
        branch_b.ensure_namespace("fed", "ns-1", ["bcs-k8s-10001", "bcs-k8s-10002"])

    res = branch_b.ensure_namespace("fed", "ns-1", ["BCS-K8S-10001"])
    assert res.created is False
    assert res.cluster_range == ["bcs-k8s-10001"]
