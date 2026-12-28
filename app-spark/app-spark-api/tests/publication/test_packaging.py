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

"""A version is a checkpoint tag of the Project; packing it goes through the repository's source packager."""

from types import SimpleNamespace

import httpx2
import pytest

from app_spark_api.agent.conversations import checkpoints
from app_spark_api.agent.conversations.models import Conversation
from app_spark_api.core.projects.models import Project
from app_spark_api.infras.forgejo.async_client import ForgejoAsyncClient
from app_spark_api.publication.packaging import (
    PACKAGE_URL_EXPIRES_IN,
    SourcePackagingError,
    aget_version_addons,
    alatest_version,
    apackage_version,
    aversion_exists,
)
from app_spark_api.repository.git.exceptions import SourceRefNotFoundError
from app_spark_api.repository.git.models import ProjectGitRepository
from tests.infras.forgejo.fake import forgejo_client_config

pytestmark = pytest.mark.django_db(transaction=True)

TAG = "app-spark/checkpoint/run-1"
COMMIT = "3f2a1bc" + "0" * 33


async def report_checkpoint(conversation: Conversation, tag: str, commit: str, *, completed: bool = True):
    await checkpoints.arecord(
        conversation.id,
        run_id=tag.rsplit("/", 1)[-1],
        commit=commit,
        tag=tag,
        context_version=1,
        completed=completed,
        log_seq=0,
        ui_event_seq=0,
        state_epoch=conversation.state_epoch,
    )


async def test_only_checkpoints_of_the_project_are_versions(project, bk_user):
    other = await Project.objects.acreate(id="other", name="Other", owner=bk_user.pk, tenant_id=project.tenant_id)
    conversation = await Conversation.objects.acreate(
        project=other, number=1, owner=bk_user, tenant_id=other.tenant_id
    )
    await report_checkpoint(conversation, TAG, COMMIT)

    assert await aversion_exists(other, TAG)
    assert not await aversion_exists(project, TAG)


async def test_the_latest_recorded_complete_checkpoint_is_published(project, bk_user):
    assert await alatest_version(project) is None

    first = await Conversation.objects.acreate(project=project, number=1, owner=bk_user, tenant_id=project.tenant_id)
    second = await Conversation.objects.acreate(project=project, number=2, owner=bk_user, tenant_id=project.tenant_id)
    # 后登记的完整检查点就是最新版本，不从标签名推断时间。中断的检查点不能发布。
    await report_checkpoint(second, "v20261125-123456", "a" * 40)
    await report_checkpoint(first, "v20261125-123455", "b" * 40)
    await report_checkpoint(first, "v20261125-123457", "c" * 40, completed=False)

    assert await alatest_version(project) == "v20261125-123455"
    assert await aversion_exists(project, "v20261125-123455")
    assert not await aversion_exists(project, "v20261125-123457")


async def test_packing_uploads_the_tag_and_signs_a_short_lived_link(project, monkeypatch):
    await ProjectGitRepository.objects.acreate(project=project, remote_id=1, owner="app-spark", name=project.id)
    calls = []

    async def upload(self, tag=None):
        calls.append(tag)
        return SimpleNamespace(commit_sha=COMMIT)

    async def sign(package, *, expires_in):
        calls.append(expires_in)
        return "https://bkrepo.example.com/signed"

    monkeypatch.setattr("app_spark_api.publication.packaging.RepoPackager.aupload", upload)
    monkeypatch.setattr("app_spark_api.publication.packaging.agenerate_source_package_url", sign)

    source = await apackage_version(project, TAG)

    assert calls == [TAG, PACKAGE_URL_EXPIRES_IN]
    assert PACKAGE_URL_EXPIRES_IN <= 30 * 60
    # 版本号会出现在开发者中心的部署记录里：去掉 tag 里的斜杠，带上短 SHA。
    assert (source.version, source.package_url) == ("run-1-3f2a1bc", "https://bkrepo.example.com/signed")


async def test_a_missing_tag_is_explained(project, monkeypatch):
    await ProjectGitRepository.objects.acreate(project=project, remote_id=1, owner="app-spark", name=project.id)

    async def upload(self, tag=None):
        raise SourceRefNotFoundError(tag)

    monkeypatch.setattr("app_spark_api.publication.packaging.RepoPackager.aupload", upload)

    with pytest.raises(SourcePackagingError, match="找不到版本"):
        await apackage_version(project, TAG)


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ('[tool.app-spark]\ntemplate = "django"', set()),
        ('[tool.app-spark]\naddons = [" MySQL ", "redis", "mysql"]', {"mysql", "redis"}),
        ('[tool.other]\naddons = ["mysql"]', set()),
    ],
)
async def test_version_addons_come_from_the_selected_tag(project, monkeypatch, content, expected):
    await ProjectGitRepository.objects.acreate(project=project, remote_id=1, owner="app-spark", name=project.id)

    def respond(request):
        assert request.url.path == f"/api/v1/repos/app-spark/{project.id}/raw/pyproject.toml"
        assert request.url.params["ref"] == TAG
        return httpx2.Response(200, text=content)

    monkeypatch.setattr(
        "app_spark_api.publication.packaging.make_forgejo_async_client",
        lambda: ForgejoAsyncClient(forgejo_client_config(), transport=httpx2.MockTransport(respond)),
    )
    assert await aget_version_addons(project, TAG) == expected


@pytest.mark.parametrize(
    ("status", "content"), [(503, ""), (200, "broken = ["), (200, '[tool.app-spark]\naddons = "mysql"')]
)
async def test_unreadable_version_addons_are_not_treated_as_no_addons(project, monkeypatch, status, content):
    await ProjectGitRepository.objects.acreate(project=project, remote_id=1, owner="app-spark", name=project.id)
    transport = httpx2.MockTransport(lambda _: httpx2.Response(status, text=content))
    monkeypatch.setattr(
        "app_spark_api.publication.packaging.make_forgejo_async_client",
        lambda: ForgejoAsyncClient(forgejo_client_config(), transport=transport),
    )
    with pytest.raises(SourcePackagingError, match=r"pyproject\.toml"):
        await aget_version_addons(project, TAG)
