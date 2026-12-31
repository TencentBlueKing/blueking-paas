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

from types import SimpleNamespace
from unittest import mock

import pytest
from django_dynamic_fixture import G

from paas_wl.bk_app.agent_sandbox.image_cache import KUBEFLEDGED_NAMESPACE
from paas_wl.bk_app.agent_sandbox.image_credential import IMAGE_CREDENTIAL_NAME
from paas_wl.infras.cluster.constants import ClusterAllocationPolicyCondType, ClusterAllocationPolicyType, ClusterUsage
from paas_wl.infras.cluster.entities import AllocationPolicy, AllocationPrecedencePolicy
from paas_wl.infras.cluster.models import Cluster, ClusterAllocationPolicy
from paasng.platform.agent_sandbox.image_build import image_cache
from paasng.platform.agent_sandbox.image_build.exceptions import ImagePrePullError
from paasng.platform.agent_sandbox.models import ImageBuildRecord
from tests.utils.cluster import CLUSTER_NAME_FOR_TESTING

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])


def _set_cluster_policy(build: ImageBuildRecord, ordinary: str | None, isolated: str | None) -> None:
    """只为指定用途配置集群，另设 E2B 集群以验证它不会收到预拉取任务。"""
    targets = {
        ClusterUsage.AGENT_SANDBOX: ordinary,
        ClusterUsage.AGENT_SANDBOX_ISOLATED: isolated,
        ClusterUsage.AGENT_SANDBOX_E2B: "e2b",
    }
    for name in set(targets.values()) - {None}:
        G(Cluster, name=name, tenant_id=build.tenant_id)

    policy = ClusterAllocationPolicy.objects.get(tenant_id=build.tenant_id)
    policy.type = ClusterAllocationPolicyType.RULE_BASED
    policy.allocation_precedence_policies = [
        AllocationPrecedencePolicy(
            matcher={ClusterAllocationPolicyCondType.USAGE_IS: usage.value},
            policy=AllocationPolicy(env_specific=False, clusters=[name, CLUSTER_NAME_FOR_TESTING]),
        )
        for usage, name in targets.items()
        if name
    ]
    policy.save()


@pytest.mark.parametrize(
    ("ordinary", "isolated", "expected"),
    [
        ("pod", "cube", ["pod", "cube"]),
        ("shared", "shared", ["shared"]),
        ("pod", None, ["pod"]),
        (None, "cube", ["cube"]),
        (None, None, []),
    ],
)
def test_pre_pull_sandbox_image(build, ordinary, isolated, expected):
    """每种用途只选默认集群，按集群去重，未配置的用途跳过。"""
    _set_cluster_policy(build, ordinary, isolated)
    with mock.patch.object(image_cache.pre_pull_image_on_cluster, "delay") as dispatch:
        image_cache.pre_pull_sandbox_image(str(build.uuid), timeout=30)

    assert dispatch.call_count == len(expected)
    dispatch.assert_has_calls(
        [mock.call(name, build.output_image, f"pre-pull-{build.uuid.hex}", 30) for name in expected], any_order=True
    )


def test_dispatch_failure_does_not_skip_other_cluster(build):
    _set_cluster_policy(build, "pod", "cube")
    with mock.patch.object(
        image_cache.pre_pull_image_on_cluster, "delay", side_effect=[RuntimeError, None]
    ) as dispatch:
        image_cache.pre_pull_sandbox_image(str(build.uuid))

    assert {call.args[0] for call in dispatch.call_args_list} == {"pod", "cube"}


def test_pre_pull_image_on_cluster(build):
    """在指定集群创建临时 ImageCache，成功后只删除该资源。"""
    cache_name = f"pre-pull-{build.uuid.hex}"
    with (
        mock.patch.object(image_cache, "get_client_by_cluster_name") as get_client,
        mock.patch.object(image_cache, "ensure_image_credential") as ensure_credential,
        mock.patch("paas_wl.bk_app.agent_sandbox.image_cache.crd.ImageCache") as cache_resource,
        mock.patch("time.sleep"),
    ):
        resource = cache_resource.return_value
        resource.get.return_value = SimpleNamespace(spec=None, status=SimpleNamespace(status="Succeeded"))
        image_cache.pre_pull_image_on_cluster("cube", build.output_image, cache_name, timeout=30)

    get_client.assert_called_once_with("cube")
    client = get_client.return_value.__enter__.return_value
    ensure_credential.assert_called_once_with(client=client, namespace=KUBEFLEDGED_NAMESPACE)
    assert cache_resource.call_args.args[0] is client
    assert resource.create_or_update.call_args.kwargs["body"]["spec"] == {
        "cacheSpec": [{"images": [build.output_image]}],
        "imagePullSecrets": [{"name": IMAGE_CREDENTIAL_NAME}],
    }
    resource.get.assert_called_once_with(name=cache_name, namespace=KUBEFLEDGED_NAMESPACE)
    resource.delete.assert_called_once_with(name=cache_name, namespace=KUBEFLEDGED_NAMESPACE)


def test_pre_pull_timeout_cleans_up_image_cache(build):
    with (
        mock.patch.object(image_cache, "get_client_by_cluster_name"),
        mock.patch.object(image_cache, "ensure_image_credential"),
        mock.patch.object(image_cache, "ImageCache") as cache,
        pytest.raises(ImagePrePullError, match="pull exceeded"),
    ):
        image_cache.pre_pull_image_on_cluster("cube", build.output_image, f"pre-pull-{build.uuid.hex}", timeout=0)

    cache.return_value.delete.assert_called_once_with()
