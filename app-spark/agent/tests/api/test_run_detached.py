"""A run belongs to the Runtime, not to the connection that started it.

The SSE response only follows a run. These tests pin down the two consequences: a client that
hangs up leaves a turn that still runs to its end and lands like any other, and the way to end a
turn early is to ask for it, by name, with ``POST /runs/{run_id}/stop``.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import httpx2
import pytest
from fastapi import FastAPI
from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import BinaryContent, ModelMessage, SystemPromptPart, UserPromptPart
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel

from app_spark_agent.control_plane import AttachmentMeta, AttachmentSource
from app_spark_agent.server.runtime import ConversationRuntime
from tests.api.support import (
    AUTH_HEADERS,
    BUSY_TIMEOUT_SECONDS,
    build_test_client,
    http_client,
)
from tests.support.ag_ui import SSE_HEADERS, run_body, sse_events
from tests.support.fake_models import gated_model

# Every test here starts a fresh Runtime, so any conversation id is a valid one to begin with.
CONVERSATION_ID = str(uuid4())


async def post_run(
    client: httpx2.AsyncClient,
    *,
    run_id: str,
    prompt: str = "hello",
    context_version: int = 0,
) -> httpx2.Response:
    """Post a turn of the shared conversation, with a run id the test chose and can stop by."""
    return await client.post(
        "/runs",
        headers=SSE_HEADERS,
        json=run_body(
            conversation_id=CONVERSATION_ID,
            run_id=run_id,
            context_version=context_version,
            prompt=prompt,
        ),
    )


async def wait_until_running(client: httpx2.AsyncClient, run_id: str) -> None:
    """Block until the named run has started, not merely been admitted.

    ``running`` goes true as soon as the guard is taken, which is a few awaits before the run
    exists to be stopped or named; a test acting on it in that window would race the handshake.
    """
    deadline = time.monotonic() + BUSY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if (await client.get("/health")).json()["run_id"] == run_id:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"run {run_id} never started")


async def wait_until_idle(client: httpx2.AsyncClient, timeout: float = BUSY_TIMEOUT_SECONDS) -> dict[str, Any]:
    """Block until no run holds the Runtime, and return the health that said so."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        health: dict[str, Any] = (await client.get("/health")).json()
        if not health["running"]:
            return health
        await asyncio.sleep(0.01)
    raise AssertionError("the run never finished")


async def ui_event_types(client: httpx2.AsyncClient) -> list[str]:
    page: dict[str, Any] = (await client.get("/ui-events", params={"limit": 1000})).json()
    return [record["event"]["type"] for record in page["records"]]


async def hang_up_after_first_chunk(app: Any, body: dict[str, object]) -> None:
    """Send one run straight to the ASGI app, then disconnect once the first event is out.

    Driven by hand rather than through httpx, because what is under test is precisely the
    ``http.disconnect`` message a server delivers when the browser goes away.
    """
    payload = json.dumps(body).encode()
    first_chunk = asyncio.Event()
    request_sent = False

    async def receive() -> dict[str, Any]:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": payload, "more_body": False}
        await first_chunk.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            assert message["status"] == 200
        if message["type"] == "http.response.body" and message.get("body"):
            first_chunk.set()

    headers = {**AUTH_HEADERS, **SSE_HEADERS, "Content-Type": "application/json"}
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/runs",
        "raw_path": b"/runs",
        "query_string": b"",
        "root_path": "",
        "headers": [(key.lower().encode(), value.encode()) for key, value in headers.items()],
        "client": ("127.0.0.1", 1234),
        "server": ("runtime.test", 80),
    }
    await asyncio.wait_for(app(scope, receive, send), timeout=BUSY_TIMEOUT_SECONDS)


@pytest.fixture
def save_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Record what each turn's workspace commit was told, without a Git repository."""
    calls: list[dict[str, Any]] = []
    original = ConversationRuntime.save_workspace

    async def recording(self: ConversationRuntime, **kwargs: Any) -> None:
        calls.append(kwargs)
        await original(self, **kwargs)

    monkeypatch.setattr(ConversationRuntime, "save_workspace", recording)
    return calls


async def test_a_run_outlives_a_client_that_hangs_up(tmp_path: Path, save_calls: list[dict[str, Any]]) -> None:
    gate = asyncio.Event()
    test_client = build_test_client(tmp_path, model=gated_model(gate, reply="still here"))
    conversation_id = str(uuid4())
    body = run_body(conversation_id=conversation_id, run_id=str(uuid4()), context_version=0)

    async with http_client(test_client) as client:
        await hang_up_after_first_chunk(test_client.app, body)

        # The response is gone, and the turn is not.
        assert (await client.get("/health")).json()["running"] is True

        gate.set()
        health = await wait_until_idle(client)

        assert health["context_version"] == 1
        types = await ui_event_types(client)
        assert types[-1] == "RUN_FINISHED"
        assert "TEXT_MESSAGE_CONTENT" in types
        context: dict[str, Any] = (await client.get("/context")).json()
        assert "still here" in json.dumps(context["messages"])
        assert [call["completed"] for call in save_calls] == [True]


async def test_health_names_the_run_in_progress(tmp_path: Path) -> None:
    gate = asyncio.Event()
    test_client = build_test_client(tmp_path, model=gated_model(gate))
    run_id = str(uuid4())

    async with http_client(test_client) as client:
        assert (await client.get("/health")).json()["run_id"] is None
        streaming = asyncio.create_task(post_run(client, run_id=run_id))
        await wait_until_running(client, run_id)
        assert (await client.get("/health")).json()["running"] is True

        gate.set()
        await streaming
        assert (await client.get("/health")).json()["run_id"] is None


async def test_prompts_follow_real_model_requests_and_only_delivered_text_is_streamed(tmp_path: Path) -> None:
    started, proceed, delivered, finish = (asyncio.Event() for _ in range(4))
    seen: list[list[object]] = []

    async def probe(ctx: RunContext[None]) -> str:
        # 工具入队的内部提醒不能出现在发给前端的事件流里。
        ctx.enqueue(SystemPromptPart(content="internal reminder"))
        return "done"

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str | DeltaToolCalls]:
        seen.append([part.content for msg in messages for part in msg.parts if isinstance(part, UserPromptPart)])
        if len(seen) == 1:
            started.set()
            await proceed.wait()
            yield {0: DeltaToolCall(name="probe", json_args="{}", tool_call_id="probe-1")}
            return

        # 暂停第二次模型调用，确保修改失败是因为消息已投递，而不是本轮已结束。
        if len(seen) == 2:
            delivered.set()
            await finish.wait()

        yield "done"

    test_client = build_test_client(tmp_path, model=FunctionModel(stream_function=stream), tools=[probe])
    run_id = str(uuid4())
    url = f"/runs/{run_id}/prompts"
    async with http_client(test_client) as client, asyncio.timeout(BUSY_TIMEOUT_SECONDS):

        async def enqueue(text: str, priority: str = "when_idle") -> str:
            response = await client.post(url, json={"content": text, "priority": priority})
            return str(response.json()[-1]["id"])

        streaming = asyncio.create_task(post_run(client, run_id=run_id))
        await started.wait()
        idle = await enqueue("later")
        promoted = await enqueue("first")
        removed = await enqueue("unused")
        urgent = await enqueue("now", "asap")
        assert (await client.post(url, json={"id": promoted, "action": "promote"})).status_code == 200
        assert (await client.post(url, json={"id": removed, "action": "remove"})).status_code == 200
        queue = (await client.get("/health")).json()["queued_prompts"]
        assert [item["id"] for item in queue] == [idle, promoted, urgent]
        assert "ACTIVITY_SNAPSHOT" not in await ui_event_types(client)

        proceed.set()
        await delivered.wait()
        assert (await client.post(url, json={"id": promoted, "action": "remove"})).status_code == 409
        finish.set()
        events = sse_events((await streaming).text)
        assert events[-1]["type"] == "RUN_FINISHED"
        assert (await client.get("/health")).json()["queued_prompts"] == []

        expected = ["hello", "first", "now", "later"]

        # 工具提醒可能被转成带标签的用户文本，所以这里只比较提醒之前的消息。
        assert [request[:3] for request in seen] == [expected[:1], expected[:3], expected[:3]]
        assert "later" not in seen[1]
        assert seen[2][-1] == "later"

        transcript = [row["message"] for row in (await client.get("/log")).json()["records"]]
        context = (await client.get("/context")).json()["messages"]

        # 仅凭回执无法确认下一轮和冷启动回放能否读到追加内容，还要检查原始记录和上下文。
        for history in (transcript, context):
            assert [p["content"] for m in history for p in m["parts"] if p["part_kind"] == "user-prompt"] == expected

        stored = [row["event"] for row in (await client.get("/ui-events")).json()["records"]]
        receipts = [event for event in events if event["type"] == "ACTIVITY_SNAPSHOT"]
        assert receipts == [event for event in stored if event["type"] == "ACTIVITY_SNAPSHOT"]
        assert [event["messageId"] for event in receipts] == [promoted, urgent, idle]
        assert [event["content"]["messages"][0]["content"] for event in receipts] == expected[1:]


async def test_when_idle_prompts_drain_one_by_one_and_keep_ids(tmp_path: Path) -> None:
    first_started, release_first, second_started, release_second = (asyncio.Event() for _ in range(4))
    seen: list[list[object]] = []

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str | DeltaToolCalls]:
        seen.append([part.content for msg in messages for part in msg.parts if isinstance(part, UserPromptPart)])
        if len(seen) == 1:
            first_started.set()
            await release_first.wait()
        elif len(seen) == 2:
            second_started.set()
            await release_second.wait()

        yield f"reply-{len(seen)}"

    test_client = build_test_client(tmp_path, model=FunctionModel(stream_function=stream))
    run_id = str(uuid4())
    url = f"/runs/{run_id}/prompts"
    async with http_client(test_client) as client, asyncio.timeout(BUSY_TIMEOUT_SECONDS):
        streaming = asyncio.create_task(post_run(client, run_id=run_id))
        await first_started.wait()

        first_idle = (await client.post(url, json={"content": "first idle", "priority": "when_idle"})).json()[-1]["id"]
        second_idle = (await client.post(url, json={"content": "second idle", "priority": "when_idle"})).json()[-1][
            "id"
        ]
        release_first.set()

        # 第一条排队消息出队后，第二条仍留在队列里且保留原 ID，等第一条彻底回复完再出队。
        await second_started.wait()
        assert (await client.get("/health")).json()["queued_prompts"] == [
            {"id": second_idle, "content": "second idle", "priority": "when_idle"}
        ]
        release_second.set()

        events = sse_events((await streaming).text)
        assert events[-1]["type"] == "RUN_FINISHED"
        assert (await client.get("/health")).json()["queued_prompts"] == []
        assert seen == [
            ["hello"],
            ["hello", "first idle"],
            ["hello", "first idle", "second idle"],
        ]

        receipts = [event for event in events if event["type"] == "ACTIVITY_SNAPSHOT"]
        assert [event["messageId"] for event in receipts] == [first_idle, second_idle]
        assert [event["content"]["messages"][0]["content"] for event in receipts] == ["first idle", "second idle"]


def assert_prompt_attachments_resolved(prompt: UserPromptPart, png_bytes: bytes) -> None:
    """模型应收到图片字节和文件说明，不能收到工作区内部引用。"""

    assert not isinstance(prompt.content, str)
    assert any(isinstance(item, BinaryContent) and item.data == png_bytes for item in prompt.content)
    assert any(isinstance(item, str) and "style.css" in item for item in prompt.content)


@pytest.mark.parametrize("promote", [False, True], ids=["when_idle", "steer-before-next-model-call"])
async def test_queued_prompt_with_attachments_materializes_and_streams_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, promote: bool
) -> None:
    started, proceed = (asyncio.Event() for _ in range(2))
    seen: list[list[UserPromptPart]] = []
    image_id = str(uuid4())
    file_id = str(uuid4())
    png_bytes = b"\x89PNG\r\n\x1a\n"
    txt_bytes = b"color: gold;\n"

    async def fetch_attachment(attachment_id: str) -> tuple[AttachmentMeta, bytes]:
        if attachment_id == image_id:
            return (
                AttachmentMeta(
                    filename="mock.png",
                    mime_type="image/png",
                    size=len(png_bytes),
                    source=AttachmentSource(url="https://storage.example.com/mock.png", authenticated=False),
                ),
                png_bytes,
            )

        return (
            AttachmentMeta(
                filename="style.css",
                mime_type="text/css",
                size=len(txt_bytes),
                source=AttachmentSource(url="https://storage.example.com/style.css", authenticated=False),
            ),
            txt_bytes,
        )

    async def probe() -> str:
        return "done"

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str | DeltaToolCalls]:
        seen.append([part for msg in messages for part in msg.parts if isinstance(part, UserPromptPart)])
        if len(seen) == 1:
            started.set()
            await proceed.wait()

            # 引导发生在当前任务还没完成时，必须走工具返回后的模型请求，不能等空闲出队。
            if promote:
                yield {0: DeltaToolCall(name="probe", json_args="{}", tool_call_id="probe-1")}
                return

        yield f"reply-{len(seen)}"

    test_client = build_test_client(tmp_path, model=FunctionModel(stream_function=stream), tools=[probe])
    app = cast(FastAPI, test_client.app)
    runtime: ConversationRuntime = app.state.conversation_runtime
    monkeypatch.setattr(runtime.attachments, "_fetch", fetch_attachment)
    run_id = str(uuid4())
    url = f"/runs/{run_id}/prompts"

    async with http_client(test_client) as client, asyncio.timeout(BUSY_TIMEOUT_SECONDS):
        streaming = asyncio.create_task(post_run(client, run_id=run_id))
        await started.wait()

        # 纯附件消息（content 为空）与图文混合消息都允许入队，非法 URL 应被拒绝。
        bad = await client.post(
            url,
            json={
                "content": "",
                "priority": "asap",
                "attachments": [
                    {
                        "id": image_id,
                        "url": "https://evil.example.com/mock.png",
                        "filename": "mock.png",
                        "mime_type": "image/png",
                        "size": len(png_bytes),
                    }
                ],
            },
        )
        assert bad.status_code == 422

        queued = await client.post(
            url,
            json={
                "content": "",
                "priority": "when_idle",
                "attachments": [
                    {
                        "id": image_id,
                        "url": f"app-spark-attachment://{image_id}",
                        "filename": "mock.png",
                        "mime_type": "image/png",
                        "size": len(png_bytes),
                    },
                    {
                        "id": file_id,
                        "url": f"app-spark-attachment://{file_id}",
                        "filename": "style.css",
                        "mime_type": "text/css",
                        "size": len(txt_bytes),
                    },
                ],
            },
        )
        assert queued.status_code == 200, queued.text
        prompt_entry = queued.json()[-1]
        assert prompt_entry["content"] == ""
        assert prompt_entry["attachments"] == [
            {"id": image_id, "filename": "mock.png", "mime_type": "image/png", "size": len(png_bytes)},
            {"id": file_id, "filename": "style.css", "mime_type": "text/css", "size": len(txt_bytes)},
        ]
        # 入队时已经下载到工作区。
        assert runtime.attachments.find(image_id) is not None
        assert runtime.attachments.find(file_id) is not None

        if promote:
            promoted = await client.post(url, json={"id": prompt_entry["id"], "action": "promote"})
            assert promoted.json() == [{**prompt_entry, "priority": "asap"}]

        proceed.set()
        events = sse_events((await streaming).text)
        assert events[-1]["type"] == "RUN_FINISHED"

        assert_prompt_attachments_resolved(seen[1][-1], png_bytes)

        # 模型拿到字节，但下一轮仍需按原引用和模型能力重新解析。
        context = (await client.get("/context")).text
        assert f"app-spark-attachment://{image_id}" in context
        assert "binary-content" not in context

        # 实时 SSE 和落库回放的 ACTIVITY_SNAPSHOT 都带有附件元信息。
        receipts = [event for event in events if event["type"] == "ACTIVITY_SNAPSHOT"]
        assert len(receipts) == 1
        assert receipts[0]["content"]["attachments"] == prompt_entry["attachments"]
        stored = [row["event"] for row in (await client.get("/ui-events")).json()["records"]]
        assert [event for event in stored if event["type"] == "ACTIVITY_SNAPSHOT"] == receipts


async def test_prompt_requests_require_auth_and_an_accepting_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    starting, preparing, saving = (asyncio.Event() for _ in range(3))
    proceed = asyncio.Queue[None]()

    class PauseOpening(AbstractCapability[None]):
        # before_model_request 前后各有一次投递机会，两次追加的消息都应进入首次请求。
        async def before_run(self, ctx: RunContext[None]) -> None:
            starting.set()
            await proceed.get()

        async def before_model_request(
            self, ctx: RunContext[None], request_context: ModelRequestContext
        ) -> ModelRequestContext:
            preparing.set()
            await proceed.get()
            return request_context

    async def save(self: ConversationRuntime, **kwargs: Any) -> None:
        saving.set()
        await proceed.get()

    monkeypatch.setattr(ConversationRuntime, "save_workspace", save)
    run_id = str(uuid4())
    url = f"/runs/{run_id}/prompts"
    body = {"content": "early", "priority": "asap"}
    test_client = build_test_client(tmp_path, model=gated_model(preparing), capabilities=[PauseOpening()])
    async with http_client(test_client) as client, asyncio.timeout(BUSY_TIMEOUT_SECONDS):
        assert (await client.post(url, json=body, headers={"Authorization": "Bearer wrong"})).status_code == 401
        assert (await client.post(url, json=body)).status_code == 404
        assert (await client.post(url, json={**body, "content": ["file"]})).status_code == 422

        streaming = asyncio.create_task(post_run(client, run_id=run_id))
        await starting.wait()
        assert (await client.post(url, json=body)).status_code == 200
        proceed.put_nowait(None)
        await preparing.wait()
        assert (await client.post(url, json={**body, "content": "during hook"})).status_code == 200
        proceed.put_nowait(None)

        # 保存工作区时仍能查到这一轮，但队列已关闭，不能再追加消息。
        await saving.wait()
        assert (await client.post(url, json=body)).status_code == 404
        proceed.put_nowait(None)
        await streaming
        log = (await client.get("/log")).json()["records"]
        assert [row["message"]["parts"][0]["content"] for row in log] == ["hello", "early", "during hook", "done"]
        assert (await client.get("/context")).json()["context_version"] == 1


async def test_a_stopped_run_ends_like_a_finished_one(tmp_path: Path, save_calls: list[dict[str, Any]]) -> None:
    # Never released: only the stop can end this turn.
    gate = asyncio.Event()
    test_client = build_test_client(tmp_path, model=gated_model(gate))
    run_id = str(uuid4())

    async with http_client(test_client) as client:
        streaming = asyncio.create_task(post_run(client, run_id=run_id, prompt="build me a page"))
        await wait_until_running(client, run_id)

        stopped = await client.post(f"/runs/{run_id}/stop")
        assert stopped.status_code == 202, stopped.text
        assert stopped.json() == {"run_id": run_id, "stopping": True}
        body = {"content": "too late", "priority": "asap"}
        assert (await client.post(f"/runs/{run_id}/prompts", json=body)).status_code == 404

        # Asking twice is not an error: the client may not know whether the first one landed.
        assert (await client.post(f"/runs/{run_id}/stop")).status_code == 202

        response = await asyncio.wait_for(streaming, timeout=BUSY_TIMEOUT_SECONDS)
        assert response.status_code == 200
        last_event = sse_events(response.text)[-1]
        assert last_event["type"] == "RUN_FINISHED"
        assert last_event["outcome"] == {"type": "cancelled"}

        health: dict[str, Any] = (await client.get("/health")).json()
        assert health["running"] is False
        assert health["run_id"] is None
        # Stopped is not lost: the next turn's model is told this one happened.
        assert health["context_version"] == 1
        context: dict[str, Any] = (await client.get("/context")).json()
        assert "build me a page" in json.dumps(context["messages"])
        assert [call["completed"] for call in save_calls] == [False]

        # It is over, so there is nothing left to stop.
        assert (await client.post(f"/runs/{run_id}/stop")).status_code == 404


async def test_a_stop_for_another_run_leaves_the_current_one_alone(tmp_path: Path) -> None:
    gate = asyncio.Event()
    test_client = build_test_client(tmp_path, model=gated_model(gate))

    async with http_client(test_client) as client:
        run_id = str(uuid4())
        streaming = asyncio.create_task(post_run(client, run_id=run_id))
        await wait_until_running(client, run_id)

        assert (await client.post(f"/runs/{uuid4()}/stop")).status_code == 404

        gate.set()
        response = await streaming
        assert "TEXT_MESSAGE_CONTENT" in [event["type"] for event in sse_events(response.text)]


def test_stopping_needs_the_runtime_token(tmp_path: Path) -> None:
    test_client = build_test_client(tmp_path, model=gated_model(asyncio.Event()))
    assert test_client.post(f"/runs/{uuid4()}/stop", headers={"Authorization": "Bearer wrong"}).status_code == 401


async def test_shutting_down_stops_the_run_in_progress(tmp_path: Path, save_calls: list[dict[str, Any]]) -> None:
    gate = asyncio.Event()
    test_client = build_test_client(tmp_path, model=gated_model(gate))
    app = cast(FastAPI, test_client.app)
    runtime: ConversationRuntime = app.state.conversation_runtime

    async with http_client(test_client) as client:
        async with app.router.lifespan_context(app):
            run_id = str(uuid4())
            streaming = asyncio.create_task(post_run(client, run_id=run_id, prompt="unfinished"))
            await wait_until_running(client, run_id)
        # Leaving the lifespan is the server shutting down.

        assert runtime.run_guard.busy is False
        assert runtime.context_store.context.context_version == 1
        assert [call["completed"] for call in save_calls] == [False]
        response = await streaming
        assert [event["type"] for event in sse_events(response.text)][-1] == "RUN_FINISHED"

        # A run admitted after that, however briefly, would get no wind-down: it is refused.
        late = await post_run(client, run_id=str(uuid4()), context_version=1)
        assert late.status_code == 503, late.text
        assert runtime.run_guard.busy is False


async def test_stream_attaches_to_run_in_progress_from_first_event(tmp_path: Path) -> None:
    gate = asyncio.Event()
    test_client = build_test_client(tmp_path, model=gated_model(gate, reply="reattached"))
    run_id = str(uuid4())
    body = run_body(conversation_id=CONVERSATION_ID, run_id=run_id, context_version=0)

    async with http_client(test_client) as client:
        # Original subscriber disconnects after the first chunk; the run stays alive.
        await hang_up_after_first_chunk(test_client.app, body)
        await wait_until_running(client, run_id)

        attached = asyncio.create_task(client.get(f"/runs/{run_id}/stream", headers={"Accept": "text/event-stream"}))
        # Let the attachment subscribe before unblocking the model.
        await asyncio.sleep(0.05)
        gate.set()

        response = await asyncio.wait_for(attached, timeout=BUSY_TIMEOUT_SECONDS)
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("text/event-stream")
        events = sse_events(response.text)
        types = [event["type"] for event in events]
        assert types[0] == "RUN_STARTED"
        assert types[-1] == "RUN_FINISHED"
        text = "".join(event.get("delta", "") for event in events if event["type"] == "TEXT_MESSAGE_CONTENT")
        assert text == "reattached"

        # Once the run is over, attaching to the same run_id returns 404.
        assert (await client.get(f"/runs/{run_id}/stream")).status_code == 404


async def test_stream_supports_concurrent_subscribers(tmp_path: Path) -> None:
    gate = asyncio.Event()
    test_client = build_test_client(tmp_path, model=gated_model(gate, reply="broadcast"))
    run_id = str(uuid4())

    async with http_client(test_client) as client:
        origin = asyncio.create_task(post_run(client, run_id=run_id))
        await wait_until_running(client, run_id)

        attached_1 = asyncio.create_task(client.get(f"/runs/{run_id}/stream"))
        attached_2 = asyncio.create_task(client.get(f"/runs/{run_id}/stream"))
        await asyncio.sleep(0.05)
        gate.set()

        origin_resp, resp_1, resp_2 = await asyncio.wait_for(
            asyncio.gather(origin, attached_1, attached_2),
            timeout=BUSY_TIMEOUT_SECONDS,
        )
        assert origin_resp.status_code == 200
        assert resp_1.status_code == 200
        assert resp_2.status_code == 200
        assert sse_events(resp_1.text) == sse_events(origin_resp.text)
        assert sse_events(resp_2.text) == sse_events(origin_resp.text)


async def test_stream_for_another_run_returns_404(tmp_path: Path) -> None:
    gate = asyncio.Event()
    test_client = build_test_client(tmp_path, model=gated_model(gate))
    run_id = str(uuid4())

    async with http_client(test_client) as client:
        streaming = asyncio.create_task(post_run(client, run_id=run_id))
        await wait_until_running(client, run_id)

        assert (await client.get(f"/runs/{uuid4()}/stream")).status_code == 404

        gate.set()
        await streaming


def test_streaming_needs_the_runtime_token(tmp_path: Path) -> None:
    test_client = build_test_client(tmp_path, model=gated_model(asyncio.Event()))
    assert test_client.get(f"/runs/{uuid4()}/stream", headers={"Authorization": "Bearer wrong"}).status_code == 401
