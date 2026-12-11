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

"""初始化平台的应用集群, 部署时由 migrate Job 调用, 用于写入或覆盖默认集群及其关联配置.

Examples:

    # 使用默认的 uuid 与名称初始化集群, 集群已存在时跳过
    python manage.py initial_default_cluster

    # 覆盖已存在集群的配置, 如证书, 访问域名, 特性开关等
    python manage.py initial_default_cluster --overwrite

    # 多机房部署时, 为备机房指定独立的集群标识
    python manage.py initial_default_cluster --overwrite --cluster-uuid 0d2f4c1e-8a3b-4f6d-9c5e-1a2b3c4d5e6f --cluster-name default-sub

    # 也可以只通过环境变量提供标识, 命令行参数的优先级更高
    export PAAS_WL_CLUSTER_UUID=0d2f4c1e-8a3b-4f6d-9c5e-1a2b3c4d5e6f
    export PAAS_WL_CLUSTER_NAME=default-sub
    python manage.py initial_default_cluster --overwrite

    # 预览将要写入的数据与名称冲突, 不写库
    python manage.py initial_default_cluster --dry_run
"""

import re
from typing import Dict, List
from uuid import UUID

from attr import define
from blue_krill.data_types.enum import StrStructuredEnum
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from environ import Env

from paas_wl.infras.cluster.components import get_default_component_configs
from paas_wl.infras.cluster.constants import ClusterAllocationPolicyType, ClusterFeatureFlag
from paas_wl.infras.cluster.entities import AllocationPolicy
from paas_wl.infras.cluster.models import (
    APIServer,
    Cluster,
    ClusterAllocationPolicy,
    ClusterComponent,
    ClusterElasticSearchConfig,
)
from paas_wl.infras.resources.base.base import invalidate_global_configuration_pool
from paasng.core.tenant.user import get_init_tenant_id
from paasng.settings.kms import get_kms_credential

env = Env()

# 未配置时沿用的默认集群标识, 保持存量部署的初始化行为不变
DEFAULT_CLUSTER_UUID = "332d740b-03ed-40f2-aa6b-c90cc5f1e89c"
DEFAULT_CLUSTER_NAME = "default-main"
# 与后台 "集群名称" 校验规则保持一致: Cluster.name 最大 32 位且全局唯一
CLUSTER_NAME_PATTERN = r"^[A-Za-z0-9-]+$"
CLUSTER_NAME_MIN_LENGTH = 3
CLUSTER_NAME_MAX_LENGTH = 32


class EnvVarKey(StrStructuredEnum):
    """环境变量键名"""

    UUID = "PAAS_WL_CLUSTER_UUID"
    NAME = "PAAS_WL_CLUSTER_NAME"

    APP_ROOT_DOMAIN = "PAAS_WL_CLUSTER_APP_ROOT_DOMAIN"
    SUB_PATH_DOMAIN = "PAAS_WL_CLUSTER_SUB_PATH_DOMAIN"
    HTTPS_ENABLED = "PAAS_WL_CLUSTER_ENABLED_HTTPS_BY_DEFAULT"
    FRONTEND_INGRESS_IP = "PAAS_WL_CLUSTER_FRONTEND_INGRESS_IP"
    HTTP_PORT = "PAAS_WL_CLUSTER_HTTP_PORT"
    HTTPS_PORT = "PAAS_WL_CLUSTER_HTTPS_PORT"

    BCS_CLUSTER_ID = "PAAS_WL_CLUSTER_BCS_CLUSTER_ID"
    BCS_PROJECT_ID = "PAAS_WL_CLUSTER_BCS_PROJECT_ID"
    BK_BIZ_ID = "PAAS_WL_CLUSTER_BK_BIZ_ID"

    API_SERVER_URLS = "PAAS_WL_CLUSTER_API_SERVER_URLS"
    CA = "PAAS_WL_CLUSTER_CA_DATA"
    CERT = "PAAS_WL_CLUSTER_CERT_DATA"
    KEY = "PAAS_WL_CLUSTER_KEY_DATA"
    TOKEN = "PAAS_WL_CLUSTER_TOKEN_VALUE"

    FEATURE_FLAGS = "PAAS_WL_CLUSTER_FEATURE_FLAGS"
    NODE_SELECTOR = "PAAS_WL_CLUSTER_NODE_SELECTOR"
    TOLERATIONS = "PAAS_WL_CLUSTER_TOLERATIONS"


@define
class InitialClusterData:
    # 基础配置
    uuid: str
    name: str
    tenant_id: str
    description: str
    ingress_config: Dict
    annotations: Dict
    # 访问凭证 - 证书
    ca_data: str | None
    cert_data: str | None
    key_data: str | None
    # 访问凭证 - Token
    token_value: str | None
    # 高级特性
    default_node_selector: Dict
    default_tolerations: List[Dict]
    feature_flags: Dict
    # ApiServer
    api_server_urls: List[str]


class Command(BaseCommand):
    help = "Initialize the application cluster, which can overwrite the existing data in the database"

    def add_arguments(self, parser):
        parser.add_argument("--overwrite", dest="overwrite", action="store_true")
        parser.add_argument("--dry_run", dest="dry_run", action="store_true")
        parser.add_argument(
            "--cluster-uuid",
            dest="cluster_uuid",
            default=None,
            help=f"集群 UUID，优先级高于环境变量 {EnvVarKey.UUID}，未配置时使用 {DEFAULT_CLUSTER_UUID}",
        )
        parser.add_argument(
            "--cluster-name",
            dest="cluster_name",
            default=None,
            help=f"集群名称，优先级高于环境变量 {EnvVarKey.NAME}，未配置时使用 {DEFAULT_CLUSTER_NAME}",
        )

    def handle(self, overwrite, dry_run, *args, **options):
        data = self._build_cluster_data(
            cluster_uuid=options.get("cluster_uuid"), cluster_name=options.get("cluster_name")
        )

        existing = Cluster.objects.filter(pk=data.uuid).first()

        if dry_run:
            self.stdout.write(f"DRY-RUN: preparing to initialize the cluster, data: {data}")
            for conflict in self._find_name_conflicts(data, existing):
                self.stderr.write(f"DRY-RUN WARNING: {conflict}")
            return

        if existing and not overwrite:
            msg = f"Cluster (uuid: {data.uuid}, name: {existing.name}) exists and not allow to overwrite, skip"
            if existing.name != data.name:
                msg += f" (configured name: {data.name}, not applied)"
            self.stderr.write(msg)
            return

        if conflicts := self._find_name_conflicts(data, existing):
            raise CommandError("\n".join(conflicts))

        # 更新 / 创建集群及相关资源配置
        with transaction.atomic(using="workloads"):
            self._upsert_cluster_and_related_configs(data)

        # 禁用内存中的集群资源池配置，使其重新加载
        invalidate_global_configuration_pool()

        self.stdout.write(f"Successfully initialized the cluster {data.name} in tenant {data.tenant_id}")

    def _find_name_conflicts(self, data: InitialClusterData, existing: Cluster | None) -> List[str]:
        """检查将要写入的集群名称是否会引发问题，返回问题描述列表 (为空表示没有问题)

        集群以 uuid (主键) 作为唯一标识; 名称在库中唯一, 且被集群分配策略, 应用配置引用,
        所以本命令只允许通过 uuid 识别到既有集群后覆盖其配置, 不允许借覆盖动作改名.
        """
        conflicts = []

        if (holder := Cluster.objects.filter(name=data.name).exclude(pk=data.uuid).first()) is not None:
            conflicts.append(
                f"Cluster name {data.name} is already used by cluster {holder.uuid}, "
                f"please configure another {EnvVarKey.NAME} (or --cluster-name)"
            )

        if existing is not None and existing.name != data.name:
            conflicts.append(
                f"Cluster name can not be changed by this command, cluster {data.uuid} is named "
                f"{existing.name}, but {data.name} was configured by {EnvVarKey.NAME} (or --cluster-name). "
                "Keep the original name, or create a new cluster with another uuid"
            )

        return conflicts

    def _build_cluster_data(
        self, cluster_uuid: str | None = None, cluster_name: str | None = None
    ) -> InitialClusterData:
        """根据环境变量 / 项目配置构建集群数据

        :param cluster_uuid: 命令行指定的集群 UUID, 为空时读取环境变量
        :param cluster_name: 命令行指定的集群名称, 为空时读取环境变量
        """
        # 集群唯一标识, 多机房部署共享同一套 DB 时需分别配置
        resolved_uuid = self._resolve_cluster_uuid(cluster_uuid)
        resolved_name = self._resolve_cluster_name(cluster_name)

        # 网络相关配置
        app_root_domain = env.str(EnvVarKey.APP_ROOT_DOMAIN, "")
        sub_path_domain = env.str(EnvVarKey.SUB_PATH_DOMAIN, "")
        # 至少需要配置 子域名 / 子路径 的域名
        if not (app_root_domain or sub_path_domain):
            raise ValueError(f"{EnvVarKey.APP_ROOT_DOMAIN} or {EnvVarKey.SUB_PATH_DOMAIN} must be set")

        https_enabled = env.bool(EnvVarKey.HTTPS_ENABLED, False)
        ingress_config = {
            "default_ingress_domain_tmpl": "%s." + sub_path_domain,
            "frontend_ingress_ip": env.str(EnvVarKey.FRONTEND_INGRESS_IP, ""),
            "app_root_domains": (
                [{"name": app_root_domain, "https_enabled": https_enabled}] if app_root_domain else []
            ),
            "sub_path_domains": (
                [{"name": sub_path_domain, "https_enabled": https_enabled}] if sub_path_domain else []
            ),
            "port_map": {
                "http": env.int(EnvVarKey.HTTP_PORT, 80),
                "https": env.int(EnvVarKey.HTTPS_PORT, 443),
            },
        }

        # Api 访问地址
        api_server_urls = env.json(EnvVarKey.API_SERVER_URLS, [])
        if not api_server_urls:
            raise ValueError(f"{EnvVarKey.API_SERVER_URLS} (json list format) must be set")

        # BCS 集群相关配置
        bcs_cluster_id = env.str(EnvVarKey.BCS_CLUSTER_ID, "")
        bcs_project_id = env.str(EnvVarKey.BCS_PROJECT_ID, "")
        bk_biz_id = env.str(EnvVarKey.BK_BIZ_ID, "")

        # 集群，项目，业务 ID 必须全都有值，或者全都无值
        if bcs_cluster_id and bcs_project_id and bk_biz_id:
            annotations = {
                "bcs_cluster_id": bcs_cluster_id,
                "bcs_project_id": bcs_project_id,
                "bk_biz_id": bk_biz_id,
            }
        elif not bcs_cluster_id and not bcs_project_id and not bk_biz_id:
            self.stderr.write("No BCS cluster info found, set annotations as empty dict")
            annotations = {}
        else:
            raise ValueError(
                f"{EnvVarKey.BCS_CLUSTER_ID}, {EnvVarKey.BCS_PROJECT_ID}, "
                + f"{EnvVarKey.BK_BIZ_ID} must be all set or all unset"
            )

        # 证书 / Token 相关配置
        # 开启 KMS 后 chart 不再注入明文证书 / Token，因此优先读取信封。
        # 未开启 KMS 或信封字段缺失时返回 None，继续兼容原环境变量配置。
        ca_data = get_kms_credential("kubernetes.default.ca_data") or env.str(EnvVarKey.CA, "")
        cert_data = get_kms_credential("kubernetes.default.cert_data") or env.str(EnvVarKey.CERT, "")
        key_data = get_kms_credential("kubernetes.default.key_data") or env.str(EnvVarKey.KEY, "")
        token_value = get_kms_credential("kubernetes.default.token") or env.str(EnvVarKey.TOKEN, "")

        if not ((ca_data and cert_data and key_data) or token_value):
            raise ValueError(f"{EnvVarKey.CA}, {EnvVarKey.CERT}, {EnvVarKey.KEY} or {EnvVarKey.TOKEN} must be set")

        # 集群功能特性
        feature_flags = env.json(EnvVarKey.FEATURE_FLAGS, {})
        if feature_flags:
            # 过滤掉不合法的值（非法 key / value）
            feature_flags = {k: v for k, v in feature_flags.items() if k in ClusterFeatureFlag and v is not None}
        else:
            self.stdout.write("No feature flags found, using default feature flags")
            feature_flags = ClusterFeatureFlag.get_default_flags()

        # 节点选择器 & 污点容忍度
        node_selector = env.json(EnvVarKey.NODE_SELECTOR, {})
        tolerations = env.json(EnvVarKey.TOLERATIONS, [])

        return InitialClusterData(
            uuid=resolved_uuid,
            name=resolved_name,
            tenant_id=get_init_tenant_id(),
            description="default blueking application cluster",
            ingress_config=ingress_config,
            annotations=annotations,
            ca_data=ca_data,
            cert_data=cert_data,
            key_data=key_data,
            token_value=token_value,
            default_node_selector=node_selector,
            default_tolerations=tolerations,
            feature_flags=feature_flags,
            api_server_urls=api_server_urls,
        )

    def _resolve_cluster_uuid(self, cluster_uuid: str | None) -> str:
        """集群 UUID 取值优先级: 命令行参数 > 环境变量 > 默认值

        该值是集群在数据库中的主键, 同一次部署后续的初始化 (迁移 Job) 都依赖它来识别集群,
        因此多套环境共享同一套 DB 时必须分别配置, 避免相互覆盖.
        """
        raw = (cluster_uuid or env.str(EnvVarKey.UUID, "")).strip()
        if not raw:
            return DEFAULT_CLUSTER_UUID

        try:
            return str(UUID(raw))
        except ValueError:
            raise CommandError(
                f"{EnvVarKey.UUID} (or --cluster-uuid) is not a valid UUID: {raw!r}, "
                "supported formats: 332d740b-03ed-40f2-aa6b-c90cc5f1e89c / 332d740b03ed40f2aa6bc90cc5f1e89c"
            ) from None

    def _resolve_cluster_name(self, cluster_name: str | None) -> str:
        """集群名称取值优先级：命令行参数 > 环境变量 > 默认值

        集群名称在库中唯一, 并且会写入集群分配策略和应用配置, 改动需同步处理这些关联数据.
        """
        name = (cluster_name or env.str(EnvVarKey.NAME, "")).strip()
        if not name:
            return DEFAULT_CLUSTER_NAME

        if not (CLUSTER_NAME_MIN_LENGTH <= len(name) <= CLUSTER_NAME_MAX_LENGTH) or not re.fullmatch(
            CLUSTER_NAME_PATTERN, name
        ):
            raise CommandError(
                f"{EnvVarKey.NAME} (or --cluster-name) must be {CLUSTER_NAME_MIN_LENGTH}-"
                f"{CLUSTER_NAME_MAX_LENGTH} characters of {CLUSTER_NAME_PATTERN}: {name!r}"
            )
        return name

    def _upsert_cluster_and_related_configs(self, data: InitialClusterData):
        # 1. 创建 / 更新集群, 以 uuid (主键) 识别集群, 名称已由 _find_name_conflicts 校验不会被改动
        cluster, _ = Cluster.objects.update_or_create(
            uuid=data.uuid,
            defaults={
                "name": data.name,
                "tenant_id": data.tenant_id,
                "description": data.description,
                "ingress_config": data.ingress_config,
                "annotations": data.annotations,
                "ca_data": data.ca_data,
                "cert_data": data.cert_data,
                "key_data": data.key_data,
                "token_value": data.token_value,
                "default_node_selector": data.default_node_selector,
                "default_tolerations": data.default_tolerations,
                "feature_flags": data.feature_flags,
                "available_tenant_ids": [data.tenant_id],
            },
        )

        # 2. 创建集群的 API Server，采用先删除后添加的方式
        APIServer.objects.filter(cluster=cluster).delete()
        APIServer.objects.bulk_create(
            [APIServer(cluster=cluster, host=url, tenant_id=cluster.tenant_id) for url in data.api_server_urls]
        )

        # 3. 创建集群组件配置，采用先删除后添加的方式
        ClusterComponent.objects.filter(cluster=cluster).delete()
        ClusterComponent.objects.bulk_create(
            [
                ClusterComponent(cluster=cluster, name=cfg["name"], required=cfg["required"])
                for cfg in get_default_component_configs()
            ]
        )

        # 4. 创建集群关联的日志配置
        if not settings.ELASTICSEARCH_HOSTS:
            raise ValueError("ELASTICSEARCH_HOSTS is not configured!")

        conf = settings.ELASTICSEARCH_HOSTS[0]
        host, port = conf["host"], conf["port"]
        username, _, password = conf["http_auth"].partition(":")
        scheme = "https" if conf.get("use_ssl") else "http"

        # ES 集群 TLS 配置
        verify_certs = conf.get("verify_certs", False)
        ca_certs = conf.get("ca_certs")
        client_cert = conf.get("client_cert")
        client_key = conf.get("client_key")

        ClusterElasticSearchConfig.objects.update_or_create(
            cluster=cluster,
            defaults={
                "scheme": scheme,
                "host": host,
                "port": port,
                "username": username,
                "password": password,
                "verify_certs": verify_certs,
                "ca_certs": ca_certs,
                "client_cert": client_cert,
                "client_key": client_key,
                "tenant_id": cluster.tenant_id,
            },
        )

        # 5. 检查集群分配策略，若不存在，则创建默认的分配策略
        if not ClusterAllocationPolicy.objects.filter(tenant_id=cluster.tenant_id).exists():
            ClusterAllocationPolicy.objects.create(
                tenant_id=cluster.tenant_id,
                type=ClusterAllocationPolicyType.UNIFORM,
                allocation_policy=AllocationPolicy(env_specific=False, clusters=[cluster.name]),
            )
