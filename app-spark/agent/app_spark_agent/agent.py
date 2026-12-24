"""Construction of the workspace-scoped coding agent."""

import os
from collections.abc import AsyncIterator, Callable, Sequence
from pathlib import Path
from typing import Any, Protocol, cast

import httpx2
from openai import AsyncOpenAI, DefaultAsyncHttpxClient
from pydantic_ai import Agent, DeferredToolRequests, UsageLimits
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelMessage, ToolCallPart
from pydantic_ai.models import Model, infer_model
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.profiles import ModelProfile
from pydantic_ai.providers import Provider, infer_provider_class
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai_harness import (
    AskUser,
    ClampOversizedMessages,
    ClearToolResults,
    DeduplicateFileReads,
    DetectLoops,
    FileSystem,
    Shell,
    SummarizingCompaction,
    TieredCompaction,
    WarnNearLimits,
)
from pydantic_ai_harness.repo_context import RepoContext
from pydantic_ai_harness.shell import LLM_API_KEY_ENV_PATTERNS

from app_spark_agent import settings
from app_spark_agent.app_arch.stacks import resolve_workspace_stack
from app_spark_agent.app_supervisor.preview_addons import PreviewAddonEnv
from app_spark_agent.app_supervisor.project_env import uv_environ
from app_spark_agent.bkaidev.auth import (
    OPENAI_API_KEY_PLACEHOLDER,
    WithoutAuthorization,
    authorization_headers,
)
from app_spark_agent.control_plane import ControlPlaneClient
from app_spark_agent.fake_model import FAKE_MODEL_PREFIX, build_fake_model
from app_spark_agent.tools import (
    build_enable_mysql_tool,
    build_init_project_tool,
    build_read_app_log_tool,
    build_sync_platform_config_tool,
)
from app_spark_agent.workspace import DynamicEnvWorkspace

# pydantic-ai 默认每个工具只允许重试 1 次，编码 Agent 调 edit_file 出现两次匹配/参数失误就会整轮崩掉。
# 放宽工具重试预算（输出校验仍保持默认 1 次），死循环由 capabilities 里的 DetectLoops 负责兜底。
TOOL_RETRIES = 5


class ApiKeyProvider(Protocol):
    """A provider class that authenticates with a plain API key."""

    def __call__(self, *, api_key: str) -> Provider[Any]: ...


def build_model() -> Model:
    """Build the chat model the agent will call."""

    mode = settings.model_mode()

    # fake: 不发起网络请求。infer_model 只特殊处理 "test"，其它未知前缀会直接拒。
    if mode == settings.ModelMode.FAKE:
        return build_fake_model(settings.MODEL.removeprefix(FAKE_MODEL_PREFIX))

    # 网关三件套齐全。协议仍是 Chat Completions，鉴权换头，不用 MODEL_API_KEY。
    if mode == settings.ModelMode.GATEWAY:
        token = settings.gateway_access_token()
        assert token is not None
        return _build_gateway_model(
            settings.resolved_model_id(),
            settings.MODEL_BASE_URL.strip(),
            token,
            tenant_id=settings.BK_AIDEV_TENANT_ID,
            profile=settings.openai_capability_profile(),
        )

    # 只注入了 MODEL_API_KEY：按 MODEL 的 <provider>:<model> 走官网。
    if mode == settings.ModelMode.DIRECT:
        return _build_inferred_model()

    # 缺项不推断、也不发往公网；占位模型让进程能起来、/health 能答。
    return _build_unready_model()


def _build_gateway_model(
    model_id: str,
    base_url: str,
    access_token: str,
    *,
    tenant_id: str | None = None,
    profile: ModelProfile,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> OpenAIChatModel:
    """用 OpenAI 兼容客户端拨 bkaidev。

    api_key 只填占位 empty，过网关靠 X-Bkapi-Authorization。profile 必须由调用方
    传入（打开了 tools / JSON 输出的那份固定档），不能交给 pydantic-ai 按名字猜——
    保守推断会把工具调用静默关掉，进程看起来正常，模型却调不了工具。
    """
    client = AsyncOpenAI(
        base_url=base_url,
        api_key=OPENAI_API_KEY_PLACEHOLDER,
        default_headers=authorization_headers(access_token, tenant_id=tenant_id),
        http_client=DefaultAsyncHttpxClient(transport=WithoutAuthorization(transport)),
    )
    return OpenAIChatModel(
        model_id,
        provider=OpenAIProvider(openai_client=client),
        profile=_pin_profile(profile),
    )


def _pin_profile(profile: ModelProfile) -> Callable[[ModelProfile], ModelProfile]:
    """把固定能力档包成函数形式交给 pydantic-ai，让模型 ID 不再影响能力档。"""

    # OpenAIChatModel 的 profile= 有两种传法，效果不同。
    # 传 dict：只覆盖 dict 里有的键，pydantic-ai 按模型名推断出的其它键会留下来。
    # 这些规则是按 OpenAI 自家模型名写的，网关上的名字撞上就会误判：o3-mini 会被当成 OpenAI 的推理模型；
    # deepseek-v4.1-flash 因为名字里有 4.1，会被套上 gpt-4.1 的规则，当成能生成图片。
    # 传函数：用返回值整份替换推断结果。网关下的模型 ID 由用户选，所以要用函数形式把档钉死。
    def replace(_inferred: ModelProfile) -> ModelProfile:
        return profile

    return replace


async def _unready_stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str]:
    """未就绪占位：被调用说明门闩被绕过了。"""
    raise RuntimeError(
        "model is not ready: fake, MODEL_API_KEY alone, or BK_AIDEV_ACCESS_TOKEN with MODEL_BASE_URL and MODEL_ID"
    )
    yield ""


def _build_unready_model() -> FunctionModel:
    """让 create_agent 在未就绪时仍能构造，避免进程起不来、/health 答不上。"""
    return FunctionModel(stream_function=_unready_stream, model_name="unready")


def _build_inferred_model() -> Model:
    """<provider>:<model> 推断路径，单测和官网直连预留。"""

    def provider_factory(provider_name: str) -> Provider[Any]:
        provider_class = infer_provider_class(provider_name)
        if settings.MODEL_API_KEY is None:
            # No configured key: fall back to whatever variable the provider reads itself.
            return provider_class()

        return cast(ApiKeyProvider, provider_class)(api_key=settings.MODEL_API_KEY)

    return infer_model(settings.MODEL, provider_factory=provider_factory)


def build_run_model(default: Model | str | None, model_id: str) -> Model:
    """Build the model one turn asked for by ID, on the default model's gateway client."""

    # 只有网关模型能按 ID 换：调用方已经在 direct / fake 下拒掉了 modelId，走到这里还不是
    # OpenAIChatModel 说明门闩被绕过了。
    if not isinstance(default, OpenAIChatModel):
        raise TypeError(f"only a gateway model can be swapped by ID, got {type(default).__name__}")

    # 和默认模型同一个 ID 就是默认模型，不必再包一层。pydantic-ai 把 ID 存在 model_name 上。
    if model_id == default.model_name:
        return default

    # 复用默认模型的 AsyncOpenAI：基址、用户 token、HTTP 连接池都在它身上，每轮只多一个轻量的模型
    # 对象。不按 ID 缓存，ID 来自调用方，缓存会随它无限增长。
    return OpenAIChatModel(
        model_id,
        provider=OpenAIProvider(openai_client=default.client),
        profile=_pin_profile(settings.openai_capability_profile()),
    )


def file_read_key(call: ToolCallPart) -> str | None:
    """Return the path a file-read tool call refers to, or None for any other call.

    DeduplicateFileReads ships no default because a wrong guess would blank live data, so
    this maps the harness FileSystem read tool explicitly. Clamped arguments carry no
    path, which correctly reads as "not a file read" rather than as a read of nothing.
    """
    if call.tool_name != "read_file":
        return None
    path = call.args_as_dict().get("path")
    return path if isinstance(path, str) else None


def build_compaction(model: Model) -> TieredCompaction[object]:
    """Build the escalation used to keep a long conversation inside the context window.

    Tiers run cheap-to-expensive and stop as soon as the history fits the target, so the
    summarizing tier -- the only one that spends a model call -- is reached only when blanking
    and deduplicating cannot reclaim enough. Each tier's own trigger is ignored inside
    TieredCompaction, which drives them directly.

    :param model: The sandbox's default model, which writes every summary.
    :return: The tiered compaction capability the agent is built with.
    """
    return TieredCompaction[object](
        tiers=[
            ClampOversizedMessages[object](max_part_tokens=settings.COMPACTION_MAX_PART_TOKENS),
            DeduplicateFileReads[object](file_key=file_read_key),
            ClearToolResults[object](
                max_tokens=1,
                keep_pairs=settings.COMPACTION_KEEP_TOOL_RESULT_PAIRS,
            ),
            # 显式绑默认模型：不给的话它借用本轮模型，用户每选一个模型，总结就换一个模型写，
            # 选了贵模型连压缩一起变贵。
            SummarizingCompaction[object](
                model=model,
                max_messages=1,
                keep_messages=settings.COMPACTION_KEEP_MESSAGES,
                keep_user_messages=True,
            ),
        ],
        target_tokens=settings.COMPACTION_TARGET_TOKENS,
    )


def build_loop_detector() -> DetectLoops[object]:
    """Build the loop detector that nudges the model out of repetitive tool calls.

    Uses nudge rather than error so legitimate repeated commands (such as re-running a test suite
    while iterating on a fix) never abort a run or discard its context.

    :return: The DetectLoops capability the agent is built with.
    """
    return DetectLoops[object](
        window=settings.LOOP_DETECT_WINDOW,
        repeated_call_threshold=settings.LOOP_DETECT_REPEATED_CALL_THRESHOLD,
        action="nudge",
    )


def build_run_usage_limits() -> tuple[UsageLimits, WarnNearLimits[object] | None]:
    """Build paired per-run UsageLimits and WarnNearLimits from settings.run_request_limit().

    Constructing both together guarantees WarnNearLimits.max_iterations stays aligned with
    UsageLimits.request_limit and omits WarnNearLimits when the limit is disabled (0 -> None).

    :return: A (usage_limits, warn_near_limits) tuple for adapter.run_stream.
    """
    limit = settings.run_request_limit()
    usage_limits = UsageLimits(request_limit=limit)
    if limit is None:
        return usage_limits, None
    warning = WarnNearLimits[object](
        max_iterations=limit,
        warning_threshold=settings.RUN_LIMIT_WARNING_THRESHOLD,
        critical_remaining_iterations=settings.RUN_LIMIT_CRITICAL_REMAINING,
    )
    return usage_limits, warning


def create_agent(
    workspace: str | Path,
    *,
    state_dir: Path | None = None,
    extra_tools: Sequence[Any] = (),
    control_plane: ControlPlaneClient | None = None,
    preview_addon_env: PreviewAddonEnv | None = None,
) -> Agent[None, str | DeferredToolRequests]:
    """Create the coding agent scoped to workspace.

    The harness file tools bound paths to workspace and mark .git and common secret files
    read-only as guardrails, while Shell runs unrestricted commands with Runtime and provider
    credentials stripped from env. Neither capability is an operating-system sandbox: isolation
    comes from running this process inside a per-session sandbox container (direct host execution
    is for local development and tests only). The application log tool reads one path outside
    both workspace and state_dir.

    :param workspace: Existing directory the agent may inspect and modify.
    :param state_dir: Conversation state directory; the log tool must not point inside it.
    :param extra_tools: Further tools to register, already in the harness's form; a caller
        holding a tools.LaunchTool hands over its as_tool(). The instructions name launch_app
        unconditionally, so omitting it leaves the model hunting for a tool it was told to use.
        Workspace-bound read, init, platform configuration, and enable_mysql tools are added here.
    :param control_plane: Optional client used by enable_mysql to provision preview add-ons.
    :param preview_addon_env: Shared in-memory add-on credentials; created when omitted.
    :return: A configured Pydantic AI coding agent.
    :raises NotADirectoryError: If workspace is not an existing directory.
    """
    workspace_path = Path(workspace).expanduser().resolve(strict=True)
    if not workspace_path.is_dir():
        raise NotADirectoryError(f"Workspace is not a directory: {workspace_path}")

    resolved_state = state_dir.expanduser().resolve() if state_dir is not None else None
    addon_env = preview_addon_env if preview_addon_env is not None else PreviewAddonEnv()

    # 对话和压缩共用这一个实例，每轮换模型时 build_run_model 也从它身上取客户端。
    model = build_model()

    # read_app_log 要绑 workspace 和 state_dir 才拦得住越界读，那两个路径在这里解析。
    tools: list[Any] = [
        build_read_app_log_tool(workspace=workspace_path, state_dir=resolved_state),
        build_init_project_tool(workspace_path),
        build_sync_platform_config_tool(workspace_path),
        build_enable_mysql_tool(
            workspace_path,
            control_plane=control_plane,
            preview_addon_env=addon_env,
        ),
        *extra_tools,
    ]

    capabilities: list[AbstractCapability[object]] = [
        # 文件工具、shell、RepoContext 都经 ctx.workspace 访问，工作目录只能设在这里：它们自己的
        # cwd / workspace_dir 已被 harness 弃用并忽略，留着也不生效。FileSystem 的边界默认就是它。
        DynamicEnvWorkspace(workspace_path, env_provider=addon_env.as_dict),
        FileSystem(),
        Shell(
            # 静态环境交给 Shell 过滤，增强服务的连接信息由工作区在执行命令时补充。
            env=uv_environ(os.environ),
            # harness 默认按命令首词拦 rm、rmdir、dd、shutdown 等，模型正常删文件都会被拒；
            # 而首词黑名单 `/bin/rm` 或 `python -c` 就能绕过，本来也不构成安全边界。真正的隔离
            # 由容器沙箱负责（本机直跑仅限本地开发与测试），这里直接关掉整份默认黑名单。
            denied_commands=(),
            denied_env_patterns=(
                *LLM_API_KEY_ENV_PATTERNS,
                "APP_SPARK_AGENT_*",
            ),
        ),
        # 只有 workspace 这一个 repo。「怎么写应用」由下方的动态 instructions 回调按工作区技术栈
        # 注入，不再拿第二个 RepoContext 指向本包安装目录。
        RepoContext(
            filenames=("AGENTS.md",),
            nested_traversal=True,
        ),
        # answerer=None 让提问走 DeferredToolRequests 暂停本轮，而不是在进程内挂住 Future：
        # 沙箱可随时空闲回收，暂停后会话回到 idle，用户既可以点卡片回答，也可以直接发新消息。
        AskUser(answerer=None),
        # DetectLoops.for_run() 每轮会用 dataclasses.replace 返回干净实例，挂在 Agent 级不会跨 run 累积状态。
        build_loop_detector(),
        build_compaction(model),
    ]

    # 动态按 workspace 决定技术栈指令：Agent 在 Runtime 启动时构造，而历史项目的代码要到
    # POST /workspace/restore 才落盘。每轮动态解析，存量 FastAPI 项目才不会拿到 Django 指令。
    def resolve_instructions() -> str:
        return settings.build_instructions(resolve_workspace_stack(workspace_path))

    return Agent(
        model,
        instructions=resolve_instructions,
        capabilities=capabilities,
        tools=tools,
        output_type=[str, DeferredToolRequests],
        retries={"tools": TOOL_RETRIES, "output": 1},
    )
