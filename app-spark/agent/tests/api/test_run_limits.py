"""Per-run request limits and limit-approaching warnings on POST /runs."""

from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from pydantic_ai.messages import ModelMessage, ModelRequest, SystemPromptPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel

from app_spark_agent import settings
from tests.api.support import ApiFactory, get_context, run_turn


def _echo_tool(step: int) -> str:
    """Return a step-specific marker so each call succeeds cleanly."""
    return f"step-{step}"


def _multi_step_model(tool_steps: int, *, seen_warnings: list[str] | None = None) -> FunctionModel:
    """Issue tool_steps sequential tool calls before returning a final text reply."""
    calls_made = 0

    async def stream(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str | DeltaToolCalls]:
        nonlocal calls_made
        if seen_warnings is not None:
            for message in messages:
                if not isinstance(message, ModelRequest):
                    continue
                for part in message.parts:
                    if (
                        isinstance(part, (SystemPromptPart, UserPromptPart))
                        and isinstance(part.content, str)
                        and "Configured run limits are approaching." in part.content
                    ):
                        seen_warnings.append(part.content)
        if calls_made < tool_steps:
            calls_made += 1
            yield {
                0: DeltaToolCall(
                    name="_echo_tool",
                    json_args=f'{{"step": {calls_made}}}',
                    tool_call_id=f"call-{calls_made}",
                )
            }
            return
        yield f"finished after {calls_made} tool steps"

    return FunctionModel(stream_function=stream)


def test_a_single_run_exceeds_pydantic_ai_default_50_request_limit(make_api: ApiFactory) -> None:
    """Regression: a turn with more than 50 model requests finishes under the raised limit."""
    # 55 tool calls + 1 final answer = 56 model requests (> pydantic-ai's default 50).
    api = make_api(model=_multi_step_model(55), tools=[_echo_tool])
    conversation_id = str(uuid4())

    outcome = run_turn(api, conversation_id=conversation_id)

    assert outcome.event_types[-1] == "RUN_FINISHED"
    assert "RUN_ERROR" not in outcome.event_types
    assert outcome.reply == "finished after 55 tool steps"
    assert get_context(api)["conversation_id"] == conversation_id


def test_warn_near_limits_injects_warning_without_surfacing_an_error(
    make_api: ApiFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Approaching RUN_MAX_REQUESTS warns the model via a request-scoped SystemPromptPart."""
    monkeypatch.setattr(settings, "RUN_MAX_REQUESTS", 10)
    seen_warnings: list[str] = []
    # 9 tool calls + 1 final answer = 10 requests; before the 10th request usage.requests == 9 (90%).
    api = make_api(model=_multi_step_model(9, seen_warnings=seen_warnings), tools=[_echo_tool])

    outcome = run_turn(api, conversation_id=str(uuid4()))

    assert outcome.event_types[-1] == "RUN_FINISHED"
    assert "RUN_ERROR" not in outcome.event_types
    assert outcome.reply == "finished after 9 tool steps"
    assert len(seen_warnings) == 1
    assert "9/10 requests used" in seen_warnings[0]
    assert "Configured run limits are approaching." not in outcome.reply


def test_exceeding_run_max_requests_stops_the_run(
    make_api: ApiFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "RUN_MAX_REQUESTS", 4)
    # 4 tool calls need a 5th model request for the final reply, exceeding the limit of 4.
    api = make_api(model=_multi_step_model(4), tools=[_echo_tool])

    outcome = run_turn(api, conversation_id=str(uuid4()))

    assert outcome.event_types[-1] == "RUN_ERROR"
    assert "request_limit of 4" in outcome.events[-1]["message"]


def test_zero_run_max_requests_disables_the_limit_and_warning(
    make_api: ApiFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "RUN_MAX_REQUESTS", 0)
    seen_warnings: list[str] = []
    api = make_api(model=_multi_step_model(55, seen_warnings=seen_warnings), tools=[_echo_tool])

    outcome = run_turn(api, conversation_id=str(uuid4()))

    assert outcome.event_types[-1] == "RUN_FINISHED"
    assert outcome.reply == "finished after 55 tool steps"
    assert seen_warnings == []
