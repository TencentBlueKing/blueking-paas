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
from typing import Sequence

from attrs import Factory, define


class FederationNamespaceNotReadyError(Exception):
    """联邦命名空间不存在或未完成成员集群同步"""


@define
class NamespaceProvisionResult:
    namespace: str
    created: bool
    cluster_range: list[str] = Factory(list)


class FederationNamespaceProvisioner(ABC):
    """联邦命名空间准备抽象（实现必须跳过 wait_for_default_sa）。

    兼容两种联邦命名空间管理模式：
    - 联邦屏蔽模式（target_clusters 为空）：调用方不感知成员集群，由实现层直接在 entry 侧创建/同步命名空间
      （例如走空 clusterAffinity 的全联邦 Subscription，或后续 BCS 支持直接在 entry 建 NS 时直接透传）。
    - 指定子集群模式（target_clusters 非空）：调用方明确指定目标成员集群列表，由实现层按目标成员下发
      Namespace Subscription 或校验预建命名空间已覆盖全部目标成员。
    """

    @abstractmethod
    def ensure_namespace(
        self,
        cluster_name: str,
        namespace: str,
        target_clusters: Sequence[str] = (),
        *,
        timeout_seconds: int = 30,
    ) -> NamespaceProvisionResult: ...
