"""Running a turn as a task of its own, so that it outlives the request that started it.

A turn used to be driven by the SSE response body: the model ran for exactly as long as someone
was reading. A browser that reloaded, or a network blip anywhere between it and this process,
cancelled the generator and with it the run -- half a turn of tool calls, no committed context,
and an "interrupted" commit nobody asked for.

So the run is a task this module owns, and the response is only a subscriber to what it emits.
A subscriber that goes away stops reading and nothing else. Stopping a turn is an explicit
request instead (:meth:`RunSupervisor.request_stop`), delivered through pydantic-ai's own
cancellation so that the turn still ends the way a finished one does: a closed event stream, a
committed context, a commit of whatever files it had touched.

This module knows nothing about HTTP, Git or replication. What has to happen once a turn is over
is handed in by the caller as ``finish``.
"""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, model_validator
from pydantic_ai import DeferredToolRequests
from pydantic_ai.capabilities import AbstractCapability, AgentNode, NodeResult, WrapRunHandler
from pydantic_ai.exceptions import UserError
from pydantic_ai.messages import DocumentUrl, ImageUrl, ModelRequest, UserContent, UserPromptPart
from pydantic_ai.run import AgentRunResult
from pydantic_ai.tools import RunContext
from pydantic_graph import End

from app_spark_agent.attachments import IMAGE_MEDIA_TYPES, parse_attachment_id

# Imported under a different name, as in routes: these lines carry run ids and error messages, and
# only this logger masks credentials and labels them with the session.
from app_spark_agent.observability import log as logger

MAX_QUEUED_PROMPTS = 10
MAX_PROMPT_ATTACHMENTS = 10


class PromptPriority(StrEnum):
    """决定追加的消息何时交给模型。"""

    # 等当前任务做完，再在同一轮里处理这条消息。
    WHEN_IDLE = "when_idle"
    # 在下一次模型请求时带上这条消息，不打断正在执行的工具。
    ASAP = "asap"


class PromptEditAction(StrEnum):
    """只对尚未投递的用户消息生效。"""

    # 把原消息从 WHEN_IDLE 改为 ASAP，不重复入队。
    PROMOTE = "promote"
    # 撤回这条消息，不停止当前任务。
    REMOVE = "remove"


class PromptAttachment(BaseModel, extra="forbid"):
    """追加输入携带的单个附件引用及展示元信息。"""

    id: str = Field(min_length=1, max_length=64)
    url: str = Field(min_length=1, max_length=256)
    filename: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(min_length=1, max_length=128)
    size: int = Field(ge=0)

    @model_validator(mode="after")
    def _validate_url(self) -> PromptAttachment:
        # 队列追加只接受控制面签发的附件引用，避免绕过 run_input 的 URL 校验。
        if parse_attachment_id(self.url) is None:
            raise ValueError("attachment url must use app-spark-attachment://<uuid>")

        return self


class AddPrompt(BaseModel, extra="forbid"):
    content: str = Field(default="", max_length=32768)
    priority: PromptPriority
    attachments: list[PromptAttachment] = Field(
        default_factory=list[PromptAttachment],
        max_length=MAX_PROMPT_ATTACHMENTS,
    )

    @model_validator(mode="after")
    def _validate_non_empty(self) -> AddPrompt:
        if not self.content.strip() and not self.attachments:
            raise ValueError("content and attachments cannot both be empty")

        return self


class EditPrompt(BaseModel, extra="forbid"):
    id: str
    action: PromptEditAction


def build_prompt_message(command: AddPrompt) -> ModelRequest:
    """把追加指令组装成可入队的 ModelRequest，纯文本保持 str，带附件时拼为多模态列表。"""

    if not command.attachments:
        # 记录器会跳过已记录的轮首输入，给追加消息打标记，避免漏记首次请求前投递的消息。
        return ModelRequest(parts=[UserPromptPart(content=command.content)], metadata={"queued_prompt": True})

    parts: list[UserContent] = []
    if command.content:
        parts.append(command.content)

    for attachment in command.attachments:
        if attachment.mime_type in IMAGE_MEDIA_TYPES:
            parts.append(ImageUrl(url=attachment.url, media_type=attachment.mime_type))
        else:
            parts.append(DocumentUrl(url=attachment.url, media_type=attachment.mime_type))

    return ModelRequest(parts=[UserPromptPart(content=parts)], metadata={"queued_prompt": True})


def _extract_prompt_text(part: UserPromptPart) -> str:
    """从排队消息的 UserPromptPart 中提取纯文本正文，纯附件消息返回空串。"""

    if isinstance(part.content, str):
        return part.content

    return "\n".join(item for item in part.content if isinstance(item, str))


class RuntimeClosingError(RuntimeError):
    """Runtime 关闭期间已停止当前轮次，此时再启动新一轮就抛出此异常。"""


class RunControl(AbstractCapability[Any]):
    """通过当前轮次的运行上下文处理队列操作和停止请求。"""

    def __init__(self, *, model_id: str | None = None) -> None:
        self._ctx: RunContext[Any] | None = None
        self._ready = asyncio.Event()
        self.model_id = model_id
        self.stop_requested = False
        # 工具也能把内部消息放进队列，只允许用户操作自己提交的消息。
        self.user_prompt_ids: set[str] = set()
        # 按 enqueue_id 留存附件展示元信息，供列表查询和 ACTIVITY_SNAPSHOT 补充文件名与大小。
        self.prompt_attachments: dict[str, list[dict[str, Any]]] = {}
        # 每次空闲收尾只放行队头一条 when_idle，其余暂存在这里保留原 enqueue_id 与顺序。
        self._stashed_idle: list[Any] = []

    async def wrap_run(self, ctx: RunContext[Any], *, handler: WrapRunHandler) -> AgentRunResult[Any]:
        """在其他能力执行异步 before_run 钩子之前开始接收指令。"""

        self._ctx = ctx
        self._ready.set()

        # 启动期间收到的停止请求，等拿到上下文后立即执行。
        if self.stop_requested:
            ctx.cancel()

        return await handler()

    async def before_node_run(
        self,
        ctx: RunContext[Any],
        *,
        node: AgentNode[Any],
    ) -> AgentNode[Any]:
        """下一个节点开始前把暂存的排队消息放回队列，保持原 ID 和顺序。"""

        self._restore_stashed(ctx)
        return node

    async def after_node_run(
        self,
        ctx: RunContext[Any],
        *,
        node: AgentNode[Any],
        result: NodeResult[Any],
    ) -> NodeResult[Any]:
        """空闲收尾前只留队头一条 when_idle 给 pydantic-ai 出队，其余等下一次空闲再发。"""

        if not isinstance(result, End):
            return result

        # 提问暂停时保留原有行为，不拆开挂起队列。
        if isinstance(result.data.output, DeferredToolRequests):
            return result

        pending = ctx.pending_messages
        if not pending:
            return result

        user_idle = [
            item
            for item in pending
            if item.enqueue_id in self.user_prompt_ids and item.priority == PromptPriority.WHEN_IDLE.value
        ]
        if not user_idle:
            return result

        # 还有未投递的 asap 时先让它单独执行，所有 when_idle 都留到真正空闲后再逐条出队。
        has_asap = any(item.priority == PromptPriority.ASAP.value for item in pending)
        keep_count = 0 if has_asap else 1
        for item in user_idle[keep_count:]:
            if ctx.dequeue(item.enqueue_id):
                self._stashed_idle.append(item)

        return result

    def _restore_stashed(self, ctx: RunContext[Any]) -> None:
        """把上次收尾时暂存的排队消息按原序放回 ctx.pending_messages。"""

        if not self._stashed_idle:
            return

        pending = ctx.pending_messages
        stashed = self._stashed_idle
        self._stashed_idle = []
        if pending is None:
            return

        for item in stashed:
            try:
                pending.append(item)
            except UserError:
                return

    def close(self) -> None:
        """即使在进入 wrap_run 前启动失败，也要唤醒等待上下文的请求。"""

        self._ctx = None
        self._stashed_idle.clear()
        self._ready.set()

    def list_prompts(self) -> list[dict[str, Any]]:
        """直接读取当前队列，避免额外同步消息的投递状态和优先级。"""

        if self._ctx is None:
            return []

        self._restore_stashed(self._ctx)
        prompts: list[dict[str, Any]] = []
        # 工具也会往队列里写内部消息，这里只展示用户提交的内容。
        for item in self._ctx.pending_messages or ():
            if item.enqueue_id in self.user_prompt_ids:
                part = item.messages[0].parts[0]
                assert isinstance(part, UserPromptPart)
                entry: dict[str, Any] = {
                    "id": item.enqueue_id,
                    "content": _extract_prompt_text(part),
                    "priority": item.priority,
                }
                attachments = self.prompt_attachments.get(item.enqueue_id)
                if attachments:
                    entry["attachments"] = list(attachments)

                prompts.append(entry)

        return prompts

    async def change_prompt(self, command: AddPrompt | EditPrompt) -> bool | None:
        """修改当前队列，轮次不再接收指令时返回 None，消息已投递或不可操作时返回 False。"""

        # 前端收到 RUN_STARTED 时，Agent 可能还没进入 wrap_run。
        await self._ready.wait()
        ctx = self._ctx
        if self.stop_requested or ctx is None:
            return None

        self._restore_stashed(ctx)

        if isinstance(command, EditPrompt):
            if command.id not in self.user_prompt_ids:
                return False

            if command.action is PromptEditAction.REMOVE:
                removed = ctx.dequeue(command.id)
                if removed:
                    self.prompt_attachments.pop(command.id, None)

                return removed

            return ctx.set_enqueue_priority(command.id, PromptPriority.ASAP.value)

        # 检查容量和入队之间不能有 await，避免多个标签页同时提交时超出上限。
        if len(self.list_prompts()) >= MAX_QUEUED_PROMPTS:
            raise asyncio.QueueFull

        message = build_prompt_message(command)
        try:
            key = ctx.enqueue(message, priority=command.priority.value)
        except UserError:
            # 最后一次投递后队列就关闭了，此时这一轮可能还在收尾。
            return None

        assert key is not None
        self.user_prompt_ids.add(key)
        if command.attachments:
            self.prompt_attachments[key] = [
                attachment.model_dump(include={"id", "filename", "mime_type", "size"})
                for attachment in command.attachments
            ]

        return True

    def request_stop(self) -> None:
        """请求停止当前轮次，重复请求或轮次已结束时不产生额外影响。"""

        self.stop_requested = True
        self._ready.set()

        # 通过 pydantic-ai 取消，收尾时仍能把已产生的消息保存到会话上下文。
        if self._ctx is not None:
            self._ctx.cancel()


class RunEvents:
    """The encoded SSE chunks of one run, kept for as long as the run is referenced.

    The task is running before even the starting response is iterated, and additional subscribers
    may attach mid-run via ``GET /runs/{run_id}/stream``; every subscriber therefore starts from
    the first chunk and follows new ones until the stream closes.

    Nothing is trimmed once read. Trimming would buy little -- one turn's events are kilobytes to
    a few megabytes, and they go when the run does -- and would make "from the first chunk" true
    only for the first subscriber, which a reconnecting one would then silently not get.
    """

    def __init__(self) -> None:
        self._chunks: list[str] = []
        self._closed = False
        # Replaced on every change rather than cleared: a subscriber waits on the event that was
        # current when it found nothing new, and must be woken by the very next change.
        self._changed = asyncio.Event()

    def append(self, chunk: str) -> None:
        """Add one chunk and wake every waiting subscriber."""
        self._chunks.append(chunk)
        self._notify()

    def close(self) -> None:
        """Mark the stream complete. Subscribers end once they have read everything."""
        self._closed = True
        self._notify()

    async def subscribe(self) -> AsyncIterator[str]:
        """Yield every chunk from the first, then follow new ones until the stream closes."""
        sent = 0
        while True:
            while sent < len(self._chunks):
                yield self._chunks[sent]
                sent += 1
            if self._closed:
                return
            await self._changed.wait()

    def _notify(self) -> None:
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()


@dataclass(frozen=True)
class ActiveRun:
    """One run in progress: its identity, what it has emitted, and the task driving it."""

    run_id: str
    events: RunEvents
    control: RunControl
    task: asyncio.Task[None]
    content_type: str = "text/event-stream"
    response_headers: Mapping[str, str] = field(default_factory=dict[str, str])


class RunSupervisor:
    """Own the run in progress, if there is one.

    The run guard already makes sure there is at most one; this holds on to it, because a task
    nobody references can be garbage-collected mid-run, and because a stop request and a
    shutdown both need to find it again.
    """

    def __init__(self) -> None:
        self._current: ActiveRun | None = None
        self._closing = False

    @property
    def current(self) -> ActiveRun | None:
        """Return the run in progress, or ``None``."""
        return self._current

    @property
    def closing(self) -> bool:
        """Return whether the process is shutting down.

        A run winding down then should not wait on the network: shutdown drains the state
        itself, against a deadline of its own.
        """
        return self._closing

    def start(
        self,
        *,
        run_id: str,
        control: RunControl,
        events: AsyncIterator[str],
        finish: Callable[[bool], Awaitable[None]],
        release: Callable[[], None],
        record_error: Callable[[str], Awaitable[str]],
        content_type: str = "text/event-stream",
        response_headers: Mapping[str, str] | None = None,
    ) -> ActiveRun:
        """Start driving one run, and return it with the task already scheduled.

        Started before the caller returns its response, so that a client which hangs up during
        the handshake still leaves a turn that runs to its end.

        Example::

            run = supervisor.start(run_id=..., control=control, events=encoded, finish=finish,
                                   release=lease.release, record_error=end_with_error)
            return StreamingResponse(run.events.subscribe(), media_type="text/event-stream")

        :param run_id: The run's identifier, as the client chose it.
        :param control: 负责接收本轮队列操作和停止请求的控制器。
        :param events: The run's encoded SSE chunks. Driving this iterator is running the turn.
        :param finish: Called once the events are over, with whether the event stream ran to its
            end rather than being broken off. Saving the workspace and flushing state goes here.
        :param release: Hands the run guard back. Called after ``finish``, and always.
        :param record_error: Records a failure that broke the event stream itself, wherever the
            run's events are kept, and returns it encoded as a final chunk -- so that neither a
            subscriber nor a later replay sees a run that just stopped. Must not raise.
        :param content_type: Media type the stream is served under for both initial and attached
            subscribers.
        :param response_headers: Additional encoder headers to carry onto attached subscribers.
        :return: The run now in progress.
        :raises RuntimeClosingError: If shutdown has begun. A run admitted just before it, still
            preparing when the run in progress was stopped, would otherwise start afterwards and
            be cut off with no wind-down at all.
        """
        if self._closing:
            raise RuntimeClosingError("The Agent Runtime is shutting down.")
        buffered = RunEvents()
        task = asyncio.create_task(
            self._drive(
                run_id=run_id,
                source=events,
                sink=buffered,
                finish=finish,
                release=release,
                record_error=record_error,
            ),
            name=f"run-{run_id}",
        )
        run = ActiveRun(
            run_id=run_id,
            events=buffered,
            control=control,
            task=task,
            content_type=content_type,
            response_headers=dict(response_headers or {}),
        )
        self._current = run
        return run

    def get(self, run_id: str) -> ActiveRun | None:
        """Return the run in progress if its id matches ``run_id``, else ``None``.

        Naming ``run_id`` prevents a late subscriber from silently attaching to the next turn.

        :param run_id: Identifier of the run the caller wants to follow.
        :return: The matching :class:`ActiveRun`, or ``None`` if it has ended or never matched.
        """
        run = self._current
        if run is None or run.run_id != run_id:
            return None
        return run

    def request_stop(self, run_id: str) -> bool:
        """Ask the run in progress to stop, if it is the one named.

        :param run_id: Run the caller means. A stale id must not stop the turn after it.
        :return: Whether ``run_id`` is the run in progress. ``True`` again on a repeated request.
        """
        run = self._current
        if run is None or run.run_id != run_id:
            return False
        run.control.request_stop()
        return True

    async def aclose(self, *, stop_timeout_seconds: float, wind_down_timeout_seconds: float) -> None:
        """Stop the run in progress, if any, and wait a bounded time for it to finish winding down.

        Asked politely first, so the turn's context still gets committed. A run that does not
        stop within the bound is cancelled outright, and still winds down: ``finish`` runs either
        way, it only loses the context commit.

        Cancelling does not end a task, it only interrupts it once: the wind-down that follows is
        ordinary awaits again, and the workspace commit in it queues behind any push the
        background saver has in flight. That is why the wind-down has a bound of its own. A run
        still winding down past it is left running, not cancelled a second time -- the commit is
        shielded and holds the Git lock, so it stays consistent whether anyone awaits it or not --
        and shutdown carries on to the drain, which still has the state to hand over.

        :param stop_timeout_seconds: How long the polite stop gets before the task is cancelled.
        :param wind_down_timeout_seconds: How long a cancelled run then gets to wind down.
        """
        self._closing = True
        run = self._current
        if run is None:
            return
        run.control.request_stop()
        if await _settled(run.task, timeout_seconds=stop_timeout_seconds):
            return
        logger.warning(
            "run %s did not stop within %.0fs, cancelling it; its context will not be committed",
            run.run_id,
            stop_timeout_seconds,
        )
        run.task.cancel()
        if not await _settled(run.task, timeout_seconds=wind_down_timeout_seconds):
            logger.warning(
                "run %s was still winding down %.0fs after being cancelled; shutting down without "
                "waiting for it, so its files may not be part of what gets handed over",
                run.run_id,
                wind_down_timeout_seconds,
            )

    async def _drive(
        self,
        *,
        run_id: str,
        source: AsyncIterator[str],
        sink: RunEvents,
        finish: Callable[[bool], Awaitable[None]],
        release: Callable[[], None],
        record_error: Callable[[str], Awaitable[str]],
    ) -> None:
        completed = False
        try:
            try:
                async for chunk in source:
                    sink.append(chunk)
            finally:
                # When this loop is left early, pydantic-ai's own run task has to be torn down
                # now, not whenever the generator happens to be collected.
                if isinstance(source, AsyncGenerator):
                    await source.aclose()
            # Only says the stream was not broken off. A stopped turn ends its stream normally
            # too, so whether it got to finish is for ``finish`` to combine with what the agent
            # reported; whether the model succeeded is the transcript's to tell.
            completed = True
        except Exception as exc:  # noqa: BLE001
            # pydantic-ai turns model and tool failures into events of their own. Reaching here
            # means the stream itself broke, e.g. the AG-UI log could not be written.
            logger.exception("the event stream of run %s broke", run_id)
            sink.append(await record_error(f"The Agent Runtime could not continue this run: {exc}"))
        finally:
            try:
                await finish(completed)
            except Exception:  # noqa: BLE001
                # Nobody awaits this task, so an exception left to escape would only ever show up
                # as "never retrieved". The run guard must be handed back regardless.
                logger.exception("run %s could not be wound down cleanly", run_id)
            finally:
                release()
                if self._current is not None and self._current.run_id == run_id:
                    self._current = None
                # Last, so that a subscriber seeing the stream end can rely on /health already
                # reporting the Runtime as idle.
                sink.close()
                logger.info("run stream closed run_id=%s stream_completed=%s", run_id, completed)


async def _settled(task: asyncio.Task[None], *, timeout_seconds: float) -> bool:
    """Wait up to a bound for ``task`` to finish, without cancelling it when the bound passes."""
    done, _ = await asyncio.wait({task}, timeout=timeout_seconds)
    return bool(done)
