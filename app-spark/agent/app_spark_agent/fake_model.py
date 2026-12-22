"""不依赖真实 LLM 的确定性模型，让 Runtime 可以被零成本地真正启动。

不直接用 pydantic-ai 自带的 ``TestModel``（``MODEL=test`` 就能启用）的原因是：它会拿编造的
参数去调用**所有**可用工具，包括 Shell，行为既不确定也读不懂。这里要的是一段演得像 LLM 的
确定性脚本。

四个场景：

- ``write-file``（默认）：先调 ``write_file`` 落一个文件，拿到工具结果后再流式回一段说明。
  一轮里就覆盖了工具调用 delta、工具结果、一轮内多次模型请求，以及 workspace 真实变更。
- ``chat``：只流式回文本，用于最朴素的「SSE 通不通」断言。
- ``slow``：先吐一个 chunk 让流真的开始，再挂起 ``FAKE_DELAY_SECONDS``。调用方因此可以在
  run 确实在飞的时候发第二个请求，去验证 Runtime 的 409——不靠 sleep 猜时序。
- ``ask-user``：先调 ``ask_user_question`` 提出单选 + 多选两道题并暂停本轮；恢复后回显收到的答案
  （或在用户忽略提问直接发新消息时，回显新消息）。

用法::

    APP_SPARK_AGENT_MODEL=fake:write-file uv run uvicorn app_spark_agent.server.asgi:app

已知边界：SummarizingCompaction 固定用沙箱默认模型写总结，fake 下默认模型就是这段脚本，
届时它会去写文件而不是总结。触发点在 COMPACTION_TARGET_TOKENS（默认 48 万 token），假模型的
使用场景够不到，因此不做处理。
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field

from pydantic_ai.messages import (
    BinaryContent,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserContent,
    UserPromptPart,
)
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai_harness.ask_user import TOOL_NAME as ASK_USER_TOOL

from app_spark_agent import settings

# ``infer_model`` 只认 ``provider:model``，未知 provider 会直接抛 UserError，所以这个前缀
# 必须在 `build_model()` 里被提前拦下来，不能指望 pydantic-ai 分发。
FAKE_MODEL_PREFIX = "fake:"

# harness ``FileSystem`` 能力暴露的写文件工具，签名是 ``write_file(path, content)``。
WRITE_FILE_TOOL = "write_file"

SCENARIO_WRITE_FILE = "write-file"
SCENARIO_CHAT = "chat"
SCENARIO_SLOW = "slow"
SCENARIO_ASK_USER = "ask-user"

DEFAULT_SCENARIO = SCENARIO_WRITE_FILE
SCENARIOS = (SCENARIO_WRITE_FILE, SCENARIO_CHAT, SCENARIO_SLOW, SCENARIO_ASK_USER)

# 假模型每轮写的文件名。带上轮次，连续多轮就会留下可区分、可断言的产物。
NOTE_FILENAME_TEMPLATE = "fake-agent-note-{turn}.md"

# 文本按「词 + 其后空白」切块。一次性吐完的假模型会让 delta 通路的 bug 悄悄溜过去。
_CHUNK_RE = re.compile(r"\S+\s*")


class UnknownFakeScenarioError(ValueError):
    """``APP_SPARK_AGENT_MODEL`` 指定了一个不存在的假场景。"""


@dataclass(frozen=True)
class ToolCallStep:
    """本次模型请求要发起的一次工具调用。"""

    tool_name: str
    args: dict[str, object]
    tool_call_id: str


@dataclass(frozen=True)
class TextStep:
    """本次模型请求要流式吐出的文本。

    :param chunks: 依次吐出的文本块。
    :param pause_after: 在第几块之后挂起 ``FAKE_DELAY_SECONDS``；``None`` 表示不挂起。
    """

    chunks: tuple[str, ...]
    pause_after: int | None = field(default=None)


Step = ToolCallStep | TextStep


def build_fake_model(scenario: str) -> Model:
    """构造 ``fake:`` 前缀指定的假模型。

    :param scenario: ``fake:`` 之后的部分，空串表示使用默认场景。
    :return: 一个不发起任何网络请求的确定性模型。
    :raises UnknownFakeScenarioError: 场景名不在 :data:`SCENARIOS` 里。
    """
    name = scenario or DEFAULT_SCENARIO
    if name not in SCENARIOS:
        supported = ", ".join(SCENARIOS)
        raise UnknownFakeScenarioError(f"Unknown fake model scenario: {name!r}. Supported scenarios: {supported}.")

    async def stream(
        messages: list[ModelMessage],
        info: AgentInfo,
    ) -> AsyncIterator[str | DeltaToolCalls]:
        step = plan_step(name, messages)
        if isinstance(step, ToolCallStep):
            # 一次流式响应里不能混着吐文本和工具调用，所以「写文件」和「说明写了什么」
            # 天然就是两次模型请求——这也正是真实 Agent 循环的样子。
            yield {
                0: DeltaToolCall(
                    name=step.tool_name,
                    json_args=json.dumps(step.args),
                    tool_call_id=step.tool_call_id,
                )
            }
            return
        for index, chunk in enumerate(step.chunks):
            yield chunk
            if step.pause_after is not None and index == step.pause_after:
                await asyncio.sleep(settings.FAKE_DELAY_SECONDS)

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        # 摘要调用只接收本轮用户输入，不应再次触发写文件工具。
        if name == SCENARIO_WRITE_FILE and not info.function_tools:
            try:
                payload = json.loads(last_user_prompt(messages))
            except json.JSONDecodeError:
                payload = None

            if isinstance(payload, dict) and payload.keys() == {"user_message"}:
                # 写笔记场景只模拟两种固定回答，混合输入的语言判断交给真实模型测试。
                subject = "新增笔记" if "笔记" in payload["user_message"] else "Add a note"
                return ModelResponse(parts=[TextPart(content=f"feat(notes): {subject}")])

        # 非流式入口。正常 run 全走 stream，但压缩之类的内部调用可能落到这里，给它一个
        # 说得通的答复，好过让 FunctionModel 抛「必须提供 function」。
        step = plan_step(name, messages)
        if isinstance(step, ToolCallStep):
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name=step.tool_name,
                        args=step.args,
                        tool_call_id=step.tool_call_id,
                    )
                ]
            )
        return ModelResponse(parts=[TextPart(content="".join(step.chunks))])

    return FunctionModel(respond, stream_function=stream, model_name=f"{FAKE_MODEL_PREFIX}{name}")


def plan_step(scenario: str, messages: Sequence[ModelMessage]) -> Step:
    """决定这一次模型请求该做什么。

    状态一律从 ``messages`` 推导，不用闭包计数器：一个进程要服务很多轮对话，计数器会让第二
    轮行为错乱，而压缩会在一轮中间改写历史，把任何攒在外面的状态也一并弄脏。

    :param scenario: 已校验过的场景名。
    :param messages: 本次请求的完整历史。
    :return: 本次请求要执行的动作。
    """
    prompt = last_user_prompt(messages)
    if scenario == SCENARIO_CHAT:
        return TextStep(chunks=chunks(f"You said: {prompt}"))
    if scenario == SCENARIO_SLOW:
        # 挂在第一块之后：调用方能先收到流真的开始了，再放心地去触发并发请求。
        return TextStep(chunks=chunks(f"Thinking about: {prompt}"), pause_after=0)
    if scenario == SCENARIO_ASK_USER:
        return _plan_ask_user_step(messages, prompt)

    turn = count_user_prompts(messages)
    filename = NOTE_FILENAME_TEMPLATE.format(turn=turn)
    if wrote_file_this_run(messages):
        return TextStep(chunks=chunks(f"Done. I wrote your request into {filename}."))
    return ToolCallStep(
        tool_name=WRITE_FILE_TOOL,
        args={"path": filename, "content": f"# Turn {turn}\n\n{prompt}\n"},
        tool_call_id=f"fake-write-file-{turn}",
    )


def _plan_ask_user_step(messages: Sequence[ModelMessage], prompt: str) -> Step:
    """Decide the next action for `fake:ask-user` solely from trailing request parts."""
    ask_returns: list[ToolReturnPart] = []
    has_user_prompt = False
    for message in reversed(messages):
        if isinstance(message, ModelResponse):
            break
        for part in message.parts:
            if isinstance(part, ToolReturnPart) and part.tool_name == ASK_USER_TOOL:
                ask_returns.append(part)
            elif isinstance(part, UserPromptPart):
                has_user_prompt = True

    if ask_returns:
        if has_user_prompt:
            return TextStep(chunks=chunks(f"Continuing with your new message: {prompt}"))
        rendered = ", ".join(_render_tool_return(part.content) for part in reversed(ask_returns))
        return TextStep(chunks=chunks(f"Received your answers: {rendered}"))

    turn = count_user_prompts(messages)
    return ToolCallStep(
        tool_name=ASK_USER_TOOL,
        args={
            "questions": [
                {
                    "header": "Style",
                    "question": "Which visual style do you prefer?",
                    "options": [
                        {"label": "Minimal (Recommended)", "description": "Clean layout with high contrast"},
                        {"label": "Playful", "description": "Warm colors and rounded cards"},
                    ],
                    "multi_select": False,
                },
                {
                    "header": "Features",
                    "question": "Which starter features should be included?",
                    "options": [
                        {"label": "Search", "description": "Filter items by keyword"},
                        {"label": "Export CSV", "description": "Download records as CSV"},
                    ],
                    "multi_select": True,
                },
            ]
        },
        tool_call_id=f"fake-ask-user-{turn}",
    )


def _render_tool_return(content: object) -> str:
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False, sort_keys=True)


def wrote_file_this_run(messages: Sequence[ModelMessage]) -> bool:
    """本轮（最后一条用户消息之后）是否已经写过文件。

    只看最后一条用户消息之后的部分，而不是整段历史：上一轮留下的工具结果还在历史里，按整段
    历史判断会让第二轮直接跳过写文件。
    """
    for message in reversed(messages):
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, UserPromptPart):
                    # 倒着走到了本轮的用户消息，说明其后没有出现过写文件的结果。
                    return False
                if isinstance(part, ToolReturnPart) and part.tool_name == WRITE_FILE_TOOL:
                    return True
    return False


def count_user_prompts(messages: Sequence[ModelMessage]) -> int:
    """返回历史里用户消息的条数，也就是当前是第几轮。"""
    return sum(
        1
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, UserPromptPart)
    )


def last_user_prompt(messages: Sequence[ModelMessage]) -> str:
    """返回最后一条用户消息的文本，没有则返回空串。"""
    for message in reversed(messages):
        if not isinstance(message, ModelRequest):
            continue
        for part in reversed(message.parts):
            if isinstance(part, UserPromptPart):
                return render_user_content(part.content)
    return ""


def render_user_content(content: str | Sequence[UserContent]) -> str:
    """把多模态的用户输入渲染成一行可回显的摘要。

    图片只写类型和字节数：原样 str() 会把整张图的字节塞进回复和文件里。写出字节数也让测试能
    断言模型这一轮真的收到了图片，而不是一个附件引用或占位文字。
    """
    if isinstance(content, str):
        return content

    rendered: list[str] = []
    for item in content:
        if isinstance(item, str):
            rendered.append(item)
        elif isinstance(item, BinaryContent):
            rendered.append(f"[image {item.media_type} {len(item.data)} bytes]")
        else:
            rendered.append(str(item))

    return " ".join(rendered)


def chunks(text: str) -> tuple[str, ...]:
    """把一段文本切成多块，好让流式通路真的被走到。"""
    return tuple(_CHUNK_RE.findall(text)) or (text,)
