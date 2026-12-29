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

from paas_wl.infras.federation.namespace import FederationNamespaceNotReadyError
from tests.paas_wl.infras.federation.fakes import FakeFederationNamespaceProvisioner


def test_fake_namespace_provisioner_branches():
    # 分支 A：自动创建、幂等与成员扩容
    branch_a = FakeFederationNamespaceProvisioner(mode="auto_create")
    assert branch_a.ensure_namespace("fed", "ns-1", ["bcs-k8s-10001"]).created is True
    assert branch_a.ensure_namespace("fed", "ns-1", ["bcs-k8s-10001"]).created is False
    expanded = branch_a.ensure_namespace("fed", "ns-1", ["BCS-K8S-10001", "bcs-k8s-10002"])
    assert expanded.created is False
    assert expanded.cluster_range == ["bcs-k8s-10001", "bcs-k8s-10002"]

    # 联邦屏蔽模式（不传 target_clusters）
    shielded = branch_a.ensure_namespace("fed", "ns-shielded")
    assert shielded.created is True
    assert shielded.cluster_range == []

    # 分支 B：未预建或缺成员时阻断，齐全时放行（兼容空 cluster_range 预建）
    branch_b = FakeFederationNamespaceProvisioner(mode="require_precreated")
    with pytest.raises(FederationNamespaceNotReadyError):
        branch_b.ensure_namespace("fed", "ns-1", ["bcs-k8s-10001"])

    branch_b.precreate_namespace("fed", "ns-1", ["bcs-k8s-10001"])
    with pytest.raises(FederationNamespaceNotReadyError):
        branch_b.ensure_namespace("fed", "ns-1", ["bcs-k8s-10001", "bcs-k8s-10002"])

    res = branch_b.ensure_namespace("fed", "ns-1", ["BCS-K8S-10001"])
    assert res.created is False
    assert res.cluster_range == ["bcs-k8s-10001"]

    branch_b.precreate_namespace("fed", "ns-empty-range")
    assert branch_b.ensure_namespace("fed", "ns-empty-range").cluster_range == []
