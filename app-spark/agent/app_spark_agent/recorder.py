"""Capture the raw model transcript before compaction can rewrite it."""

import json
from collections.abc import Sequence
from typing import Any

from pydantic_ai import ModelMessage, ModelMessagesTypeAdapter
from pydantic_ai.capabilities import AbstractCapability, CapabilityOrdering
from pydantic_ai.messages import ModelResponse
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.tools import RunContext

from app_spark_agent.state import AppendLog, ContextStore


async def record_messages(
    log: AppendLog,
    run_id: str,
    messages: Sequence[ModelMessage],
) -> None:
    """Append ``messages`` to the raw transcript exactly as they stand.

    :param log: Append-only channel receiving the serialized model messages.
    :param run_id: Run the recorded entries are attributed to.
    :param messages: Messages to persist; an empty sequence is a no-op.
    """
    if not messages:
        return
    payloads = json.loads(ModelMessagesTypeAdapter.dump_json(list(messages)))
    await log.append(run_id, payloads)


class TranscriptRecorder(AbstractCapability[Any]):
    """Record raw model messages before compaction and commit context on mid-run compaction.

    Compaction (e.g. ClearToolResults) mutates ctx.messages mid-run, so copying messages at run
    end loses raw content. Ordered outermost so hooks wrap every compaction capability::

        before_model_request (here)  -> record untouched suffix of ctx.messages
          └─ inner capabilities      -> compaction rewrites ctx.messages; wire hooks copy request_context.messages
                └─ model call        -> produces response
        after_model_request  (here)  -> commit compacted ctx.messages, record response, snapshot _settled

    Reads ctx.messages (persistent history) rather than request_context.messages (an ephemeral
    outgoing view). Normal turns pre-record their opening user turn before starting; deferred-
    resume runs pass initial_message_count instead.
    """

    def __init__(
        self,
        *,
        log: AppendLog,
        context_store: ContextStore,
        conversation_id: str,
        run_id: str,
        initial_message_count: int | None = None,
    ) -> None:
        self._log = log
        self._context_store = context_store
        self._conversation_id = conversation_id
        self._run_id = run_id
        self._initial_message_count = initial_message_count
        # Strong refs to recorded messages prevent GC address reuse, keeping id() matching sound.
        self._settled: list[ModelMessage] | None = None
        self._sent: list[ModelMessage] | None = None
        self._compactions = 0

    @property
    def compactions(self) -> int:
        """Number of mid-run context commits triggered by compaction."""
        return self._compactions

    def get_ordering(self) -> CapabilityOrdering:
        """Pin outermost so hooks wrap every compaction capability."""
        return CapabilityOrdering(position="outermost")

    async def before_model_request(
        self,
        ctx: RunContext[Any],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        """Record newly appended messages before inner capabilities can compact ctx.messages."""
        messages = ctx.messages
        await self._record(self._unrecorded(messages))
        self._sent = list(messages)
        return request_context

    async def prepare_model_request(
        self,
        ctx: RunContext[Any],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        """补录异步执行 before_model_request 期间收到的用户输入。"""

        # 所有前置钩子执行完后，pydantic-ai 会再投递一次 asap 消息，重试时不会重复投递。
        # 这些消息也要补进快照，否则会把消息数量的变化误判为上下文压缩。
        if self._sent is not None and request_context.attempt == 1:
            late = [m for m in ctx.messages[len(self._sent) :] if self._is_run_prompt(m)]
            if late:
                await self._record(late)
                self._sent.extend(late)

        return request_context

    async def after_model_request(
        self,
        ctx: RunContext[Any],
        *,
        request_context: ModelRequestContext,
        response: ModelResponse,
    ) -> ModelResponse:
        """Record the raw response and commit ctx.messages when compaction rewrote it."""
        settled = list(ctx.messages)
        if self._was_compacted(settled):
            self._compactions += 1
            # Commit immediately so a crash mid-run does not re-pay summarizing compaction.
            # If the run later fails, this leaves a valid context ending on an unanswered request.
            await self._context_store.commit(settled, conversation_id=self._conversation_id)
        await self._record([response])
        settled.append(response)
        self._settled = settled
        return response

    async def flush_trailing(self, messages: Sequence[ModelMessage]) -> None:
        """Record trailing tool-return messages produced right before a deferred pause."""
        trailing = self._unrecorded(messages)
        if not trailing:
            return
        await self._record(trailing)
        if self._settled is not None:
            self._settled = [*self._settled, *trailing]

    def _unrecorded(self, messages: Sequence[ModelMessage]) -> list[ModelMessage]:
        """Return messages appended since the previous request settled.

        First request (_settled is None):
          normal turn:     [...prior, merged(tail + user)]  -> pre-recorded; merge breaks id/len diff
          deferred-resume: [...prior, new_tool_return]      -> messages=[] has no user-turn merge;
                                                               CallToolsNode strictly appends after prior

        Later requests (only appends occur between settled and next before_model_request):
          [summary(new), ...known..., last_settled, new_1, new_2]
                                           ^         └────┬────┘
                                       stop here       returned
          Scanning backward skips compaction summaries spliced in at the head.
        """
        if self._settled is None:
            if self._initial_message_count is not None:
                return list(messages[self._initial_message_count :])

            # 轮首的用户输入已提前记录，首次请求前投递的追加消息还需要补录。
            return [m for m in messages if self._is_run_prompt(m)]

        recorded = {id(message) for message in self._settled}
        appended = 0
        for message in reversed(messages):
            if id(message) in recorded:
                break
            appended += 1
        return list(messages[len(messages) - appended :]) if appended else []

    def _is_run_prompt(self, message: ModelMessage) -> bool:
        return message.run_id == self._run_id and "queued_prompt" in (message.metadata or {})

    def _was_compacted(self, settled: Sequence[ModelMessage]) -> bool:
        """Return whether compaction replaced or resized ctx.messages (rewritten entries are new objects)."""
        sent = self._sent
        if sent is None:
            return False
        if len(settled) != len(sent):
            return True
        return any(after is not before for after, before in zip(settled, sent, strict=True))

    async def _record(self, messages: Sequence[ModelMessage]) -> None:
        await record_messages(self._log, self._run_id, messages)
