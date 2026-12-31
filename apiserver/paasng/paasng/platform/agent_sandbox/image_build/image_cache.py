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
import time

from celery import shared_task

from paas_wl.bk_app.agent_sandbox.image_cache import KUBEFLEDGED_NAMESPACE, ImageCache
from paas_wl.bk_app.agent_sandbox.image_credential import IMAGE_CREDENTIAL_NAME, ensure_image_credential
from paas_wl.infras.cluster.constants import ClusterUsage
from paas_wl.infras.cluster.entities import AllocationContext
from paas_wl.infras.cluster.shim import ClusterAllocator
from paas_wl.infras.resources.base.base import get_client_by_cluster_name
from paasng.platform.agent_sandbox.image_build.exceptions import ImagePrePullError
from paasng.platform.agent_sandbox.models import ImageBuildRecord

logger = logging.getLogger(__name__)

# Default timeout for image pre-pull: 10 minutes
_DEFAULT_PRE_PULL_TIMEOUT = 10 * 60


def _wait_for_image_cache(image_cache: ImageCache, timeout: float):
    """Wait for ImageCache to reach Succeeded status.

    :param image_cache: The ImageCache instance to monitor.
    :param timeout: Maximum time to wait in seconds.
    :raises ImagePrePullError: If the image pre-pull fails, times out, or ImageCache is not found.
    """
    start_time = time.time()
    while time.time() - start_time < timeout:
        # Check interval 5s for status polling
        time.sleep(5)

        cache_info = image_cache.get()
        if cache_info is None:
            raise ImagePrePullError(
                f"ImageCache {image_cache.name} not found — it may have been deleted or failed to create."
            )

        status = cache_info.status
        if status is None:
            continue

        if status.status == "Succeeded":
            return

    raise ImagePrePullError(f"ImageCache {image_cache.name} pull exceeded {timeout} seconds")


@shared_task()
def pre_pull_sandbox_image(build_id: str, timeout: float = _DEFAULT_PRE_PULL_TIMEOUT) -> None:
    """Pre-pull the sandbox image to cluster nodes using kube-fledged ImageCache.

    The workload type is unknown at build time, so we use build.tenant_id to
    resolve the default clusters for both regular and isolated sandboxes.
    We skip unconfigured types and dispatch one independent task per distinct
    cluster, even when both types share the same default cluster.

    Each task performs the following steps on its target cluster.

    1. Ensures the image pull secret exists in the kube-fledged namespace.
    2. Creates an ImageCache resource to trigger image pre-pull.
    3. Waits for the ImageCache status to become Succeeded.
    4. Deletes the temporary ImageCache even if the pre-pull fails or times out.

    :param build_id: The UUID of the ImageBuildRecord.
    :param timeout: Maximum time to wait for image pre-pull in seconds per cluster.
    """
    try:
        build = ImageBuildRecord.objects.get(uuid=build_id)
    except ImageBuildRecord.DoesNotExist:
        logger.exception("ImageBuildRecord %s not found", build_id)
        return

    cluster_names: set[str] = set()
    for usage in (ClusterUsage.AGENT_SANDBOX, ClusterUsage.AGENT_SANDBOX_ISOLATED):
        ctx = AllocationContext.create_for_agent_sandbox(build.tenant_id, usage=usage)
        try:
            cluster_names.add(ClusterAllocator(ctx).get_default().name)
        except ValueError:
            logger.warning("Skip image pre-pull for build %s, no cluster for usage %s", build_id, usage)

    for cluster_name in cluster_names:
        try:
            pre_pull_image_on_cluster.delay(cluster_name, build.output_image, f"pre-pull-{build.uuid.hex}", timeout)
        except Exception:
            logger.exception("Failed to schedule image pre-pull for build %s on cluster %s", build_id, cluster_name)


@shared_task()
def pre_pull_image_on_cluster(cluster_name: str, image: str, cache_name: str, timeout: float) -> None:
    """每个集群独立等待和清理 ImageCache，避免慢集群阻塞其他集群的预拉取。"""
    with get_client_by_cluster_name(cluster_name) as client:
        ensure_image_credential(client=client, namespace=KUBEFLEDGED_NAMESPACE)
        image_cache = ImageCache(
            client=client,
            name=cache_name,
            images=[image],
            image_pull_secrets=[IMAGE_CREDENTIAL_NAME],
        )
        try:
            image_cache.upsert()
            _wait_for_image_cache(image_cache, timeout)
        finally:
            # 每次预拉取后删除临时 ImageCache，保留节点缓存，避免更新资源时清理被移除的镜像。
            try:
                image_cache.delete()
            except Exception:
                logger.exception("Failed to delete ImageCache %s on cluster %s", cache_name, cluster_name)
