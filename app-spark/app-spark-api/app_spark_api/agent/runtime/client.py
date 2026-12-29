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

"""Speaking the Agent Runtime's HTTP contract.

This layer is deliberately separate from provisioning. Where a Runtime lives is the provider's
business -- a local process or a remote sandbox -- but a Runtime always
answers the same HTTP API, so nothing here needs to know which provider produced the URL.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, NoReturn
from uuid import uuid4

import httpx2

from app_spark_api.agent.runtime.constants import PreviewStartOutcome, PromptChangeFailure
from app_spark_api.agent.runtime.entities import EventPage, RuntimeHealth, parse_queued_prompts
from app_spark_api.agent.runtime.exceptions import (
    AgentAskUserConflictError,
    AgentAskUserValidationError,
    AgentBusyError,
    AgentPreviewPortTakenError,
    AgentRunStartTimeout,
    AgentRunSubmissionUncertainError,
    AgentUnavailableError,
    AgentWorkspaceSavePendingError,
)

# The Runtime's own name for "the previous turn's files are not on the Git remote yet". Kept as
# a constant because it is a wire contract with the agent, not a message.
WORKSPACE_SAVE_PENDING_CODE = "workspace_save_pending"

# The Runtime's codes when submitted askUserResponses conflict with or fail validation against pending questions.
ASK_USER_CONFLICT_CODE = "ask_user_conflict"
ASK_USER_RESPONSE_INVALID_CODE = "ask_user_response_invalid"

# The Runtime's codes for the two ways it turns down starting the preview, same kind of contract.
PREVIEW_NO_PROJECT_CODE = "no_project"
PREVIEW_PORT_TAKEN_CODE = "port_taken"

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator, Sequence

    from app_spark_api.agent.runtime.entities import (
        AgentRuntimeHandle,
        AskUserResponseInput,
        AttachmentInput,
        QueuedPrompt,
    )

# What the AG-UI protocol asks for when it wants the event stream rather than a buffered body.
SSE_HEADERS = {"Accept": "text/event-stream", "Content-Type": "application/json"}

# The SSE body may be silent for minutes, but attaching, health checks and drains should fail fast.
DEFAULT_TIMEOUT_SECONDS = 10.0

# Before accepting a turn the Agent may wait 10s for the previous Git push and download attachments.
RUN_START_TIMEOUT_SECONDS = 60.0

# Restoring a context is the exception: the body is the whole conversation, which can run to
# several megabytes, and it is written and fsynced on arrival. Kept in step with the agent's own
# CONTROL_PLANE_TIMEOUT_SECONDS, which is what it allows for the same document in the other
# direction. Too short here reports a cold start as unreachable while the Runtime is in fact
# rebasing successfully -- and the run then fails against a Runtime that just took the context.
CONTEXT_TIMEOUT_SECONDS = 30.0


class AgentRun:
    """One accepted run, whose AG-UI event stream is still open.

    Handing back an object rather than a bare generator is what makes a refused run reportable.
    An async generator runs no code until it is first iterated, and by then the view has already
    committed a status line -- so acceptance has to be settled in :meth:`AgentRuntimeClient.
    start_run` instead, and this only carries the bytes that follow.
    """

    def __init__(self, run_id: str, client: httpx2.AsyncClient, response: httpx2.Response) -> None:
        self.run_id = run_id
        self._client = client
        self._response = response

    async def aiter_bytes(self) -> AsyncGenerator[bytes]:
        """Yield the SSE stream exactly as the Runtime wrote it.

        Forwarded raw rather than parsed and re-encoded: the events are AG-UI's, addressed to
        the browser, and this service has no business understanding them. Re-serializing every
        token delta would also cost a parse per event for nothing.
        """
        try:
            async for chunk in self._response.aiter_raw():
                yield chunk
        finally:
            await self.aclose()

    async def aclose(self) -> None:
        """Release the connection. Safe to call more than once."""
        await _close_stream(self._client, self._response)


class AgentRuntimeClient:
    """An HTTP client for one conversation's Agent Runtime.

    Example::

        client = AgentRuntimeClient(handle)
        health = await client.health()
        run = await client.start_run(content="Create index.html", context_version=health.context_version)
        async for chunk in run.aiter_bytes():
            ...

    :param handle: Where the Runtime is reachable, as its provider reported it.
    :param timeout_seconds: Override the deadlines for small requests and SSE handshakes.
        By default starting a run allows more time than attaching to one.
    :param context_timeout_seconds: Timeout for the context restore, which carries a document
        the other calls do not.
    :param transport: What to send the requests over, defaulting to httpx's own. This is
        httpx's designated seam for replacing the network underneath a client; tests use it to
        stage the malformed answers a healthy Runtime cannot be asked to produce.
    """

    def __init__(
        self,
        handle: AgentRuntimeHandle,
        *,
        timeout_seconds: float | None = None,
        context_timeout_seconds: float = CONTEXT_TIMEOUT_SECONDS,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self.handle = handle
        self._timeout_seconds = DEFAULT_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
        self._run_start_timeout_seconds = RUN_START_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
        self._context_timeout_seconds = context_timeout_seconds
        self._transport = transport

    def _new_http_client(self, timeout: httpx2.Timeout | float) -> httpx2.AsyncClient:
        """Build a client for one exchange with the Runtime."""
        return httpx2.AsyncClient(
            base_url=self.handle.base_url,
            timeout=timeout,
            transport=self._transport,
            headers={**self.handle.http_headers, "Authorization": f"Bearer {self.handle.runtime_token}"},
        )

    async def health(self) -> RuntimeHealth:
        """Read the Runtime's identity and the cursor of each durable channel.

        :return: The current snapshot.
        :raises AgentUnavailableError: If the Runtime cannot be reached or answers oddly.
        """
        return RuntimeHealth.from_payload(await self._get_json("/health"))

    async def read_ui_events(self, *, since: int = 0, limit: int | None = None) -> EventPage:
        """Read one page of the AG-UI event history.

        This is how a client that lost its stream catches up: SSE has no replay of its own, so
        the events it missed can only come from the Runtime's own log.

        :param since: Cursor to resume from; ``0`` starts at the beginning.
        :param limit: Page size, left to the Runtime's default when omitted.
        :return: One page, plus the cursor needed to ask for the next.
        :raises AgentUnavailableError: If the Runtime cannot be reached or answers oddly.
        """
        params: dict[str, int] = {"since": since}
        if limit is not None:
            params["limit"] = limit
        return EventPage.from_payload(await self._get_json("/ui-events", params=params))

    async def restore_context(
        self,
        document: dict[str, Any],
        *,
        if_match: int,
        log_seq: int,
        ui_event_seq: int,
    ) -> int:
        """Seed an empty Runtime with an archived conversation, and with where it left off.

        This is the cold start. The document is forwarded byte for byte as it was archived --
        it is the Runtime's own export format and this service does not interpret it -- while
        the two cursors ride as query parameters, which is what keeps the body identical to
        what a ``GET /context`` produced.

        The cursors matter as much as the document. Without them the new Runtime would number
        its first entry 1, colliding with the entry 1 this service already holds for the same
        conversation, and there would be no way to tell the two apart afterwards.

        :param document: Archived context, as ``ConversationContext.as_payload`` produced it.
        :param if_match: Context version the Runtime is expected to be at, normally ``0``. A
            Runtime that has moved on refuses rather than losing a conversation of its own.
        :param log_seq: Last transcript sequence number this service holds.
        :param ui_event_seq: Last AG-UI event sequence number this service holds.
        :return: The context version the Runtime now serves.
        :raises AgentBusyError: If a run is occupying the Runtime.
        :raises AgentUnavailableError: If the Runtime cannot be reached or refuses the restore.
        """
        params = {"log_seq": log_seq, "ui_event_seq": ui_event_seq}
        async with self._restoring("the context", timeout_seconds=self._context_timeout_seconds) as client:
            response = await client.put(
                "/context",
                params=params,
                headers={"If-Match": str(if_match)},
                json=document,
            )
        return _restored_version(response)

    async def restore_cursors(self, *, log_seq: int, ui_event_seq: int) -> None:
        """Seed an empty Runtime with where a conversation's history stands, without a context.

        The cold start for a conversation whose entries reached this service but whose first
        context never did. There is nothing to hand back as memory, but the numbering still has
        to continue after the entries already stored here, for the same reason as in
        :meth:`restore_context`.

        :param log_seq: Last transcript sequence number this service holds.
        :param ui_event_seq: Last AG-UI event sequence number this service holds.
        :raises AgentBusyError: If a run is occupying the Runtime, or it already holds history.
        :raises AgentUnavailableError: If the Runtime cannot be reached or refuses the cursors.
        """
        params = {"log_seq": log_seq, "ui_event_seq": ui_event_seq}
        async with self._restoring("the cursors", timeout_seconds=self._timeout_seconds) as client:
            await client.put("/cursors", params=params)

    async def restore_workspace(self, commit: str) -> str:
        """Put the Runtime's files back to one commit, before any conversation is injected.

        Files first, context second. The other order would leave a window in which the Runtime
        remembers writing code that is not on disk yet -- and if a run slipped in during that
        window, the model would act on that mismatch.

        The Runtime decides what "put back" means, and may well decide it means nothing: a
        workspace already carrying that commit, or newer work built on top of it, is left alone
        rather than rolled back. That is what lets a Project's later code survive an older
        conversation being reopened.

        :param commit: The checkpoint's commit SHA.
        :return: What the Runtime did, as one of its ``RestoreOutcome`` values.
        :raises AgentBusyError: If a run is occupying the Runtime, or it has no Git workspace --
            the Runtime answers both with ``409``.
        :raises AgentUnavailableError: If the Runtime cannot be reached or cannot reach that commit.
        """
        async with self._restoring(
            f"the workspace to {commit}", timeout_seconds=self._context_timeout_seconds
        ) as client:
            response = await client.post("/workspace/restore", params={"commit": commit})
        return _restore_outcome(response)

    async def start_preview(self) -> PreviewStartOutcome:
        """Ask the Runtime to bring the workspace application up for preview, without waiting for it.

        Call it only after the files are back (see :meth:`restore_workspace`): the Runtime starts
        whatever is on disk. An application that is already up is left running rather than
        restarted, and a start already under way absorbs a repeated request, so calling this
        every time a user opens a conversation is safe. Whether the application did come up is
        ``dev_server_status`` on :meth:`health`, not something this call reports.

        :return: Whether a start is under way, or there is no project in the workspace to start.
        :raises AgentPreviewPortTakenError: If a process the Runtime did not start holds the port.
        :raises AgentUnavailableError: If the Runtime cannot be reached or answers oddly.
        """
        try:
            async with self._new_http_client(self._timeout_seconds) as client:
                response = await client.post("/preview/start")
                if response.status_code == HTTPStatus.ACCEPTED:
                    return PreviewStartOutcome.STARTING
                detail = await self._read_error(response)
        except httpx2.HTTPError as exc:
            raise AgentUnavailableError(f"Could not ask the Agent Runtime to start the preview: {exc}") from exc

        if response.status_code == HTTPStatus.CONFLICT:
            code = _refusal_code(response)
            if code == PREVIEW_NO_PROJECT_CODE:
                return PreviewStartOutcome.NO_PROJECT
            if code == PREVIEW_PORT_TAKEN_CODE:
                raise AgentPreviewPortTakenError(detail)
        raise AgentUnavailableError(
            f"The Agent Runtime refused to start the preview ({response.status_code}): {detail}"
        )

    async def start_run(
        self,
        *,
        content: str = "",
        context_version: int,
        run_id: str | None = None,
        model_id: str | None = None,
        attachments: Sequence[AttachmentInput] = (),
        image_input: bool = True,
        ask_user_responses: Sequence[AskUserResponseInput] = (),
    ) -> AgentRun:
        """Submit one conversation turn or structured question answer and return its open event stream.

        Only the new user message (or `ask_user_responses`) is sent. The Runtime owns the history
        and rejects anything a client tries to resend, so there is nothing here to keep in step
        with it.

        :param content: The user's message for this turn; empty when answering pending questions
            or when only files are attached.
        :param context_version: Version read from ``/health`` immediately beforehand. Compaction
            can move it in the middle of a run, so a value carried over from an earlier turn is
            not good enough.
        :param run_id: Identifier for this turn; a fresh UUID when omitted. The Runtime refuses
            a replayed one.
        :param model_id: Model to run this turn on; None leaves the Runtime on its default.
        :param attachments: Files sent with this turn, as references the Runtime resolves itself.
        :param image_input: False when this turn's model cannot read images, so the Runtime
            sends it none of the conversation's earlier images either.
        :param ask_user_responses: Structured answers resuming paused `ask_user_question` call(s).
            When non-empty, ``messages`` is sent empty as required by the Agent Runtime.
        :return: The accepted run.
        :raises AgentRunStartTimeout: If acceptance timed out and the stream could not be recovered.
        :raises AgentRunSubmissionUncertainError: If the connection dropped before response headers
            arrived, leaving acceptance unknown.
        :raises AgentBusyError: If a run is already occupying the Runtime.
        :raises AgentAskUserConflictError: If no matching pending questions remain on the Runtime.
        :raises AgentAskUserValidationError: If the submitted answers fail Runtime validation.
        :raises AgentUnavailableError: If the Runtime cannot be reached or refuses the turn.
        """
        run_id = run_id or str(uuid4())
        forwarded_props: dict[str, object] = {"contextVersion": context_version}
        # 不带这个键 Runtime 就用沙箱默认模型。
        if model_id is not None:
            forwarded_props["modelId"] = model_id

        # 只在不能看图时带上：缺省就是能看，纯文字的一轮请求体保持不变。
        if not image_input:
            forwarded_props["imageInput"] = False

        if ask_user_responses:
            forwarded_props["askUserResponses"] = [item.as_wire_payload() for item in ask_user_responses]
            messages: list[dict[str, Any]] = []
        else:
            messages = [{"id": str(uuid4()), "role": "user", "content": _build_user_content(content, attachments)}]

        body = {
            # AG-UI's own document, so it keeps AG-UI's camelCase -- `threadId` included, which
            # is the protocol's name for what everything else here calls a conversation.
            "threadId": self.handle.conversation_id,
            "runId": run_id,
            # The Runtime speaks AG-UI 1.0 only and refuses a request that does not say so.
            "protocolVersion": "1.0",
            "state": {},
            "messages": messages,
            "tools": [],
            "context": [],
            "forwardedProps": forwarded_props,
        }

        # No read timeout: the stream stays open for as long as the model keeps working.
        client = self._new_http_client(httpx2.Timeout(self._timeout_seconds, read=None))
        try:
            request = client.build_request("POST", "/runs", headers=SSE_HEADERS, json=body)
            async with asyncio.timeout(self._run_start_timeout_seconds):
                response = await client.send(request, stream=True)
        except (TimeoutError, httpx2.ReadTimeout) as exc:
            await client.aclose()
            return await self._recover_timed_out_run(run_id, exc)
        except (httpx2.ReadError, httpx2.RemoteProtocolError) as exc:
            await client.aclose()
            # 响应头尚未到达即断连：Runtime 可能已收到 POST 并启动了本轮，上层不能当作明确拒绝处理。
            raise AgentRunSubmissionUncertainError(
                f"Could not confirm whether the Agent Runtime accepted run {run_id}: {exc}"
            ) from exc
        except httpx2.HTTPError as exc:
            await client.aclose()
            raise AgentUnavailableError(f"Could not start a run on the Agent Runtime: {exc}") from exc
        except BaseException:
            await client.aclose()
            raise

        if response.status_code != HTTPStatus.OK:
            detail = await self._read_and_close_refusal(client, response, action="start a run")
            _raise_start_run_refusal(response.status_code, _refusal_code(response), detail)

        return AgentRun(run_id, client, response)

    async def _recover_timed_out_run(self, run_id: str, cause: Exception) -> AgentRun:
        """Recover a possibly accepted POST without starting a second turn."""
        # POST 可能已被接受。只按原 ID 尝试接回一次，不能重新 POST，否则可能重复执行。
        try:
            recovered = await self.attach_run(run_id)
        except AgentUnavailableError:
            recovered = None
        if recovered is not None:
            return recovered
        raise AgentRunStartTimeout(f"Timed out waiting for the Agent Runtime to accept run {run_id}") from cause

    async def attach_run(self, run_id: str) -> AgentRun | None:
        """Attach to the AG-UI event stream of a run currently in progress on this Runtime.

        Replays every chunk ``run_id`` has emitted so far and follows new ones until the turn ends.

        :param run_id: Identifier of the run to follow. Naming it prevents a late subscriber from
            attaching to a subsequent turn.
        :return: The open stream, or ``None`` when ``run_id`` is not the run in progress (including
            one that has already ended).
        :raises AgentUnavailableError: If the Runtime cannot be reached or answers unexpectedly.
        """
        # No read timeout: the attached stream stays open for as long as the model keeps working.
        client = self._new_http_client(httpx2.Timeout(self._timeout_seconds, read=None))
        try:
            request = client.build_request(
                "GET",
                f"/runs/{run_id}/stream",
                headers={"Accept": "text/event-stream"},
            )
            async with asyncio.timeout(self._timeout_seconds):
                response = await client.send(request, stream=True)
        except (TimeoutError, httpx2.HTTPError) as exc:
            await client.aclose()
            raise AgentUnavailableError(f"Could not attach to run {run_id} on the Agent Runtime: {exc}") from exc
        except BaseException:
            await client.aclose()
            raise

        if response.status_code == HTTPStatus.OK:
            return AgentRun(run_id, client, response)

        detail = await self._read_and_close_refusal(client, response, action=f"attach to run {run_id}")
        if response.status_code == HTTPStatus.NOT_FOUND:
            return None
        raise AgentUnavailableError(
            f"The Agent Runtime refused to stream run {run_id} with {response.status_code}: {detail}"
        )

    async def change_prompt(
        self, run_id: str, command: dict[str, str]
    ) -> tuple[QueuedPrompt, ...] | PromptChangeFailure:
        """修改指定轮次的队列，返回最新队列或操作失败的原因。"""

        try:
            async with self._new_http_client(self._timeout_seconds) as client:
                response = await client.post(f"/runs/{run_id}/prompts", json=command)
            if response.status_code == HTTPStatus.OK:
                return parse_queued_prompts(response.json())

        except (httpx2.HTTPError, json.JSONDecodeError) as exc:
            raise AgentUnavailableError(f"Could not change prompts on run {run_id}: {exc}") from exc

        # 即使本轮还在运行，消息也可能在修改请求到达前就已投递。
        if response.status_code == HTTPStatus.CONFLICT:
            return PromptChangeFailure.PROMPT_NOT_PENDING

        if response.status_code == HTTPStatus.NOT_FOUND:
            return PromptChangeFailure.RUN_ENDED

        if response.status_code == HTTPStatus.TOO_MANY_REQUESTS:
            return PromptChangeFailure.QUEUE_FULL

        raise AgentUnavailableError(f"Runtime refused prompt change for run {run_id}: {response.status_code}")

    async def stop_run(self, run_id: str) -> bool:
        """Ask the Runtime to stop the run in progress, without waiting for it to wind down.

        The run ends the way a finished one does -- its stream closes, its context is committed
        -- so the caller learns it is over from ``running`` on :meth:`health`, not from here.

        :param run_id: The run meant. The Runtime refuses any other, so a late request cannot
            stop the turn that came after.
        :return: ``True`` when the stop was accepted, also for a repeated request; ``False`` when
            ``run_id`` is not the run in progress, including one that has already ended.
        :raises AgentUnavailableError: If the Runtime cannot be reached or answers oddly.
        """
        try:
            async with self._new_http_client(self._timeout_seconds) as client:
                response = await client.post(f"/runs/{run_id}/stop")
        except httpx2.HTTPError as exc:
            raise AgentUnavailableError(f"Could not ask the Agent Runtime to stop run {run_id}: {exc}") from exc
        if response.status_code == HTTPStatus.ACCEPTED:
            return True
        if response.status_code == HTTPStatus.NOT_FOUND:
            return False
        raise AgentUnavailableError(
            f"The Agent Runtime answered the stop of run {run_id} with {response.status_code}: {response.text[:200]}"
        )

    @asynccontextmanager
    async def _restoring(self, what: str, *, timeout_seconds: float) -> AsyncIterator[httpx2.AsyncClient]:
        """Open a client for one cold-start restore request, through which only ``200`` comes back.

        Every restore endpoint refuses the same way: ``409`` while a run (or existing history)
        occupies the Runtime, anything else when it cannot do what was asked. Requests sent
        through the yielded client raise for those instead of returning them::

            async with self._restoring("the cursors", timeout_seconds=self._timeout_seconds) as client:
                await client.put("/cursors", params=params)

        :param what: What is being restored, as it should read in an error message.
        :param timeout_seconds: Timeout for this exchange.
        :raises AgentBusyError: If the Runtime answers ``409``.
        :raises AgentUnavailableError: If the Runtime cannot be reached or answers anything but ``200``.
        """

        # A response hook rather than a check after the request: the context manager never
        # sees the response, and the hook keeps the check out of every caller's body.
        async def refuse_unless_ok(response: httpx2.Response) -> None:
            if response.status_code == HTTPStatus.OK:
                return
            detail = await self._read_error(response)
            if response.status_code == HTTPStatus.CONFLICT:
                raise AgentBusyError(detail)
            raise AgentUnavailableError(
                f"The Agent Runtime refused to restore {what} ({response.status_code}): {detail}"
            )

        try:
            async with self._new_http_client(timeout_seconds) as client:
                client.event_hooks["response"].append(refuse_unless_ok)
                yield client
        except httpx2.HTTPError as exc:
            raise AgentUnavailableError(f"Could not restore {what} on the Agent Runtime: {exc}") from exc

    async def _get_json(self, path: str, *, params: dict[str, int] | None = None) -> Any:
        """Perform one buffered GET and return its decoded body."""
        try:
            async with self._new_http_client(self._timeout_seconds) as client:
                response = await client.get(path, params=params)
                if response.status_code != HTTPStatus.OK:
                    raise AgentUnavailableError(
                        f"The Agent Runtime answered {path} with {response.status_code}: {response.text[:200]}"
                    )
                return response.json()
        except httpx2.HTTPError as exc:
            raise AgentUnavailableError(f"Could not reach the Agent Runtime at {path}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise AgentUnavailableError(f"The Agent Runtime answered {path} with non-JSON: {exc}") from exc

    async def _read_and_close_refusal(
        self,
        client: httpx2.AsyncClient,
        response: httpx2.Response,
        *,
        action: str,
    ) -> str:
        """Read refusal detail from a non-200 streamed response and always close its resources."""
        try:
            try:
                # Only a successful SSE body is allowed to stay open indefinitely.
                async with asyncio.timeout(self._timeout_seconds):
                    return await self._read_error(response, raise_on_read_error=True)
            finally:
                await _close_stream(client, response)
        except (TimeoutError, httpx2.HTTPError) as exc:
            raise AgentUnavailableError(f"Could not {action} on the Agent Runtime: {exc}") from exc

    @staticmethod
    async def _read_error(response: httpx2.Response, *, raise_on_read_error: bool = False) -> str:
        """Return the Runtime's explanation for a refusal, however it phrased it."""
        try:
            await response.aread()
        except httpx2.HTTPError as exc:  # pragma: no cover - only on a mid-refusal disconnect
            if raise_on_read_error:
                raise
            return f"the response body could not be read: {exc}"
        try:
            payload = response.json()
        except json.JSONDecodeError, UnicodeDecodeError:
            return response.text[:200]
        if isinstance(payload, dict) and "detail" in payload:
            detail = payload["detail"]
            # The Runtime answers some refusals with a structured detail so the caller can branch
            # on a code; its `message` is the part meant to be read.
            if isinstance(detail, dict) and "message" in detail:
                return str(detail["message"])
            return str(detail)
        return response.text[:200]


async def _close_stream(client: httpx2.AsyncClient, response: httpx2.Response) -> None:
    """Close a streamed response and its owning client even if closing the response fails."""
    try:
        await response.aclose()
    finally:
        await client.aclose()


def _raise_start_run_refusal(status_code: int, code: str, detail: str) -> NoReturn:
    """Translate a non-200 ``POST /runs`` response into its domain exception."""
    if status_code == HTTPStatus.CONFLICT:
        # The Runtime refuses a turn for unrelated reasons and reports them as 409;
        # only the code tells them apart, and the caller needs to know which it was.
        if code == WORKSPACE_SAVE_PENDING_CODE:
            raise AgentWorkspaceSavePendingError(detail)
        if code == ASK_USER_CONFLICT_CODE:
            raise AgentAskUserConflictError(detail)
        raise AgentBusyError(detail)
    if status_code == HTTPStatus.UNPROCESSABLE_ENTITY and code == ASK_USER_RESPONSE_INVALID_CODE:
        raise AgentAskUserValidationError(detail)
    raise AgentUnavailableError(f"The Agent Runtime refused the run with {status_code}: {detail}")


def _build_user_content(content: str, attachments: Sequence[AttachmentInput]) -> str | list[dict[str, Any]]:
    """Return the AG-UI user message content for a turn's text and attachments.

    A turn without attachments keeps sending a plain string, so a text-only conversation
    produces exactly the request body it always did.
    """
    if not attachments:
        return content

    # content 为空时不带 text 段，否则模型的用户内容里会多一个空字符串。
    parts: list[dict[str, Any]] = [{"type": "text", "text": content}] if content.strip() else []

    # 图片用 image 段，Runtime 才会在能看图的模型上把它作为图片发出；其他文件一律是 document 段。
    parts.extend(
        {
            "type": "image" if attachment.is_image else "document",
            "source": {"type": "url", "value": attachment.url, "mimeType": attachment.mime_type},
        }
        for attachment in attachments
    )
    return parts


def _refusal_code(response: httpx2.Response) -> str:
    """Return the machine-readable code the Runtime tagged a refusal with, if it did.

    Reads an already-buffered body: :meth:`_read_error` is called first and is what reads it.
    """
    try:
        payload = response.json()
    except json.JSONDecodeError, UnicodeDecodeError, httpx2.ResponseNotRead:
        return ""
    detail = payload.get("detail") if isinstance(payload, dict) else None
    return str(detail.get("code", "")) if isinstance(detail, dict) else ""


def _restore_outcome(response: httpx2.Response) -> str:
    """Read what the Runtime says it did with a restore request.

    Only ever logged, so an unreadable body degrades to a placeholder rather than turning a
    restore that did succeed into a failure.
    """
    try:
        payload = response.json()
    except json.JSONDecodeError, UnicodeDecodeError:
        return "unknown"
    outcome = payload.get("outcome") if isinstance(payload, dict) else None
    return str(outcome) if outcome else "unknown"


def _restored_version(response: httpx2.Response) -> int:
    """Read the context version out of a successful restore.

    Taken from the ``ETag`` the Runtime tags its context with, which is the same value the
    body carries -- and reading it from the header means not having to parse a document that
    can run to megabytes just to learn one integer.
    """
    try:
        return int(response.headers["ETag"])
    except (KeyError, ValueError) as exc:
        raise AgentUnavailableError(f"The Agent Runtime restored a context without a usable ETag: {exc}") from exc
