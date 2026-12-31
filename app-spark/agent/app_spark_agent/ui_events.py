"""Persist the AG-UI event history the client actually saw.

The stored copy is masked; the live stream is forwarded untouched. That split is deliberate.
Masking each delta as it goes past would run on every streamed token to catch a value that can
only be there if credential stripping had already failed, and it would still miss the value
whenever the model happened to split it across two chunks. The stored copy is coalesced per
message before it is masked, so it has the whole string to match against, and it is the copy an
audit reads. A client that sees a credential in its own stream is a client that already holds
one.
"""

from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from enum import StrEnum
from typing import Any

from ag_ui.core import (
    ActivitySnapshotEvent,
    BaseEvent,
    ReasoningMessageContentEvent,
    ReasoningMessageEndEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
)

from app_spark_agent.masking import mask_payload
from app_spark_agent.state import AppendLog


class _Family(StrEnum):
    """A group of AG-UI events that stream one value in deltas until a matching end event."""

    TEXT = "text"
    TOOL_ARGS = "toolArgs"
    REASONING = "reasoning"


_Buffers = dict[tuple[_Family, str], list[str]]


async def record_ui_events(
    stream: AsyncIterator[BaseEvent],
    *,
    log: AppendLog,
    run_id: str,
    user_prompt_ids: Collection[str] = (),
    prompt_attachments: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
) -> AsyncIterator[BaseEvent]:
    """向前端转发可见的 AG-UI 事件，合并增量后保存到日志。"""

    # 消息 ID 由每次流式响应随机生成，无法从模型历史还原。前端照常接收增量，
    # 日志按消息合并后保留原始 ID，既能在冷启动后回放，也不用为每个 token 单独写一行。
    buffers: _Buffers = {}
    try:
        async for event in stream:
            emitted = event
            if isinstance(event, ActivitySnapshotEvent) and event.activity_type == "pydantic_ai_enqueued_messages":
                # 只过滤工具入队的内部消息，其他类型的快照照常转发和记录。
                if event.message_id not in user_prompt_ids:
                    continue

                # pydantic-ai 的快照只带附件 URI 和 MIME，把文件名与大小一并补进快照供实时和回放展示。
                attachments = prompt_attachments.get(event.message_id) if prompt_attachments else None
                if attachments:
                    emitted = event.model_copy(update={"content": {**event.content, "attachments": list(attachments)}})

            yield emitted
            await _persist(_coalesce(emitted, buffers), log=log, run_id=run_id)
    finally:
        # Only reached with a non-empty buffer when the stream was truncated (the run was
        # cancelled outright mid-message). Terminating the open message keeps the stored sequence
        # replayable instead of leaving a message that never ends.
        await _persist(_terminate_open(buffers), log=log, run_id=run_id)


async def record_ui_event(event: BaseEvent, *, log: AppendLog, run_id: str) -> None:
    """Persist one event that never went through :func:`record_ui_events`, masked the same way.

    For the event a run ends with when its stream broke: the stream is gone by then, but a client
    replaying the log still needs to see the run end.
    """
    await _persist([event], log=log, run_id=run_id)


def _coalesce(event: BaseEvent, buffers: _Buffers) -> list[BaseEvent]:
    """Return what to store for ``event``: nothing for a delta, the whole message at its end."""
    match event:
        case TextMessageContentEvent():
            buffers.setdefault((_Family.TEXT, event.message_id), []).append(event.delta)
            return []
        case TextMessageEndEvent():
            return [*_assembled(buffers, _Family.TEXT, event.message_id), event]

        case ToolCallArgsEvent():
            buffers.setdefault((_Family.TOOL_ARGS, event.tool_call_id), []).append(event.delta)
            return []
        case ToolCallEndEvent():
            return [*_assembled(buffers, _Family.TOOL_ARGS, event.tool_call_id), event]

        case ReasoningMessageContentEvent():
            buffers.setdefault((_Family.REASONING, event.message_id), []).append(event.delta)
            return []
        case ReasoningMessageEndEvent():
            return [*_assembled(buffers, _Family.REASONING, event.message_id), event]

        case _:
            return [event]


def _assembled(buffers: _Buffers, family: _Family, key: str) -> list[BaseEvent]:
    """Return the single content event holding everything buffered for one message."""
    deltas = buffers.pop((family, key), [])
    if not deltas:
        return []
    return [_content_event(family, key, "".join(deltas))]


def _terminate_open(buffers: _Buffers) -> list[BaseEvent]:
    """Return content and end events closing every message left open by a truncated stream."""
    events: list[BaseEvent] = []
    for family, key in list(buffers):
        events.extend(_assembled(buffers, family, key))
        events.append(_end_event(family, key))
    return events


def _content_event(family: _Family, key: str, content: str) -> BaseEvent:
    match family:
        case _Family.TEXT:
            return TextMessageContentEvent(message_id=key, delta=content)
        case _Family.TOOL_ARGS:
            return ToolCallArgsEvent(tool_call_id=key, delta=content)
        case _Family.REASONING:
            return ReasoningMessageContentEvent(message_id=key, delta=content)


def _end_event(family: _Family, key: str) -> BaseEvent:
    match family:
        case _Family.TEXT:
            return TextMessageEndEvent(message_id=key)
        case _Family.TOOL_ARGS:
            return ToolCallEndEvent(tool_call_id=key)
        case _Family.REASONING:
            return ReasoningMessageEndEvent(message_id=key)


async def persist_ui_events(events: Sequence[BaseEvent], *, log: AppendLog, run_id: str) -> None:
    """Write AG-UI events to the durable log without streaming them."""
    await _persist(events, log=log, run_id=run_id)


async def _persist(events: Sequence[BaseEvent], *, log: AppendLog, run_id: str) -> None:
    if not events:
        return
    # Matches how the AG-UI encoder puts an event on the wire, so a stored event and a streamed
    # one are the same JSON document, apart from the masking. Masked whole rather than per
    # field: by this point the deltas of one message are joined, so however the model chose to
    # chunk a credential, it is a single string here.
    await log.append(
        run_id,
        [mask_payload(event.model_dump(mode="json", by_alias=True, exclude_none=True)) for event in events],
    )
