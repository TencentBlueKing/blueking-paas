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

"""What the client sends, and what it does when the answer is not a healthy Runtime's.

The happy paths are covered by ``tests/api/test_conversations.py``, which drives a real agent
process. What a healthy agent cannot be asked to do is misbehave, so the answers here are
staged with ``MockTransport`` -- httpx's own seam, which lets a test dictate a reply without a
socket, a port, or a server thread anywhere in sight.

The one exception is the dead port below, which starts nothing either but is a genuine
OS-level connection refusal rather than an assumption about which exception httpx would raise.
"""

from __future__ import annotations

import asyncio
import json
import socket
from typing import TYPE_CHECKING

import httpx2
import pytest

from app_spark_api.agent.runtime.client import AgentRuntimeClient
from app_spark_api.agent.runtime.constants import PreviewStartOutcome
from app_spark_api.agent.runtime.entities import (
    AgentRuntimeHandle,
    AskUserAnswerInput,
    AskUserResponseInput,
    AttachmentInput,
)
from app_spark_api.agent.runtime.exceptions import (
    AgentAskUserConflictError,
    AgentAskUserValidationError,
    AgentBusyError,
    AgentPreviewPortTakenError,
    AgentRunStartTimeout,
    AgentRunSubmissionUncertainError,
    AgentUnavailableError,
)

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

CONVERSATION_ID = "6f1c5f6e-0a5d-4f4a-9a1e-1f4f0f2b3c4d"
RUNTIME_TOKEN = "runtime-token-for-client-tests"
HANDLE = AgentRuntimeHandle(
    conversation_id=CONVERSATION_ID,
    base_url="http://runtime.invalid",
    runtime_token=RUNTIME_TOKEN,
)

Route = tuple[int, bytes]


def runtime_answering(routes: dict[str, Route], recorder: list[httpx2.Request] | None = None) -> AgentRuntimeClient:
    """Return a client whose Runtime answers exactly what the test dictates.

    :param routes: Path to the ``(status, body)`` it should be answered with.
    :param recorder: Collects the requests as they are sent, for tests that care what was said
        rather than what came back.
    """

    def handle(request: httpx2.Request) -> httpx2.Response:
        if recorder is not None:
            recorder.append(request)
        status, body = routes.get(request.url.path, (404, b'{"detail":"no such route"}'))

        # Handed over as an async iterable rather than as bytes: a Response built from bytes
        # arrives already consumed, and `/runs` is read as a stream.
        async def body_stream():
            yield body

        return httpx2.Response(status, content=body_stream(), headers={"Content-Type": "application/json"})

    return AgentRuntimeClient(HANDLE, transport=httpx2.MockTransport(handle))


@pytest.fixture
def dead_handle() -> AgentRuntimeHandle:
    """A handle pointing at a port that has just been given up.

    This is what a Runtime that died, or was never spawned, looks like from here.
    """
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return AgentRuntimeHandle(
        conversation_id=CONVERSATION_ID,
        base_url=f"http://127.0.0.1:{port}",
        runtime_token=RUNTIME_TOKEN,
    )


# --- What the client sends ----------------------------------------------------------------


async def test_a_turn_is_submitted_as_one_new_agui_message():
    """The Runtime owns the history, so a turn carries the new message and nothing else."""
    sent: list[httpx2.Request] = []
    client = runtime_answering({"/runs": (200, b"data: {}\n\n")}, recorder=sent)

    run = await client.start_run(content="write my first note", context_version=7)

    body = json.loads(sent[0].content)
    assert body["threadId"] == CONVERSATION_ID
    assert body["runId"] == run.run_id
    assert body["protocolVersion"] == "1.0"
    assert body["forwardedProps"]["contextVersion"] == 7
    assert [(m["role"], m["content"]) for m in body["messages"]] == [("user", "write my first note")]
    assert sent[0].headers["accept"] == "text/event-stream"
    assert sent[0].headers["authorization"] == f"Bearer {RUNTIME_TOKEN}"
    assert "modelId" not in body["forwardedProps"]


async def test_a_turn_names_its_model_in_forwarded_props():
    sent: list[httpx2.Request] = []
    client = runtime_answering({"/runs": (200, b"data: {}\n\n")}, recorder=sent)

    run = await client.start_run(content="hello", context_version=3, model_id="hy3")
    await run.aclose()

    body = json.loads(sent[0].content)
    assert body["forwardedProps"] == {"contextVersion": 3, "modelId": "hy3"}


async def test_a_turn_on_a_text_only_model_tells_the_runtime_to_send_no_images():
    sent: list[httpx2.Request] = []
    client = runtime_answering({"/runs": (200, b"data: {}\n\n")}, recorder=sent)

    run = await client.start_run(content="hello", context_version=3, image_input=False)
    await run.aclose()

    body = json.loads(sent[0].content)
    assert body["forwardedProps"] == {"contextVersion": 3, "imageInput": False}


async def test_images_are_sent_as_image_parts_and_other_files_as_documents():
    """Only an image part can reach the model as an image; every other file goes through the workspace."""
    sent: list[httpx2.Request] = []
    client = runtime_answering({"/runs": (200, b"data: {}\n\n")}, recorder=sent)
    attachments = [
        AttachmentInput(url="app-spark-attachment://a", mime_type="image/png", is_image=True),
        AttachmentInput(url="app-spark-attachment://b", mime_type="text/csv"),
    ]

    run = await client.start_run(content="", context_version=3, attachments=attachments)
    await run.aclose()

    [message] = json.loads(sent[0].content)["messages"]
    assert message["content"] == [
        {"type": "image", "source": {"type": "url", "value": "app-spark-attachment://a", "mimeType": "image/png"}},
        {"type": "document", "source": {"type": "url", "value": "app-spark-attachment://b", "mimeType": "text/csv"}},
    ]


async def test_every_runtime_client_request_uses_the_handle_bearer():
    sent: list[httpx2.Request] = []
    client = runtime_answering(
        {
            "/health": (
                200,
                json.dumps(
                    {
                        "model": "fake:write-file",
                        "conversation_id": None,
                        "context_version": 0,
                        "log_seq": 0,
                        "ui_event_seq": 0,
                        "running": False,
                        "replication_pending": False,
                        "dev_server_status": "not_started",
                        "run_id": None,
                        "model_ready": True,
                    }
                ).encode(),
            ),
            "/ui-events": (200, b'{"since": 0, "last_seq": 0, "records": []}'),
            "/runs": (200, b"data: {}\n\n"),
        },
        recorder=sent,
    )

    await client.health()
    await client.read_ui_events()
    run = await client.start_run(content="hello", context_version=0)
    await run.aclose()

    assert [request.headers["authorization"] for request in sent] == [
        f"Bearer {RUNTIME_TOKEN}",
        f"Bearer {RUNTIME_TOKEN}",
        f"Bearer {RUNTIME_TOKEN}",
    ]


async def test_provider_port_header_is_sent_alongside_the_runtime_bearer():
    """An E2B proxy token and an Agent Runtime token protect different HTTP hops."""
    sent: list[httpx2.Request] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(
            200,
            json={
                "model": "fake:write-file",
                "conversation_id": None,
                "context_version": 0,
                "log_seq": 0,
                "ui_event_seq": 0,
                "running": False,
                "replication_pending": False,
                "dev_server_status": "not_started",
                "run_id": None,
                "model_ready": True,
            },
        )

    handle = AgentRuntimeHandle(
        conversation_id=CONVERSATION_ID,
        base_url="http://runtime.invalid",
        runtime_token=RUNTIME_TOKEN,
        http_headers={"X-Access-Token": "sandbox-token"},
    )
    await AgentRuntimeClient(handle, transport=httpx2.MockTransport(respond)).health()

    assert sent[0].headers["x-access-token"] == "sandbox-token"
    assert sent[0].headers["authorization"] == f"Bearer {RUNTIME_TOKEN}"
    assert "sandbox-token" not in repr(handle)


async def test_each_turn_gets_its_own_run_id():
    """The Runtime refuses a replayed one, so the id cannot be reused between turns."""
    client = runtime_answering({"/runs": (200, b"data: {}\n\n")})

    first = await client.start_run(content="one", context_version=0)
    second = await client.start_run(content="two", context_version=0)

    assert first.run_id != second.run_id


async def test_the_accepted_stream_is_forwarded_byte_for_byte():
    """Nothing here parses AG-UI: whatever the Runtime wrote is what the caller gets."""
    stream = b'data: {"type":"RUN_STARTED"}\n\ndata: {"type":"RUN_FINISHED"}\n\n'
    client = runtime_answering({"/runs": (200, stream)})

    run = await client.start_run(content="hello", context_version=0)

    assert b"".join([chunk async for chunk in run.aiter_bytes()]) == stream


async def test_a_cursor_is_passed_through_to_the_drain():
    sent: list[httpx2.Request] = []
    client = runtime_answering(
        {"/ui-events": (200, b'{"since": 3, "last_seq": 4, "records": [{"seq": 4}]}')},
        recorder=sent,
    )

    page = await client.read_ui_events(since=3, limit=10)

    assert dict(sent[0].url.params) == {"since": "3", "limit": "10"}
    assert page.exhausted is True


# --- What the client does when the answer is wrong -----------------------------------------


async def test_health_reports_a_runtime_that_is_not_listening(dead_handle):
    with pytest.raises(AgentUnavailableError, match="Could not reach"):
        await AgentRuntimeClient(dead_handle).health()


async def test_reading_events_reports_a_runtime_that_is_not_listening(dead_handle):
    with pytest.raises(AgentUnavailableError, match="Could not reach"):
        await AgentRuntimeClient(dead_handle).read_ui_events()


async def test_starting_a_run_reports_a_runtime_that_is_not_listening(dead_handle):
    with pytest.raises(AgentUnavailableError, match="Could not start a run"):
        await AgentRuntimeClient(dead_handle).start_run(content="hello", context_version=0)


async def test_a_non_json_body_is_reported_as_such():
    client = runtime_answering({"/health": (200, b"<html>502 Bad Gateway</html>")})

    with pytest.raises(AgentUnavailableError, match="non-JSON"):
        await client.health()


async def test_an_unexpected_status_is_reported_with_the_bodys_explanation():
    client = runtime_answering({"/ui-events": (500, b'{"detail":"state directory is gone"}')})

    with pytest.raises(AgentUnavailableError, match="state directory is gone"):
        await client.read_ui_events(since=3, limit=10)


async def test_a_refused_run_carries_the_runtimes_own_reason():
    """A 409 is the one refusal with a meaning of its own, and it keeps its own exception type."""
    client = runtime_answering({"/runs": (409, b'{"detail":"a run is already in progress"}')})

    with pytest.raises(AgentBusyError, match="a run is already in progress"):
        await client.start_run(content="hello", context_version=1)


async def test_any_other_refusal_is_not_mistaken_for_a_busy_runtime():
    client = runtime_answering({"/runs": (422, b'{"detail":"contextVersion is stale"}')})

    with pytest.raises(AgentUnavailableError, match="contextVersion is stale") as exc_info:
        await client.start_run(content="hello", context_version=1)
    assert not isinstance(exc_info.value, AgentBusyError)


async def test_a_refusal_that_is_not_json_still_says_something_useful():
    client = runtime_answering({"/runs": (503, b"upstream connect error")})

    with pytest.raises(AgentUnavailableError, match="upstream connect error"):
        await client.start_run(content="hello", context_version=1)


async def test_start_run_sends_ask_user_responses_with_empty_messages():
    sent: list[httpx2.Request] = []
    client = runtime_answering({"/runs": (200, b"")}, sent)

    run = await client.start_run(
        context_version=2,
        ask_user_responses=[
            AskUserResponseInput(
                tool_call_id="call-ask-1",
                answers=(
                    AskUserAnswerInput(header="Style", selected=("Bold",)),
                    AskUserAnswerInput(header="Features", custom_answer="Keyboard only"),
                ),
            )
        ],
    )
    await run.aclose()

    body = json.loads(sent[0].content)
    assert body["messages"] == []
    assert body["forwardedProps"]["askUserResponses"] == [
        {
            "toolCallId": "call-ask-1",
            "answers": [
                {"header": "Style", "selected": ["Bold"]},
                {"header": "Features", "selected": [], "customAnswer": "Keyboard only"},
            ],
            "cancelled": False,
        }
    ]


async def test_ask_user_refusals_keep_distinct_conflict_and_validation_errors():
    conflict_client = runtime_answering(
        {"/runs": (409, b'{"detail":{"code":"ask_user_conflict","message":"No pending questions."}}')}
    )
    with pytest.raises(AgentAskUserConflictError, match=r"No pending questions\."):
        await conflict_client.start_run(
            context_version=1,
            ask_user_responses=[AskUserResponseInput(tool_call_id="call-ask-1", cancelled=True)],
        )

    invalid_client = runtime_answering(
        {"/runs": (422, b'{"detail":{"code":"ask_user_response_invalid","message":"Invalid option selected."}}')}
    )
    with pytest.raises(AgentAskUserValidationError, match=r"Invalid option selected\."):
        await invalid_client.start_run(
            context_version=1,
            ask_user_responses=[AskUserResponseInput(tool_call_id="call-ask-1", cancelled=True)],
        )


async def test_unrelated_422_on_ask_user_run_is_not_mistaken_for_invalid_answers():
    """A 422 for protocolVersion or forwardedProps.modelId must stay AgentUnavailableError."""
    client = runtime_answering(
        {
            "/runs": (
                422,
                b'{"detail":"forwardedProps.modelId is only accepted when the model is called through the gateway."}',
            )
        }
    )

    with pytest.raises(AgentUnavailableError, match=r"forwardedProps\.modelId") as exc_info:
        await client.start_run(
            context_version=1,
            model_id="hy3",
            ask_user_responses=[AskUserResponseInput(tool_call_id="call-ask-1", cancelled=True)],
        )
    assert not isinstance(exc_info.value, AgentAskUserValidationError)


# --- Cold-start restores ---------------------------------------------------------------------

# Path of each restore endpoint, and how the client is asked to call it.
RESTORES: dict[str, Callable[[AgentRuntimeClient], Awaitable[object]]] = {
    "/context": lambda client: client.restore_context({}, if_match=0, log_seq=0, ui_event_seq=0),
    "/cursors": lambda client: client.restore_cursors(log_seq=0, ui_event_seq=0),
    "/workspace/restore": lambda client: client.restore_workspace("a" * 40),
}


async def test_a_restored_workspace_reports_what_the_runtime_did():
    client = runtime_answering({"/workspace/restore": (200, b'{"outcome":"superseded"}')})

    assert await client.restore_workspace("a" * 40) == "superseded"


@pytest.mark.parametrize("path", RESTORES)
async def test_a_busy_runtime_refuses_every_restore_as_busy(path):
    client = runtime_answering({path: (409, b'{"detail":"a run is already in progress"}')})

    with pytest.raises(AgentBusyError, match="a run is already in progress"):
        await RESTORES[path](client)


@pytest.mark.parametrize("path", RESTORES)
async def test_any_other_restore_refusal_is_not_mistaken_for_a_busy_runtime(path):
    client = runtime_answering({path: (500, b'{"detail":"commit is not on the remote"}')})

    with pytest.raises(AgentUnavailableError, match="commit is not on the remote") as exc_info:
        await RESTORES[path](client)
    assert not isinstance(exc_info.value, AgentBusyError)


@pytest.mark.parametrize("path", RESTORES)
async def test_a_restore_reports_a_runtime_that_is_not_listening(path, dead_handle):
    with pytest.raises(AgentUnavailableError, match="Could not restore"):
        await RESTORES[path](AgentRuntimeClient(dead_handle))


# --- Stopping a run ----------------------------------------------------------------------------


async def test_a_stop_names_the_run_it_means() -> None:
    sent: list[httpx2.Request] = []
    client = runtime_answering({"/runs/run-1/stop": (202, b'{"run_id":"run-1","stopping":true}')}, sent)

    assert await client.stop_run("run-1") is True
    assert [(request.method, request.url.path) for request in sent] == [("POST", "/runs/run-1/stop")]
    assert sent[0].headers["Authorization"] == f"Bearer {RUNTIME_TOKEN}"


async def test_a_run_that_is_not_in_progress_is_reported_rather_than_raised() -> None:
    client = runtime_answering({"/runs/run-1/stop": (404, b'{"detail":"No such run in progress."}')})

    assert await client.stop_run("run-1") is False


async def test_any_other_answer_to_a_stop_is_a_runtime_failure() -> None:
    client = runtime_answering({"/runs/run-1/stop": (500, b"boom")})

    with pytest.raises(AgentUnavailableError, match="500"):
        await client.stop_run("run-1")


async def test_a_stop_that_cannot_reach_the_runtime_is_a_runtime_failure(dead_handle: AgentRuntimeHandle) -> None:
    with pytest.raises(AgentUnavailableError, match="stop run run-1"):
        await AgentRuntimeClient(dead_handle).stop_run("run-1")


# --- Attaching to a run stream -----------------------------------------------------------------


async def test_attaching_to_a_run_streams_its_events() -> None:
    sent: list[httpx2.Request] = []
    payload = b'data: {"type":"RUN_STARTED","runId":"run-1"}\n\ndata: {"type":"RUN_FINISHED"}\n\n'
    client = runtime_answering({"/runs/run-1/stream": (200, payload)}, sent)

    run = await client.attach_run("run-1")
    assert run is not None
    assert run.run_id == "run-1"
    chunks = [chunk async for chunk in run.aiter_bytes()]
    assert b"".join(chunks) == payload
    assert [(request.method, request.url.path) for request in sent] == [("GET", "/runs/run-1/stream")]
    assert sent[0].headers["Authorization"] == f"Bearer {RUNTIME_TOKEN}"
    assert sent[0].headers["Accept"] == "text/event-stream"


@pytest.mark.parametrize("operation", ["start", "attach"])
async def test_silent_runtime_cannot_hold_stream_handshake_forever(operation):
    requests = []

    async def never_answer(request):
        requests.append(request.url.path)
        await asyncio.Event().wait()

    client = AgentRuntimeClient(HANDLE, timeout_seconds=0.02, transport=httpx2.MockTransport(never_answer))
    async with asyncio.timeout(1):
        if operation == "start":
            with pytest.raises(AgentRunStartTimeout):
                await client.start_run(content="hello", context_version=0, run_id="first")
            assert requests == ["/runs", "/runs/first/stream"]
        else:
            with pytest.raises(AgentUnavailableError):
                await client.attach_run("first")
            assert requests == ["/runs/first/stream"]


async def test_lost_post_headers_reattach_once_without_limiting_stream_duration():
    requests = []

    async def slow_body():
        await asyncio.sleep(0.05)
        yield b"data: {}\n\n"

    async def handle(request):
        requests.append((request.method, request.url.path))
        if request.method == "POST":
            await asyncio.Event().wait()
        return httpx2.Response(200, content=slow_body())

    client = AgentRuntimeClient(HANDLE, timeout_seconds=0.02, transport=httpx2.MockTransport(handle))
    async with asyncio.timeout(1):
        run = await client.start_run(content="hello", context_version=0, run_id="first")
        assert [chunk async for chunk in run.aiter_bytes()] == [b"data: {}\n\n"]
    assert requests == [("POST", "/runs"), ("GET", "/runs/first/stream")]


async def test_refusal_body_also_has_a_deadline():
    async def silent_body():
        await asyncio.Event().wait()
        yield b""

    def refuse(request):
        return httpx2.Response(409, content=silent_body())

    client = AgentRuntimeClient(HANDLE, timeout_seconds=0.02, transport=httpx2.MockTransport(refuse))
    async with asyncio.timeout(1):
        with pytest.raises(AgentUnavailableError, match="start a run"):
            await client.start_run(content="hello", context_version=0)


async def test_attaching_to_a_run_not_in_progress_returns_none() -> None:
    client = runtime_answering({"/runs/run-1/stream": (404, b'{"detail":"No such run in progress."}')})

    assert await client.attach_run("run-1") is None


async def test_any_other_answer_to_attaching_is_a_runtime_failure() -> None:
    client = runtime_answering({"/runs/run-1/stream": (500, b'{"detail":"boom"}')})

    with pytest.raises(AgentUnavailableError, match="500"):
        await client.attach_run("run-1")


async def test_attaching_that_cannot_reach_the_runtime_is_a_runtime_failure(
    dead_handle: AgentRuntimeHandle,
) -> None:
    with pytest.raises(AgentUnavailableError, match="attach to run run-1"):
        await AgentRuntimeClient(dead_handle).attach_run("run-1")


async def test_attach_run_closes_response_and_client_and_wraps_http_error_on_refusal_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed_response = False
    closed_client = False

    class RecordingResponse:
        status_code = 500

        async def aread(self) -> bytes:
            raise httpx2.ReadTimeout("timed out reading error body")

        async def aclose(self) -> None:
            nonlocal closed_response
            closed_response = True

    class RecordingClient:
        def build_request(self, method: str, url: str, **kwargs: object) -> object:
            return (method, url, kwargs)

        async def send(self, request: object, *, stream: bool = False) -> RecordingResponse:
            return RecordingResponse()

        async def aclose(self) -> None:
            nonlocal closed_client
            closed_client = True

    client = runtime_answering({})
    monkeypatch.setattr(client, "_new_http_client", lambda _timeout: RecordingClient())

    with pytest.raises(AgentUnavailableError, match="attach to run run-1"):
        await client.attach_run("run-1")

    assert closed_response is True
    assert closed_client is True


async def test_start_run_wraps_http_error_on_refusal_read_instead_of_response_not_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed_response = False
    closed_client = False

    class UnreadConflictResponse:
        status_code = 409

        async def aread(self) -> bytes:
            raise httpx2.ReadTimeout("timed out reading 409 body")

        def json(self) -> object:
            raise httpx2.ResponseNotRead

        async def aclose(self) -> None:
            nonlocal closed_response
            closed_response = True

    class RecordingClient:
        def build_request(self, method: str, url: str, **kwargs: object) -> object:
            return (method, url, kwargs)

        async def send(self, request: object, *, stream: bool = False) -> UnreadConflictResponse:
            return UnreadConflictResponse()

        async def aclose(self) -> None:
            nonlocal closed_client
            closed_client = True

    client = runtime_answering({})
    monkeypatch.setattr(client, "_new_http_client", lambda _timeout: RecordingClient())

    with pytest.raises(AgentUnavailableError, match="start a run") as exc_info:
        await client.start_run(content="hi", context_version=0, run_id="run-1")

    assert not isinstance(exc_info.value, AgentRunSubmissionUncertainError)
    assert closed_response is True
    assert closed_client is True


@pytest.mark.parametrize(
    "transport_error",
    [
        httpx2.ReadError("connection reset before headers"),
        httpx2.RemoteProtocolError("server disconnected before headers"),
    ],
)
async def test_start_run_marks_pre_header_read_or_protocol_errors_as_uncertain(
    transport_error: httpx2.HTTPError,
) -> None:
    def drop(_request: httpx2.Request) -> httpx2.Response:
        raise transport_error

    client = AgentRuntimeClient(HANDLE, transport=httpx2.MockTransport(drop))

    with pytest.raises(AgentRunSubmissionUncertainError) as exc_info:
        await client.start_run(content="hi", context_version=0, run_id="run-uncertain")

    assert exc_info.value.__cause__ is transport_error


@pytest.mark.parametrize(
    "read_error",
    [
        httpx2.ReadError("reset mid refusal body"),
        httpx2.RemoteProtocolError("closed mid refusal body"),
    ],
)
async def test_start_run_treats_mid_refusal_read_error_as_definite_refusal_not_uncertain(
    monkeypatch: pytest.MonkeyPatch,
    read_error: httpx2.HTTPError,
) -> None:
    """Once a non-200 status line arrived, a body read error must not be misclassified as uncertain."""

    class MidRefusalDropResponse:
        status_code = 409

        async def aread(self) -> bytes:
            raise read_error

        async def aclose(self) -> None:
            return None

    class RecordingClient:
        def build_request(self, method: str, url: str, **kwargs: object) -> object:
            return (method, url, kwargs)

        async def send(self, request: object, *, stream: bool = False) -> MidRefusalDropResponse:
            return MidRefusalDropResponse()

        async def aclose(self) -> None:
            return None

    client = runtime_answering({})
    monkeypatch.setattr(client, "_new_http_client", lambda _timeout: RecordingClient())

    with pytest.raises(AgentUnavailableError, match="start a run") as exc_info:
        await client.start_run(content="hi", context_version=0, run_id="run-refused")

    assert not isinstance(exc_info.value, AgentRunSubmissionUncertainError)


async def test_attach_run_still_closes_client_when_refusal_response_close_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed_client = False

    class FailingCloseResponse:
        status_code = 404
        text = "not found"

        async def aread(self) -> bytes:
            return b"not found"

        def json(self) -> object:
            raise json.JSONDecodeError("not json", "not found", 0)

        async def aclose(self) -> None:
            raise httpx2.CloseError("close failed")

    class RecordingClient:
        def build_request(self, method: str, url: str, **kwargs: object) -> object:
            return (method, url, kwargs)

        async def send(self, request: object, *, stream: bool = False) -> FailingCloseResponse:
            return FailingCloseResponse()

        async def aclose(self) -> None:
            nonlocal closed_client
            closed_client = True

    client = runtime_answering({})
    monkeypatch.setattr(client, "_new_http_client", lambda _timeout: RecordingClient())

    with pytest.raises(AgentUnavailableError, match="attach to run run-1"):
        await client.attach_run("run-1")

    assert closed_client is True


async def test_agent_run_aclose_still_closes_client_when_response_close_fails() -> None:
    closed_client = False

    class FailingResponse:
        async def aclose(self) -> None:
            raise RuntimeError("response close failed")

    class RecordingClient:
        async def aclose(self) -> None:
            nonlocal closed_client
            closed_client = True

    from app_spark_api.agent.runtime.client import AgentRun

    run = AgentRun("run-1", RecordingClient(), FailingResponse())  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="response close failed"):
        await run.aclose()

    assert closed_client is True


# --- Starting the preview ----------------------------------------------------------------------


async def test_a_start_under_way_is_reported_as_starting() -> None:
    sent: list[httpx2.Request] = []
    client = runtime_answering({"/preview/start": (202, b"")}, sent)

    assert await client.start_preview() is PreviewStartOutcome.STARTING
    assert [(request.method, request.url.path) for request in sent] == [("POST", "/preview/start")]
    assert sent[0].headers["Authorization"] == f"Bearer {RUNTIME_TOKEN}"


async def test_a_workspace_without_a_project_is_an_outcome_rather_than_a_failure() -> None:
    """一个还没写出代码的项目是常态：进入时自动拉起预览，不该因此报错。"""
    client = runtime_answering(
        {"/preview/start": (409, b'{"detail":{"code":"no_project","message":"No project yet."}}')}
    )

    assert await client.start_preview() is PreviewStartOutcome.NO_PROJECT


async def test_a_port_held_by_someone_else_is_its_own_refusal() -> None:
    client = runtime_answering(
        {"/preview/start": (409, b'{"detail":{"code":"port_taken","message":"owned by another process"}}')}
    )

    with pytest.raises(AgentPreviewPortTakenError, match="owned by another process"):
        await client.start_preview()


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param((409, b'{"detail":"some other conflict"}'), id="a-conflict-without-a-known-code"),
        pytest.param((500, b"boom"), id="a-server-error"),
    ],
)
async def test_any_other_answer_to_a_preview_start_is_a_runtime_failure(answer: Route) -> None:
    client = runtime_answering({"/preview/start": answer})

    with pytest.raises(AgentUnavailableError, match=str(answer[0])) as exc_info:
        await client.start_preview()
    assert not isinstance(exc_info.value, AgentPreviewPortTakenError)


async def test_a_preview_start_that_cannot_reach_the_runtime_is_a_runtime_failure(
    dead_handle: AgentRuntimeHandle,
) -> None:
    with pytest.raises(AgentUnavailableError, match="start the preview"):
        await AgentRuntimeClient(dead_handle).start_preview()
