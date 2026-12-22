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

import os
from io import StringIO
from uuid import UUID

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from paas_wl.infras.cluster.constants import ClusterFeatureFlag
from paas_wl.infras.cluster.management.commands.initial_default_cluster import (
    DEFAULT_CLUSTER_NAME,
    DEFAULT_CLUSTER_UUID,
)
from paas_wl.infras.cluster.models import APIServer, Cluster

pytestmark = pytest.mark.django_db(databases=["workloads"])


@pytest.fixture()
def _cluster_envs(monkeypatch):
    monkeypatch.setenv("PAAS_WL_CLUSTER_APP_ROOT_DOMAIN", "apps1.example.com")
    monkeypatch.setenv("PAAS_WL_CLUSTER_SUB_PATH_DOMAIN", "apps2.example.com")
    monkeypatch.setenv("PAAS_WL_CLUSTER_BCS_CLUSTER_ID", "BCS-K8S-00000")
    monkeypatch.setenv("PAAS_WL_CLUSTER_BCS_PROJECT_ID", "abcdefgh12345678")
    monkeypatch.setenv("PAAS_WL_CLUSTER_BK_BIZ_ID", "1")
    monkeypatch.setenv("PAAS_WL_CLUSTER_TOKEN_VALUE", "blueking")
    monkeypatch.setenv("PAAS_WL_CLUSTER_HTTP_PORT", "880")
    monkeypatch.setenv("PAAS_WL_CLUSTER_HTTPS_PORT", "8443")
    monkeypatch.setenv("PAAS_WL_CLUSTER_NODE_SELECTOR", '{"dedicated":"bkSaaS"}')
    monkeypatch.setenv(
        "PAAS_WL_CLUSTER_TOLERATIONS",
        '[{"effect":"NoSchedule","key":"dedicated","operator":"Equal","value":"bkSaaS"}]',
    )
    monkeypatch.setenv(
        "PAAS_WL_CLUSTER_API_SERVER_URLS", '["https://kubernetes.default.svc.cluster.localroot","https://10.0.0.1"]'
    )


@pytest.mark.usefixtures("_cluster_envs")
@pytest.mark.parametrize(
    ("https_enabled", "expect"),
    [
        ("true", True),
        ("false", False),
    ],
)
def test_init_cluster(https_enabled, expect):
    os.environ["PAAS_WL_CLUSTER_ENABLED_HTTPS_BY_DEFAULT"] = https_enabled

    call_command("initial_default_cluster")

    cluster = Cluster.objects.get(name="default-main")
    assert str(cluster.uuid) == DEFAULT_CLUSTER_UUID

    ingress_config = cluster.ingress_config
    assert ingress_config.app_root_domains[0].https_enabled is expect
    assert ingress_config.sub_path_domains[0].https_enabled is expect
    assert ingress_config.app_root_domains[0].name == "apps1.example.com"
    assert ingress_config.sub_path_domains[0].name == "apps2.example.com"
    assert ingress_config.port_map.http == 880
    assert ingress_config.port_map.https == 8443

    assert cluster.annotations == {
        "bcs_cluster_id": "BCS-K8S-00000",
        "bcs_project_id": "abcdefgh12345678",
        "bk_biz_id": "1",
    }
    assert cluster.token_value == "blueking"
    assert cluster.feature_flags == ClusterFeatureFlag.get_default_flags()
    assert cluster.default_tolerations == [
        {"effect": "NoSchedule", "key": "dedicated", "operator": "Equal", "value": "bkSaaS"}
    ]
    assert cluster.default_node_selector == {"dedicated": "bkSaaS"}

    urls = APIServer.objects.filter(cluster=cluster).values_list("host", flat=True)
    assert set(urls) == {"https://kubernetes.default.svc.cluster.localroot", "https://10.0.0.1"}


class TestClusterIdentity:
    """测试集群 uuid 与名称的覆盖逻辑"""

    CUSTOM_UUID = "0d2f4c1e-8a3b-4f6d-9c5e-1a2b3c4d5e6f"
    CUSTOM_NAME = "default-sub"

    @pytest.fixture(autouse=True)
    def _clear_identity_envs(self, monkeypatch):
        """确保每个用例不受外部环境变量影响"""
        monkeypatch.delenv("PAAS_WL_CLUSTER_UUID", raising=False)
        monkeypatch.delenv("PAAS_WL_CLUSTER_NAME", raising=False)

    @pytest.mark.usefixtures("_cluster_envs")
    @pytest.mark.parametrize(
        ("args", "envs"),
        [
            (["--cluster-uuid", CUSTOM_UUID, "--cluster-name", CUSTOM_NAME], {}),
            ([], {"PAAS_WL_CLUSTER_UUID": CUSTOM_UUID, "PAAS_WL_CLUSTER_NAME": CUSTOM_NAME}),
            (
                ["--cluster-uuid", CUSTOM_UUID, "--cluster-name", CUSTOM_NAME],
                {"PAAS_WL_CLUSTER_UUID": "11111111-1111-1111-1111-111111111111", "PAAS_WL_CLUSTER_NAME": "env-name"},
            ),
        ],
    )
    def test_override_identity(self, args, envs, monkeypatch):
        """命令行参数和环境变量均可覆盖 uuid 与名称, 且命令行优先级更高"""
        for key, value in envs.items():
            monkeypatch.setenv(key, value)

        call_command("initial_default_cluster", *args)

        assert Cluster.objects.get(uuid=UUID(self.CUSTOM_UUID)).name == self.CUSTOM_NAME
        assert not Cluster.objects.filter(uuid=UUID(DEFAULT_CLUSTER_UUID)).exists()

    @pytest.mark.usefixtures("_cluster_envs")
    @pytest.mark.parametrize(
        ("options", "match"),
        [
            ({"cluster_uuid": "not-a-uuid"}, "not a valid UUID"),
            ({"cluster_name": "bad_name"}, "PAAS_WL_CLUSTER_NAME"),
        ],
    )
    def test_invalid_identity(self, options, match):
        with pytest.raises(CommandError, match=match):
            call_command("initial_default_cluster", **options)

    @pytest.mark.usefixtures("_cluster_envs")
    def test_existing_cluster_skipped_without_overwrite(self):
        Cluster.objects.create(uuid=DEFAULT_CLUSTER_UUID, name=DEFAULT_CLUSTER_NAME, ingress_config={})
        out, err = StringIO(), StringIO()

        call_command("initial_default_cluster", cluster_name=self.CUSTOM_NAME, stdout=out, stderr=err)

        assert Cluster.objects.get(uuid=UUID(DEFAULT_CLUSTER_UUID)).name == DEFAULT_CLUSTER_NAME
        assert "skip" in err.getvalue()

    @pytest.mark.usefixtures("_cluster_envs")
    def test_overwrite_updates_existing_cluster(self):
        Cluster.objects.create(uuid=DEFAULT_CLUSTER_UUID, name=DEFAULT_CLUSTER_NAME, ingress_config={})

        call_command("initial_default_cluster", overwrite=True)

        assert Cluster.objects.get(uuid=UUID(DEFAULT_CLUSTER_UUID)).token_value == "blueking"

    @pytest.mark.usefixtures("_cluster_envs")
    def test_name_conflict_with_other_cluster(self):
        Cluster.objects.create(uuid="11111111-1111-1111-1111-111111111111", name="taken-name", ingress_config={})

        with pytest.raises(CommandError, match="is already used by cluster"):
            call_command("initial_default_cluster", cluster_name="taken-name")

    @pytest.mark.usefixtures("_cluster_envs")
    def test_rename_existing_cluster_not_allowed(self):
        Cluster.objects.create(uuid=DEFAULT_CLUSTER_UUID, name="original-name", ingress_config={})

        with pytest.raises(CommandError, match="Cluster name can not be changed"):
            call_command("initial_default_cluster", overwrite=True, cluster_name=self.CUSTOM_NAME)

    @pytest.mark.usefixtures("_cluster_envs")
    def test_dry_run(self):
        Cluster.objects.create(uuid="11111111-1111-1111-1111-111111111111", name="taken-name", ingress_config={})
        out, err = StringIO(), StringIO()

        call_command("initial_default_cluster", dry_run=True, cluster_name="taken-name", stdout=out, stderr=err)

        assert "DRY-RUN WARNING" in err.getvalue()
        assert not Cluster.objects.filter(uuid=UUID(DEFAULT_CLUSTER_UUID)).exists()
