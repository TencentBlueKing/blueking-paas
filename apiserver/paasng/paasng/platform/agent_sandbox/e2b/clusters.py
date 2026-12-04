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


import logging
from collections.abc import Iterable

from django.db.models import Q, QuerySet

from paas_wl.infras.cluster.allocator import ClusterAllocator
from paas_wl.infras.cluster.constants import ClusterUsage
from paas_wl.infras.cluster.entities import AllocationContext
from paas_wl.infras.cluster.models import Cluster, ClusterE2BConfig
from paasng.platform.agent_sandbox.models import E2BSandbox, E2BSandboxTemplate, SandboxAppSettings
from paasng.platform.applications.models import Application

from .constants import E2BSandboxStatus
from .exceptions import E2BClusterNotConfigured, E2BClusterUnavailable

logger = logging.getLogger(__name__)


def select_e2b_cluster(application: Application) -> Cluster:
    """为应用的新沙箱挑一个集群。

    应用配置了指定集群时只用它；否则复用平台的集群分配器，再交上「已登记且启用 e2b 配置」这个条件。
    分配器是策略求值器而非绑定表，同样的入参在策略调整或首选集群不可用时结果会变。

    :raises E2BClusterUnavailable: 指定的集群不可用，或没有既被策略选中、又启用了 e2b 配置的集群
    """
    cluster = list_e2b_clusters(application).first()
    if cluster is None:
        raise E2BClusterUnavailable(f"none of the allocated clusters has e2b enabled for app {application.code}")

    return cluster


def list_e2b_clusters(application: Application) -> QuerySet[Cluster]:
    """列出应用可调度的 e2b 集群，首个即创建沙箱时选用的集群。

    :raises E2BClusterUnavailable: 指定的集群不可用，或租户没配分配策略、策略选不出集群
    """
    return _list_e2b_clusters(application.tenant_id, application.region, get_pinned_e2b_cluster_name(application))


def get_pinned_e2b_cluster_name(application: Application) -> str | None:
    """应用级配置里指定的 e2b 集群，未指定时为空"""
    return (
        SandboxAppSettings.objects.filter(application=application).values_list("e2b_cluster_name", flat=True).first()
    ) or None


def filter_assignable_e2b_cluster(tenant_id: str, cluster_name: str) -> QuerySet[Cluster]:
    """按名称筛出可指定给该租户应用的 e2b 集群：须对租户可用且启用了 e2b 配置，否则为空"""
    return Cluster.objects.filter(
        Q(tenant_id=tenant_id) | Q(available_tenant_ids__contains=tenant_id),
        name=cluster_name,
        e2b_config__enabled=True,
    )


def _list_e2b_clusters(tenant_id: str, region: str, pinned_cluster_name: str | None) -> QuerySet[Cluster]:
    if pinned_cluster_name:
        clusters = filter_assignable_e2b_cluster(tenant_id, pinned_cluster_name)
        # 指定集群多是出于隔离考虑，不可用时不能悄悄换到分配策略选出的集群
        if not clusters.exists():
            raise E2BClusterUnavailable(
                f"pinned cluster {pinned_cluster_name} is not available for tenant {tenant_id} or has e2b disabled"
            )
        return clusters

    # e2b 沙箱用独立的用途，与平台自有的 SandboxInstance 沙箱分开调度
    ctx = AllocationContext.create_for_agent_sandbox(tenant_id, region, usage=ClusterUsage.AGENT_SANDBOX_E2B)

    try:
        candidates = ClusterAllocator(ctx).list()
    except ValueError as exc:
        # 分配器在租户没配策略、或策略选不出集群时抛 ValueError
        raise E2BClusterUnavailable(f"no cluster allocated for tenant {tenant_id}: {exc}") from exc

    return candidates.filter(e2b_config__enabled=True)


def get_e2b_cluster_config(cluster_name: str) -> ClusterE2BConfig:
    """读取集群的 e2b 配置。

    停用的配置同样返回：enabled 只决定新沙箱是否调度到该集群，存量沙箱的续期、销毁、
    对账仍要经它访问网关，否则集群停用后存量沙箱无法收敛，配置也就永远删不掉。

    :raises E2BClusterNotConfigured: 集群未登记 e2b 配置
    """
    # 监控指标需要集群名做标签
    config = ClusterE2BConfig.objects.select_related("cluster").filter(cluster__name=cluster_name).first()
    if config is None:
        raise E2BClusterNotConfigured(f"cluster {cluster_name} missing")

    return config


def list_enabled_e2b_configs() -> list[ClusterE2BConfig]:
    return list(ClusterE2BConfig.objects.select_related("cluster").filter(enabled=True))


def list_enabled_e2b_cluster_names() -> set[str]:
    return set(ClusterE2BConfig.objects.filter(enabled=True).values_list("cluster__name", flat=True))


def resolve_template_targets(
    templates: Iterable[E2BSandboxTemplate], enabled_e2b_clusters: set[str] | None = None
) -> dict[str, set[str]]:
    """求各模板应当下发到的集群，键为资源名。

    内置模板是全部启用 e2b 的集群；自定义模板只到应用可调度的集群，即应用指定的集群，未指定时为应用租户可分配的集群。
    同一（租户, region, 指定集群）只求一次。

    :param enabled_e2b_clusters: 启用 e2b 的集群名，不传则查库。调用方还要按同一份集群遍历时须传入，
        否则两次查询之间集群可能有变化
    """
    templates = list(templates)
    if enabled_e2b_clusters is None:
        enabled_e2b_clusters = list_enabled_e2b_cluster_names()

    custom_app_ids = {t.application_id for t in templates if not t.is_builtin}
    pinned = dict(
        SandboxAppSettings.objects.filter(application_id__in=custom_app_ids)
        .exclude(e2b_cluster_name__isnull=True)
        .exclude(e2b_cluster_name="")
        .values_list("application_id", "e2b_cluster_name")
    )

    # 缓存(租户, region, 指定集群)到可调度集群的映射，避免重复查询
    allocated: dict[tuple[str, str, str | None], set[str]] = {}
    targets = {}
    for template in templates:
        # 内置模板需要下发到所有集群
        if template.is_builtin:
            targets[template.resource_name] = enabled_e2b_clusters
            continue

        app = template.application
        key = (app.tenant_id, app.region, pinned.get(app.pk))
        if key not in allocated:
            try:
                allocated[key] = set(_list_e2b_clusters(*key).values_list("name", flat=True))
            except E2BClusterUnavailable:
                logger.warning("no e2b cluster available for app %s, skip its custom templates", app.code)
                allocated[key] = set()
        targets[template.resource_name] = allocated[key] & enabled_e2b_clusters
    return targets


def count_live_sandboxes(cluster_name: str) -> int:
    """统计集群上仍占用底层资源的沙箱数量。

    这些沙箱的后续操作（续期、销毁、对账）都要经该集群的 e2b 配置访问网关，
    移除配置前需要确认数量为 0，否则它们会变成平台无法回收的孤儿。
    """
    return E2BSandbox.objects.filter(cluster_name=cluster_name, status__in=E2BSandboxStatus.active_values()).count()
