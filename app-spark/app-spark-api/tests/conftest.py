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

"""pytest fixtures for app-spark-api tests."""

from __future__ import annotations

import os

import pytest
from django.urls import get_script_prefix, set_script_prefix

from app_spark_api.agent.conversations.models import Conversation
from app_spark_api.core.projects.models import Project
from app_spark_api.infras.bk_paas import BkPaaSClient
from tests.fakes.agent_runtime import FakeAgentRuntime
from tests.helpers import create_user
from tests.infras.bk_paas.fake_standalone_services import FakeStandaloneServices
from tests.infras.forgejo.fake import FakeForgejo, repo_server_config
from tests.infras.llm.support import live_llm
from tests.repository.storage.fake_bkrepo import BKREPO_CONFIG, SOURCE_PACKAGES_BUCKET, FakeBkRepoServer

# pytest 只认 conftest 自己命名空间里的 fixture，导入它就是为了注册。
__all__ = ["live_llm"]

if os.environ.get("APP_SPARK_FORGEJO_LIVE") != "1":
    collect_ignore = ["api/live_forgejo"]


@pytest.fixture(autouse=True)
def default_script_name(settings):
    """Keep unit tests independent of the local deployment's public URL prefix."""
    original_prefix = get_script_prefix()
    settings.FORCE_SCRIPT_NAME = None
    # Django initializes the URL resolver's thread-local prefix before fixtures run.
    set_script_prefix("/")
    try:
        yield
    finally:
        set_script_prefix(original_prefix)


@pytest.fixture(autouse=True)
def fake_forgejo(settings, monkeypatch, request):
    """Git persistence is always on. Unit tests talk to an in-memory Forgejo.

    Live Forgejo jobs (``@pytest.mark.forgejo``) keep the real client.
    """
    fake = FakeForgejo()
    if request.node.get_closest_marker("forgejo"):
        yield fake
        return
    settings.REPO_SERVER = repo_server_config()
    monkeypatch.setattr("app_spark_api.repository.git.services.make_forgejo_client", fake.client)
    monkeypatch.setattr("app_spark_api.repository.git.archives.make_forgejo_async_client", fake.async_client)
    monkeypatch.setattr("app_spark_api.repository.git.source_packages.make_forgejo_client", fake.client)
    yield fake


@pytest.fixture
def fake_bkrepo(settings, monkeypatch):
    """Configure BkRepo and keep what is stored in memory. Tests never reach a real BkRepo."""
    server = FakeBkRepoServer()
    settings.BLOBSTORE_BKREPO_CONFIG = dict(BKREPO_CONFIG)
    # Pinned with the config, so a bucket in the developer's local settings cannot leak in.
    settings.BLOBSTORE_BUCKET_SOURCE_PACKAGES = SOURCE_PACKAGES_BUCKET
    monkeypatch.setattr("app_spark_api.repository.storage.blob_stores.BKGenericRepo", server.client)
    return server


# 单测默认注入的申请规则；测未配置或换服务名/方案时，在用例里改 settings.BKPAAS_ADDONS。
DEFAULT_ADDONS = {"mysql": {"service_name": "mysql", "plan": "default"}}


@pytest.fixture(autouse=True)
def configure_addons(settings):
    """为单测注入 BKPAAS_ADDONS。后续新增 AddonKind 时在 DEFAULT_ADDONS 里一并配上。"""
    settings.BKPAAS_ADDONS = dict(DEFAULT_ADDONS)


@pytest.fixture
def fake_standalone_services(monkeypatch) -> FakeStandaloneServices:
    """Point the developer center client at an in-memory one. Tests never reach a real developer center."""
    fake = FakeStandaloneServices()
    monkeypatch.setattr(BkPaaSClient, "from_settings", fake.client)
    return fake


@pytest.fixture()
def bk_user():
    """Generate a random user."""
    return create_user()


@pytest.fixture()
def project(bk_user):
    """Create a Project owned and created by the current BlueKing user."""
    return Project.objects.create(
        id="test-project",
        name="Test Project",
        creator=bk_user,
        owner=bk_user,
        tenant_id=bk_user.tenant_id,
    )


@pytest.fixture()
def conversation(project, bk_user) -> Conversation:
    """Create a live Conversation owned by the current BlueKing user inside ``project``."""
    return Conversation.objects.create_for_project(project, owner=bk_user.pk)


@pytest.fixture()
def fake_agent_runtime(monkeypatch) -> FakeAgentRuntime:
    """Point conversation services at an isolated in-memory Agent Runtime fake."""
    return FakeAgentRuntime.install(monkeypatch)
