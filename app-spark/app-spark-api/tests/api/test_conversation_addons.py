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

"""The endpoint a Runtime enables an add-on service for its project through.

What matters besides the happy path is whose project gets the instance: only the one owning the
conversation the token names, never one picked by the caller.
"""

from __future__ import annotations

import json
from http import HTTPStatus
from typing import TYPE_CHECKING

import httpx2
import pytest
from django.test import Client
from django.utils import timezone

from app_spark_api.addons.constants import AddonKind, PreviewStatus
from app_spark_api.addons.models import ProjectAddon
from app_spark_api.agent.conversations.models import Conversation
from app_spark_api.agent.conversations.tokens import mint_state_token
from app_spark_api.core.projects.models import Project

if TYPE_CHECKING:
    from tests.infras.bk_paas.fake_standalone_services import FakeStandaloneServices

pytestmark = pytest.mark.django_db


def make_project(project_id: str, bk_user) -> Project:
    return Project.objects.create(
        id=project_id, name=project_id, creator=bk_user, owner=bk_user, tenant_id=bk_user.tenant_id
    )


@pytest.fixture
def spark_project(bk_user) -> Project:
    return make_project("spark-demo", bk_user)


@pytest.fixture
def conversation(spark_project, bk_user) -> Conversation:
    return Conversation.objects.create_for_project(spark_project, owner=bk_user.pk)


def call_addon(
    conversation: Conversation,
    token: str | None = None,
    *,
    path_conversation: Conversation | None = None,
    kind: str = "mysql",
    method: str = "POST",
):
    """Call the endpoint for ``path_conversation`` holding ``conversation``'s token, as a Runtime would."""
    if token is None:
        token = mint_state_token(conversation.id, epoch=conversation.state_epoch)
    target = path_conversation or conversation
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return Client().generic(method, f"/api/internal/conversations/{target.id}/addons/{kind}/", headers=headers)


def preview_status() -> str:
    return ProjectAddon.objects.get(project_id="spark-demo", kind="mysql").preview_status


def test_the_first_call_enables_the_addon_and_returns_its_env(
    conversation, bk_user, fake_standalone_services: FakeStandaloneServices
):
    response = call_addon(conversation)

    assert response.status_code == HTTPStatus.OK, response.content
    instance_id = fake_standalone_services.instance_for("preview-spark-demo")
    assert instance_id is not None
    assert response.json() == {"kind": "mysql", "env": fake_standalone_services.credentials(instance_id)}
    record = ProjectAddon.objects.get(project_id="spark-demo", kind="mysql")
    assert (record.preview_status, record.preview_instance_id) == (PreviewStatus.ACTIVE, instance_id)
    body = json.loads(fake_standalone_services.requests[0].content)
    assert (body["tenant_id"], body["operator"]) == (bk_user.tenant_id, bk_user.username)


def test_another_conversation_of_the_project_gets_the_same_instance(
    conversation, spark_project, bk_user, fake_standalone_services: FakeStandaloneServices
):
    other = Conversation.objects.create_for_project(spark_project, owner=bk_user.pk)

    first = call_addon(conversation)
    second = call_addon(other)

    assert second.status_code == HTTPStatus.OK
    assert second.json() == first.json()
    assert fake_standalone_services.provisioned == 1


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_a_token_cannot_access_an_addon_for_another_project(
    method, conversation, bk_user, fake_standalone_services: FakeStandaloneServices
):
    other_project = make_project("other-demo", bk_user)
    foreign = Conversation.objects.create_for_project(other_project, owner=bk_user.pk)

    response = call_addon(conversation, path_conversation=foreign, method=method)

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.json()["code"] == "CONVERSATION_NOT_FOUND"
    assert fake_standalone_services.requests == []
    assert not ProjectAddon.objects.exists()


@pytest.mark.parametrize("token", ["", "not-a-token"])
def test_a_caller_without_a_valid_token_is_unauthenticated(
    conversation, fake_standalone_services: FakeStandaloneServices, token
):
    response = call_addon(conversation, token)

    assert response.status_code == HTTPStatus.UNAUTHORIZED
    assert fake_standalone_services.requests == []


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_a_revoked_token_is_refused(method, conversation, fake_standalone_services: FakeStandaloneServices):
    stale = mint_state_token(conversation.id, epoch=conversation.state_epoch)
    Conversation.objects.filter(pk=conversation.pk).update(state_epoch=conversation.state_epoch + 1)

    response = call_addon(conversation, stale, method=method)

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert fake_standalone_services.requests == []


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_a_closed_conversation_cannot_access_an_addon(
    method, conversation, fake_standalone_services: FakeStandaloneServices
):
    Conversation.objects.filter(pk=conversation.pk).update(closed_at=timezone.now())

    response = call_addon(conversation, method=method)

    assert response.status_code == HTTPStatus.CONFLICT
    assert response.json()["code"] == "CONVERSATION_CLOSED"
    assert fake_standalone_services.requests == []


def test_a_deployment_without_a_plan_answers_readably(conversation, fake_standalone_services: FakeStandaloneServices):
    fake_standalone_services.failure = httpx2.Response(
        400, json={"code": "STANDALONE_SERVICE_NOT_CONFIGURED", "detail": "plan abc-123 is disabled"}
    )

    response = call_addon(conversation)

    assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert response.json() == {
        "code": "ADDON_NOT_CONFIGURED",
        "detail": "This add-on service is not available in this deployment. Please contact an administrator.",
    }
    assert preview_status() == PreviewStatus.RELEASED


def test_a_failed_provision_answers_with_a_retryable_error(
    conversation, fake_standalone_services: FakeStandaloneServices
):
    fake_standalone_services.failure = httpx2.Response(
        400, json={"code": "CANNOT_PROVISION_INSTANCE", "detail": "mysql-01 refused the connection"}
    )

    response = call_addon(conversation)

    assert response.status_code == HTTPStatus.BAD_GATEWAY
    assert response.json()["code"] == "ADDON_UNAVAILABLE"
    assert "mysql-01" not in response.json()["detail"]
    assert preview_status() == PreviewStatus.REQUESTING


def test_a_key_conflict_is_an_internal_error(conversation, fake_standalone_services: FakeStandaloneServices):
    fake_standalone_services.failure = httpx2.Response(
        409, json={"code": "STANDALONE_SERVICE_KEY_CONFLICT", "detail": "key used with plan abc-123"}
    )

    response = call_addon(conversation)

    assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR
    assert response.json()["code"] == "INTERNAL_SERVER_ERROR"
    assert "abc-123" not in response.json()["detail"]
    assert preview_status() == PreviewStatus.REQUESTING


def test_an_unknown_kind_is_refused_without_calling_the_developer_center(
    conversation, fake_standalone_services: FakeStandaloneServices
):
    response = call_addon(conversation, kind="redis")

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY, response.content
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert fake_standalone_services.requests == []


def test_get_recovers_the_project_instance_without_writes(
    conversation, spark_project, bk_user, fake_standalone_services
):
    first = call_addon(conversation)
    assert first.status_code == HTTPStatus.OK
    record = ProjectAddon.objects.values().get()
    other = Conversation.objects.create_for_project(spark_project, owner=bk_user.pk)

    response = call_addon(other, method="GET")

    assert response.status_code == HTTPStatus.OK
    assert response.json() == first.json()
    assert response["Cache-Control"] == "no-store"
    assert ProjectAddon.objects.values().get() == record
    assert [req.method for req in fake_standalone_services.requests] == ["POST", "GET"]
    assert fake_standalone_services.requests[-1].url.path.endswith(f"/instances/{record['preview_instance_id']}/")


def test_get_without_an_instance_does_not_provision(conversation, fake_standalone_services):
    response = call_addon(conversation, method="GET")
    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.json()["code"] == "ADDON_NOT_PROVISIONED"
    assert not ProjectAddon.objects.exists()
    assert not fake_standalone_services.requests


def test_get_during_provision_is_retryable(conversation, spark_project, fake_standalone_services):
    ProjectAddon.objects.mark_requesting(spark_project, AddonKind.MYSQL)
    response = call_addon(conversation, method="GET")
    assert response.json()["code"] == "ADDON_UNAVAILABLE"
    assert preview_status() == PreviewStatus.REQUESTING
    assert not fake_standalone_services.requests


def test_get_does_not_recreate_a_missing_instance(conversation, fake_standalone_services):
    assert call_addon(conversation).status_code == HTTPStatus.OK
    fake_standalone_services.instances.clear()

    response = call_addon(conversation, method="GET")

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert response.json()["code"] == "ADDON_NOT_PROVISIONED"
    assert not fake_standalone_services.instances
    assert preview_status() == PreviewStatus.ACTIVE


@pytest.mark.parametrize("upstream_status", [200, 503])
def test_get_does_not_return_incomplete_credentials_or_upstream_errors(
    conversation, fake_standalone_services, upstream_status
):
    assert call_addon(conversation).status_code == HTTPStatus.OK
    instance_id = ProjectAddon.objects.get().preview_instance_id
    fake_standalone_services.failure = httpx2.Response(
        upstream_status,
        json={
            "instance_id": instance_id,
            "credentials": {"MYSQL_PASSWORD": "private-value"},
            "detail": "private-value",
        },
    )

    response = call_addon(conversation, method="GET")

    assert response.status_code == HTTPStatus.BAD_GATEWAY
    assert response.json()["code"] == "ADDON_UNAVAILABLE"
    assert b"private-value" not in response.content
    assert preview_status() == PreviewStatus.ACTIVE
