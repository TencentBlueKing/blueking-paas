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

"""The endpoints an Agent Runtime pushes its state through.

These are reachable without a logged-in user, so the interesting question is not what a correct
push does -- ``tests/agent/conversations/test_state.py`` covers the storage -- but who is
allowed to make one. A token names exactly one conversation, and holding somebody else's
address must not be enough to write into it.
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from http import HTTPStatus
from typing import Any

import pytest
from asgiref.sync import async_to_sync
from django.test import Client
from django.utils import timezone

from app_spark_api.agent.conversations import internal_api, services, state
from app_spark_api.agent.conversations.internal_api import control_plane_path
from app_spark_api.agent.conversations.models import Conversation
from app_spark_api.agent.conversations.tokens import mint_state_token
from app_spark_api.core.projects.models import Project
from app_spark_api.publication.packaging import aget_version_summaries, aversion_exists

pytestmark = pytest.mark.django_db

TIMESTAMP = "2026-01-01T00:00:00+00:00"


@pytest.fixture
def project(bk_user) -> Project:
    return Project.objects.create(
        id="state-ingest",
        name="State Ingest",
        creator=bk_user,
        owner=bk_user,
        tenant_id=bk_user.tenant_id,
    )


@pytest.fixture
def conversation(project, bk_user) -> Conversation:
    return Conversation.objects.create_for_project(project, owner=bk_user.pk)


@pytest.fixture
def other_conversation(project, bk_user) -> Conversation:
    return Conversation.objects.create_for_project(project, owner=bk_user.pk)


@pytest.fixture
def runtime(conversation) -> RuntimeCaller:
    """A caller holding the token this conversation's Runtime was spawned with."""
    return RuntimeCaller(conversation)


@pytest.fixture(autouse=True)
def context_storage(settings, tmp_path) -> None:
    """Archive context blobs under the test's own directory rather than the shared default."""
    settings.AGENT_CONTEXT_STORAGE = {"backend": "host_tmp_path", "root": str(tmp_path / "blobs")}


class RuntimeCaller:
    """Drives the ingest endpoints the way a spawned Runtime does.

    :param conversation: Conversation whose state is being pushed.
    :param token: Token to present, defaulting to the one this conversation's Runtime is given.
    """

    def __init__(self, conversation: Conversation, token: str | None = None) -> None:
        self.conversation = conversation
        self.root = control_plane_path(conversation.id)
        self.client = Client()
        if token is None:
            token = mint_state_token(conversation.id, epoch=conversation.state_epoch)
        self.token = token

    def post(self, channel: str, records: list[dict[str, Any]]) -> Any:
        return self.client.post(
            f"{self.root}state/{channel}",
            data=json.dumps({"records": records}),
            content_type="application/json",
            headers=self._headers(),
        )

    def put_context(self, document: Any) -> Any:
        return self.put("context", document)

    def put(self, channel: str, document: Any) -> Any:
        return self.client.put(
            f"{self.root}state/{channel}",
            data=json.dumps(document),
            content_type="application/json",
            headers=self._headers(),
        )

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}


def messages(*seqs: int) -> list[dict[str, Any]]:
    return [{"seq": seq, "run_id": "run-a", "timestamp": TIMESTAMP, "message": {"n": seq}} for seq in seqs]


def ui_events(*seqs: int) -> list[dict[str, Any]]:
    return [{"seq": seq, "run_id": "run-a", "timestamp": TIMESTAMP, "event": {"type": "CUSTOM"}} for seq in seqs]


class RecordingProvider:
    """Stands in for the provider; only the lifetime renewal is reachable from the ingest."""

    def __init__(self) -> None:
        self.extended: list[str] = []
        self.error: Exception | None = None

    async def extend_lifetime(self, conversation_id: str) -> None:
        if self.error is not None:
            raise self.error
        self.extended.append(conversation_id)


@pytest.fixture(autouse=True)
def provider(monkeypatch) -> RecordingProvider:
    fake = RecordingProvider()
    monkeypatch.setattr(internal_api, "get_agent_runtime_provider", lambda: fake)
    return fake


# --- Pushing -------------------------------------------------------------------------------


def test_summary_follows_the_commit_even_when_results_arrive_out_of_order(runtime, project):
    # 两个版本的摘要按 commit 各自保存。后一轮先完成、重复上报，都不能把说明写到另一个版本上。
    first: dict[str, Any] = {"commit": "a" * 40, "tag": "v1", "run_id": "a", "context_version": 1, "completed": True}
    second: dict[str, Any] = {**first, "commit": "b" * 40, "tag": "v2", "run_id": "b", "context_version": 2}
    versions = {"v1", "v2"}
    get_summaries = async_to_sync(aget_version_summaries)

    # 两轮均未返回时就能发布，等待中的版本不会被过滤。
    for version in (first, second):
        assert runtime.put("checkpoint", {**version, "summary_status": "generating"}).status_code == HTTPStatus.OK
        assert async_to_sync(aversion_exists)(project, version["tag"])

    assert {item.status for item in get_summaries(project, versions).values()} == {"generating"}

    # 后一轮先返回。随后重报检查点，模拟登记回执丢失后的重试，不能把已完成的摘要重置成生成中。
    for version, summary in [(second, "新增预览"), (first, "加宽按钮"), (second, "重复结果")]:
        payload = {"commit": version["commit"], "summary": summary}
        assert runtime.put("checkpoint/summary", payload).status_code == HTTPStatus.OK
        assert runtime.put("checkpoint", {**version, "summary_status": "generating"}).status_code == HTTPStatus.OK

    results = get_summaries(project, versions)
    assert {tag: (item.status, item.summary) for tag, item in results.items()} == {
        "v1": ("ready", "加宽按钮"),
        "v2": ("ready", "新增预览"),
    }


def test_missing_failed_and_abandoned_summaries_do_not_prevent_publication(runtime, project, caplog):
    # 三种没有摘要的版本都要能发布：旧 Runtime 不上报生成标记，生成失败会回写 null，
    # 沙箱被回收则一直等不到结果。展示上都应落到 unavailable，不能因此挡住发布。
    base = {"run_id": "a", "context_version": 1, "completed": True}
    for tag, commit in [("old", "a" * 40), ("failed", "b" * 40), ("abandoned", "c" * 40)]:
        payload = {**base, "tag": tag, "commit": commit}
        # 旧版本不带 summary_status，登记后直接视为没有摘要，不会进入生成中。
        if tag != "old":
            payload["summary_status"] = "generating"

        assert runtime.put("checkpoint", payload).status_code == HTTPStatus.OK

    # null 表示这次没有生成可用说明，状态应记为 unavailable，并在控制面日志留下一条 warning。
    with caplog.at_level(logging.WARNING, logger="app_spark_api.agent.conversations.checkpoints"):
        assert runtime.put("checkpoint/summary", {"commit": "b" * 40, "summary": None}).status_code == HTTPStatus.OK

    assert any("b" * 40 in record.getMessage() for record in caplog.records)
    # 登记超过两分钟仍未回写时，不再显示生成中，避免前端一直轮询。
    runtime.conversation.checkpoints.filter(tag="abandoned").update(created_at=timezone.now() - timedelta(minutes=3))
    results = async_to_sync(aget_version_summaries)(project, {"old", "failed", "abandoned"})
    assert {item.status for item in results.values()} == {"unavailable"}
    assert all(async_to_sync(aversion_exists)(project, tag) for tag in results)


def test_a_pushed_batch_is_acknowledged_with_the_new_cursor(runtime: RuntimeCaller) -> None:
    response = runtime.post("messages", messages(1, 2))

    assert response.status_code == HTTPStatus.OK, response.content
    assert json.loads(response.content) == {"last_seq": 2}
    assert state.last_seq(runtime.conversation.id, state.MESSAGE_CHANNEL) == 2


def test_the_two_channels_are_separate_endpoints(runtime: RuntimeCaller) -> None:
    assert runtime.post("messages", messages(1, 2)).status_code == HTTPStatus.OK

    response = runtime.post("ui-events", ui_events(1))

    assert json.loads(response.content) == {"last_seq": 1}
    assert state.last_seq(runtime.conversation.id, state.MESSAGE_CHANNEL) == 2


def test_a_redelivered_batch_is_acknowledged_the_same_way(runtime: RuntimeCaller) -> None:
    """This is what makes the Runtime free to retry whenever an answer goes missing."""
    first = runtime.post("messages", messages(1, 2))

    second = runtime.post("messages", messages(1, 2))

    assert json.loads(second.content) == json.loads(first.content) == {"last_seq": 2}


def test_a_batch_that_would_leave_a_gap_is_answered_with_the_real_cursor(
    runtime: RuntimeCaller,
) -> None:
    """The answer is what the Runtime rewinds to, so it has to be the truth, not the request."""
    runtime.post("messages", messages(1))

    response = runtime.post("messages", messages(9, 10))

    assert json.loads(response.content) == {"last_seq": 1}


def ending_a_run(seq: int, event_type: str) -> list[dict[str, Any]]:
    return [{"seq": seq, "run_id": "run-a", "timestamp": TIMESTAMP, "event": {"type": event_type}}]


@pytest.mark.parametrize("event_type", ["RUN_FINISHED", "RUN_ERROR"])
def test_the_end_of_a_run_renews_its_runtime(runtime: RuntimeCaller, provider: RecordingProvider, event_type) -> None:
    """A turn outlives the client's stream, so its last event arriving here is when it is over."""
    assert runtime.post("ui-events", ui_events(1)).status_code == HTTPStatus.OK
    assert provider.extended == []

    assert runtime.post("ui-events", ending_a_run(2, event_type)).status_code == HTTPStatus.OK

    assert provider.extended == [str(runtime.conversation.id)]


def test_a_failed_renewal_does_not_refuse_the_batch(runtime: RuntimeCaller, provider: RecordingProvider) -> None:
    """The batch is stored already: refusing it would only make the Runtime send it again."""
    provider.error = RuntimeError("control plane down")

    response = runtime.post("ui-events", ending_a_run(1, "RUN_FINISHED"))

    assert response.status_code == HTTPStatus.OK, response.content
    assert state.last_seq(runtime.conversation.id, state.UI_EVENT_CHANNEL) == 1


def test_a_malformed_record_is_refused(runtime: RuntimeCaller) -> None:
    response = runtime.post("messages", [{"seq": 0, "run_id": "a", "timestamp": TIMESTAMP}])

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    body = json.loads(response.content)
    assert body["code"] == "VALIDATION_ERROR"
    # Located inside the list as sent, without the view's parameter name.
    assert [error["loc"] for error in body["data"]] == [["body", "records", 0, "seq"]]
    assert body["detail"] == "Request validation failed: body.records[0].seq: Input should be greater than 0"


def test_a_context_document_is_archived_as_it_arrived(runtime: RuntimeCaller) -> None:
    """Stored verbatim: this service does not need to understand the Runtime's schema, and a
    validation of its own here would have to be kept in step with every change to it."""
    document = {"schema_version": 3, "context_version": 4, "messages": [{"kind": "request"}]}

    response = runtime.put_context(document)

    assert json.loads(response.content) == {"context_version": 4}
    assert state.load_context(runtime.conversation.id) == document


def test_a_context_without_a_version_is_refused(runtime: RuntimeCaller) -> None:
    response = runtime.put_context({"messages": []})

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert json.loads(response.content)["code"] == "INVALID_CONVERSATION_STATE"


def test_a_context_body_that_is_not_an_object_is_refused(runtime: RuntimeCaller) -> None:
    response = runtime.put_context([1, 2])

    assert response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert json.loads(response.content)["code"] == "JSON_OBJECT_REQUIRED"


def test_a_context_larger_than_djangos_default_body_limit_is_still_archived(
    runtime: RuntimeCaller,
) -> None:
    """A real context runs to megabytes; Django refuses bodies over 2.5MB unless told otherwise.

    Worth its own test because the failure is silent rather than loud: ``request.body`` raises
    ``RequestDataTooBig``, the endpoint answers 400, and the Runtime files that under "retry
    later" and keeps retrying forever. Nothing surfaces except a growing replication lag, and
    the conversation's only cold-start source never lands.
    """
    filler = "x" * (3 * 1024 * 1024)
    document = {"schema_version": 3, "context_version": 1, "messages": [{"text": filler}]}

    response = runtime.put_context(document)

    assert response.status_code == HTTPStatus.OK, response.content[:200]
    assert json.loads(response.content) == {"context_version": 1}
    stored = state.load_context(runtime.conversation.id)
    assert stored is not None
    assert stored["messages"][0]["text"] == filler


def test_a_message_batch_larger_than_djangos_default_body_limit_is_still_stored(
    runtime: RuntimeCaller,
) -> None:
    """The same limit applies to the append endpoints, which carry whole model messages."""
    filler = "y" * (1024 * 1024)
    batch = [{"seq": seq, "run_id": "run-a", "timestamp": TIMESTAMP, "message": {"text": filler}} for seq in (1, 2, 3)]

    response = runtime.post("messages", batch)

    assert response.status_code == HTTPStatus.OK, response.content[:200]
    assert json.loads(response.content) == {"last_seq": 3}


# --- Who is allowed to push ------------------------------------------------------------------


def test_an_unauthenticated_push_is_refused(conversation) -> None:
    caller = RuntimeCaller(conversation, token="")

    response = caller.post("messages", messages(1))
    assert response.status_code == HTTPStatus.UNAUTHORIZED
    assert json.loads(response.content)["code"] == "AUTHENTICATION_REQUIRED"


def test_a_forged_token_is_refused(conversation) -> None:
    caller = RuntimeCaller(conversation, token=f"{conversation.id}:not-a-signature")

    response = caller.post("messages", messages(1))
    assert response.status_code == HTTPStatus.UNAUTHORIZED
    assert json.loads(response.content)["code"] == "AUTHENTICATION_REQUIRED"


def test_a_token_for_another_conversation_cannot_write_into_this_one(
    conversation,
    other_conversation,
) -> None:
    """A Runtime that learns somebody else's address still holds only its own token."""
    caller = RuntimeCaller(
        other_conversation,
        token=mint_state_token(conversation.id, epoch=conversation.state_epoch),
    )

    response = caller.post("messages", messages(1))

    assert response.status_code == HTTPStatus.NOT_FOUND
    assert json.loads(response.content)["code"] == "CONVERSATION_NOT_FOUND"
    assert state.last_seq(other_conversation.id, state.MESSAGE_CHANNEL) == 0


def test_a_token_for_a_conversation_that_is_gone_writes_nothing(conversation) -> None:
    caller = RuntimeCaller(conversation)
    conversation.delete()

    assert caller.post("messages", messages(1)).status_code == HTTPStatus.NOT_FOUND


def test_a_revoked_token_can_no_longer_write(conversation) -> None:
    """A Runtime this service lost track of keeps a valid signature, so it needs cutting off.

    The process may well still be alive and still pushing -- terminating it is best-effort --
    which is exactly why the epoch, and not the provider's bookkeeping, is what decides.
    """
    stale = RuntimeCaller(conversation)
    assert stale.post("messages", messages(1)).status_code == HTTPStatus.OK

    async_to_sync(services.revoke_state_access)(conversation)

    assert stale.post("messages", messages(2)).status_code == HTTPStatus.NOT_FOUND
    assert stale.put_context({"context_version": 1}).status_code == HTTPStatus.NOT_FOUND
    # Refused, not merely unacknowledged: nothing of the revoked generation got in.
    assert state.last_seq(conversation.id, state.MESSAGE_CHANNEL) == 1


def test_a_replacement_runtime_is_authorized_after_a_revocation(conversation) -> None:
    """Revoking must cut off the old generation without locking the conversation itself."""
    async_to_sync(services.revoke_state_access)(conversation)

    fresh = RuntimeCaller(conversation)

    assert fresh.post("messages", messages(1)).status_code == HTTPStatus.OK


def test_a_logged_in_user_has_no_reason_to_reach_this_and_cannot(api_client, conversation) -> None:
    """Session auth is not enough: these endpoints only ever answer to a Runtime's token."""
    response = api_client.post(
        f"{control_plane_path(conversation.id)}state/messages",
        data=json.dumps({"records": messages(1)}),
        content_type="application/json",
    )

    assert response.status_code == HTTPStatus.UNAUTHORIZED
