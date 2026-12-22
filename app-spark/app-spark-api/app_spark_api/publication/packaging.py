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

"""发布流程对版本和打包的依赖。

可发布版本就是会话里仍保留的、完整结束的检查点。每个会话默认只留最近 10 条，
中断产生的检查点可以恢复工作区，但不能发布。
"""

from datetime import timedelta
from typing import TYPE_CHECKING

import attrs
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone

from app_spark_api.agent.conversations.state_models import ConversationCheckpoint, SummaryStatus
from app_spark_api.infras.forgejo.exceptions import ForgejoError
from app_spark_api.repository.git.exceptions import (
    GitRepositoryNotReadyError,
    SourcePackageError,
    SourceRefNotFoundError,
)
from app_spark_api.repository.git.models import ProjectGitRepository
from app_spark_api.repository.git.source_packages import RepoPackager, agenerate_source_package_url

if TYPE_CHECKING:
    from app_spark_api.core.projects.models import Project

# 所有项目共用 buildpack：开发者中心的 Python 构建工具已支持 heroku-24、Python 3.14 与 uv。
BUILD_METHOD = "buildpack"
# 开发者中心在上传那一步就按链接把包下载走，不需要长期有效；有效期越短，链接泄露的影响越小。
PACKAGE_URL_EXPIRES_IN = 30 * 60
# 版本号的长度上限。上传接口允许 128，但部署记录（Deployment.source_version_name）只存得下 64。
_MAX_ARTIFACT_VERSION_LENGTH = 64
# Agent 生成摘要限时 60 秒。再留出回写时间；超过后仍显示生成中，发布页会一直轮询。
SUMMARY_WAIT_TIMEOUT = timedelta(minutes=2)


class SourcePackagingError(Exception):
    """Packing a version failed; the message is shown to the owner as the reason."""


@attrs.frozen
class PackagedSource:
    """A version packed into a source package the developer center can download.

    :param version: 上传源码包和部署时都用它作为开发者中心的源码包版本号。
    :param package_url: 带有效期的下载链接。
    """

    version: str
    package_url: str


@attrs.frozen
class VersionSummary:
    """一个版本的变更说明和生成状态。"""

    summary: str = ""
    status: SummaryStatus = SummaryStatus.UNAVAILABLE


def display_summary_status(checkpoint: ConversationCheckpoint) -> SummaryStatus:
    """返回发布页要展示的摘要状态。"""

    status = SummaryStatus(checkpoint.summary_status)
    if status != SummaryStatus.GENERATING:
        return status

    # 沙箱可能在回写前被回收，库里的 generating 不会自己结束。
    if timezone.now() - checkpoint.created_at < SUMMARY_WAIT_TIMEOUT:
        return status

    return SummaryStatus.UNAVAILABLE


async def aget_version_summaries(project: Project, version_ids: set[str]) -> dict[str, VersionSummary]:
    """一次取出指定版本的摘要，不请求模型或代码仓库。"""

    # 线上版本的检查点可能已经回收，仍需明确返回无摘要。
    summaries = dict.fromkeys(version_ids, VersionSummary())
    checkpoints = ConversationCheckpoint.objects.filter(
        conversation__project=project, completed=True, tag__in=version_ids
    )
    async for checkpoint in checkpoints:
        summaries[checkpoint.tag] = VersionSummary(checkpoint.summary, display_summary_status(checkpoint))

    return summaries


async def aversion_exists(project: Project, version_id: str) -> bool:
    """判断指定标签是否属于本项目仍保留的可发布检查点。"""

    # 中断的检查点只用于恢复工作区，不能发布。
    return await ConversationCheckpoint.objects.filter(
        conversation__project=project, completed=True, tag=version_id
    ).aexists()


async def alatest_version(project: Project) -> str | None:
    """返回最后登记的可发布检查点标签，没有可发布版本时返回 None。"""

    # 检查点在提交和标签都到达远端后才登记，登记顺序就是可发布版本的顺序。
    return await (
        ConversationCheckpoint.objects.filter(conversation__project=project, completed=True)
        .order_by("-created_at", "-pk")
        .values_list("tag", flat=True)
        .afirst()
    )


async def apackage_version(project: Project, version_id: str) -> PackagedSource:
    """Pack a version and return where the developer center can download it.

    :raises SourcePackagingError: 打包或上传制品失败。
    """
    repo = await ProjectGitRepository.objects.filter(project=project).afirst()
    if repo is None:
        raise SourcePackagingError("项目还没有代码仓库，暂时无法发布")

    # 同一提交只打包一次，重复调用复用已有制品；链接每次都重新签，因为它会过期而制品不会。
    try:
        package = await RepoPackager(repo).aupload(tag=version_id)
        package_url = await agenerate_source_package_url(package, expires_in=PACKAGE_URL_EXPIRES_IN)
    except GitRepositoryNotReadyError as exc:
        raise SourcePackagingError("项目的代码仓库还没有就绪，暂时无法发布") from exc
    except SourceRefNotFoundError as exc:
        raise SourcePackagingError(f"代码仓库里找不到版本「{version_id}」") from exc
    except (SourcePackageError, ForgejoError, ImproperlyConfigured) as exc:
        raise SourcePackagingError("打包源码失败，请稍后重试") from exc

    # 制品版本号会出现在部署记录里，标签中的路径只留最后一段。
    name = version_id.rsplit("/", 1)[-1]
    version = f"{name}-{package.commit_sha[:7]}"[-_MAX_ARTIFACT_VERSION_LENGTH:]
    return PackagedSource(version=version, package_url=package_url)
