import fnmatch
import json
import os
import sys
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from pydantic import ValidationError
from pydantic_ai import Agent, DeferredToolRequests
from pydantic_ai.capabilities import LocalWorkspace
from pydantic_ai.messages import ModelMessage, ModelRequest, SystemPromptPart, ToolCallPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, DeltaToolCalls, FunctionModel
from pydantic_ai.models.openai import OpenAIChatModel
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
from pytest import MonkeyPatch

from app_spark_agent import settings
from app_spark_agent.agent import (
    _build_gateway_model,
    build_compaction,
    build_loop_detector,
    build_model,
    build_run_model,
    build_run_usage_limits,
    create_agent,
    file_read_key,
)
from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.app_arch.pyproject import WorkspacePyproject
from app_spark_agent.bkaidev.auth import BKAPI_AUTHORIZATION_HEADER, OPENAI_API_KEY_PLACEHOLDER
from app_spark_agent.control_plane import ControlPlaneClient
from app_spark_agent.workspace import DynamicEnvWorkspace
from tests.support.fake_models import text_model
from tests.support.file_tools import read_file_result


def test_create_agent_scopes_tools_to_workspace(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "MODEL_API_KEY", "not-used-by-this-test")
    monkeypatch.setattr(settings, "BK_AIDEV_ACCESS_TOKEN", None)
    monkeypatch.setattr(settings, "MODEL_BASE_URL", "")
    monkeypatch.setattr(settings, "MODEL_ID", "")

    agent = create_agent(tmp_path)

    assert isinstance(agent.model, OpenAIChatModel)
    assert agent.model.model_name == "deepseek-v4-flash"
    assert agent.model.provider is not None
    assert agent.model.provider.name == "deepseek"
    assert settings.MODEL == "deepseek:deepseek-v4-flash"

    capabilities = agent.root_capability.capabilities
    filesystem = next(item for item in capabilities if isinstance(item, FileSystem))
    shell = next(item for item in capabilities if isinstance(item, Shell))
    repo_contexts = [item for item in capabilities if isinstance(item, RepoContext)]

    workspace = next(item for item in capabilities if isinstance(item, LocalWorkspace))
    assert Path(workspace.working_dir) == tmp_path
    assert filesystem.root_dir is None
    # The harness's own key patterns are extended, not replaced. Which vendors that list names
    # is the harness's business and it does change, so the assertion is that this runtime adds
    # its prefix to the list rather than passing a list of its own -- doing the latter would
    # silently hand every provider key to the model's shell commands.
    assert set(LLM_API_KEY_ENV_PATTERNS) <= set(shell.denied_env_patterns)
    assert "APP_SPARK_AGENT_*" in shell.denied_env_patterns
    # Only the workspace is a repo. How to write the application is unconditional instruction
    # text, not a second RepoContext pointed at this package's install directory.
    assert len(repo_contexts) == 1
    assert tuple(repo_contexts[0].filenames) == ("AGENTS.md",)
    assert repo_contexts[0].nested_traversal is True
    ask_user = next(item for item in capabilities if isinstance(item, AskUser))
    assert ask_user.answerer is None
    assert agent.output_type == [str, DeferredToolRequests]
    assert any(isinstance(item, TieredCompaction) for item in capabilities)
    loop_detector = next(item for item in capabilities if isinstance(item, DetectLoops))
    assert loop_detector.action == "nudge"
    assert loop_detector.window == settings.LOOP_DETECT_WINDOW
    assert loop_detector.repeated_call_threshold == settings.LOOP_DETECT_REPEATED_CALL_THRESHOLD
    log_tool = function_tools(agent)["read_app_log"]
    assert log_tool.function_schema.json_schema["properties"] == {}


def test_extra_tools_reach_the_model_alongside_the_owned_ones(tmp_path: Path) -> None:
    """A caller's tools are registered without displacing the workspace-bound tools.

    Dropping launch_app would leave the model hunting for a tool the instructions name.
    """

    async def launch_app() -> str:
        """Stand-in carrying the real one's name and empty signature."""
        return "ok"

    agent = create_agent(tmp_path, extra_tools=[launch_app])

    tools = function_tools(agent)
    assert set(tools) == {
        "read_app_log",
        "init_project",
        "sync_platform_config",
        "provision_addon",
        "use_addon",
        "launch_app",
    }
    assert tools["launch_app"].function_schema.json_schema["properties"] == {}
    assert tools["sync_platform_config"].function_schema.json_schema["properties"] == {}
    for name in ("provision_addon", "use_addon"):
        function_schema = tools[name].function_schema
        schema = function_schema.json_schema
        assert set(schema["properties"]) == {"kind"}
        assert schema["required"] == ["kind"]
        assert function_schema.validator.validate_python({"kind": "mysql"})["kind"] is AddonKind.MYSQL
        with pytest.raises(ValidationError):
            function_schema.validator.validate_python({"kind": "unknown"})
    # The model only ever chooses the name; the template decides everything written.
    assert set(tools["init_project"].function_schema.json_schema["properties"]) == {"name"}


def function_tools(agent: Agent[None, Any]) -> dict[str, Any]:
    """Return the function tools registered on agent, keyed by name."""
    tools: dict[str, Any] = {}
    for toolset in agent.toolsets:
        registered = getattr(toolset, "tools", None)
        if isinstance(registered, dict):
            tools.update(registered)
    return tools


def denied(name: str, patterns: Sequence[str]) -> bool:
    """Whether a subprocess would inherit name, decided the way the harness decides it."""
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def shell_of(agent: Agent[None, Any]) -> Shell:
    return next(item for item in agent.root_capability.capabilities if isinstance(item, Shell))


@pytest.mark.parametrize(
    "name",
    [
        "APP_SPARK_AGENT_MODEL_API_KEY",
        "APP_SPARK_AGENT_BK_AIDEV_ACCESS_TOKEN",
        "APP_SPARK_AGENT_RUNTIME_TOKEN",
    ],
)
def test_a_credential_is_stripped_from_the_environment_a_subprocess_inherits(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    name: str,
) -> None:
    """The first layer of credential protection: the model's shell never sees the value.

    Asserted against `fnmatch`, the matcher the harness itself uses, rather than against the
    literal pattern list -- what matters is whether the name is excluded, not how it is spelled.
    """
    monkeypatch.setattr(settings, "MODEL_API_KEY", "not-used-by-this-test")

    patterns = shell_of(create_agent(tmp_path)).denied_env_patterns

    assert denied(name, patterns)


def test_the_shell_runs_uv_against_the_projects_index_not_the_agents_venv(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """`uv add` in the shell must resolve against the index the launch installs from.

    Otherwise the lock it writes names another registry, and the next launch treats it as stale.
    VIRTUAL_ENV is what the local provider's `uv run` leaves behind; it points at the Agent's own
    venv, which the project's uv must never be steered towards.
    """
    monkeypatch.setattr(settings, "MODEL_API_KEY", "not-used-by-this-test")
    monkeypatch.setattr(settings, "PACKAGE_INDEX_URL", "https://pypi.example.com/simple")
    monkeypatch.setenv("VIRTUAL_ENV", "/app/agent/.venv")

    shell = shell_of(create_agent(tmp_path))

    assert shell.env is not None
    assert shell.env["UV_DEFAULT_INDEX"] == "https://pypi.example.com/simple"
    assert not denied("UV_DEFAULT_INDEX", shell.denied_env_patterns)
    assert "VIRTUAL_ENV" not in shell.env


async def test_the_shell_lets_the_model_delete_files(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """The harness denies rm by default, which leaves the model unable to drop a file it wrote."""
    monkeypatch.setattr(settings, "MODEL_API_KEY", "not-used-by-this-test")
    (tmp_path / "stale.txt").write_text("unused")
    model = tool_sequence_model(("run_command", {"command": "rm stale.txt"}))

    await create_agent(tmp_path).run("clean up", model=model)

    assert not (tmp_path / "stale.txt").exists()


async def test_shell_uses_current_mysql_env_for_each_command(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Real Shell commands see only credentials declared by the current project version."""
    project = tmp_path / "pyproject.toml"
    project.write_text('[tool.app-spark]\ntemplate = "django"\n')
    monkeypatch.setenv("MYSQL_HOST", "inherited")
    monkeypatch.setenv("OPENAI_API_KEY", "not-for-shell")
    workspace = DynamicEnvWorkspace(tmp_path)
    responses = iter(
        [
            {"MYSQL_HOST": "first", "MYSQL_PASSWORD": "test-only", "APP_SPARK_AGENT_RUNTIME_TOKEN": "blocked"},
            {"GCS_MYSQL_HOST": "second"},
        ]
    )
    client = ControlPlaneClient(
        base_url="http://api.invalid/conversations/x/",
        token="test",
        transport=httpx2.MockTransport(lambda _: httpx2.Response(200, json={"env": next(responses)})),
    )
    agent = create_agent(workspace, control_plane=client)
    # Only record successful checks, never the connection details.
    empty = 'test -z "$MYSQL_HOST$MYSQL_PASSWORD$GCS_MYSQL_HOST"'
    connected = (
        'test "$MYSQL_HOST" = first && test -n "$MYSQL_PASSWORD" && '
        'test -z "$APP_SPARK_AGENT_RUNTIME_TOKEN$OPENAI_API_KEY"'
    )
    refreshed = 'test "$GCS_MYSQL_HOST" = second && test -z "$MYSQL_HOST$MYSQL_PASSWORD"'
    provision = tool_sequence_model(
        ("run_command", {"command": f"{empty} && echo empty >> checks"}),
        ("provision_addon", {"kind": "mysql"}),
        ("run_command", {"command": f"{empty} && echo cached >> checks"}),
    )
    connect = tool_sequence_model(
        ("use_addon", {"kind": "mysql"}),
        ("run_command", {"command": f"{connected} && echo connected >> checks"}),
        ("provision_addon", {"kind": "mysql"}),
        ("run_command", {"command": f"{refreshed} && echo refreshed >> checks"}),
    )
    try:
        await agent.run("provision only", model=provision)
        assert workspace.has_addon_env(AddonKind.MYSQL)
        assert not WorkspacePyproject(tmp_path).addons
        assert not (tmp_path / "app_desc.yaml").exists()

        await agent.run("connect and refresh", model=connect)
        assert WorkspacePyproject(tmp_path).addons == {"mysql"}
        assert "preRelease" in (tmp_path / "app_desc.yaml").read_text()

        declared = project.read_bytes()
        project.write_text('[tool.app-spark]\naddons = ["redis"]\n')
        switched = tool_sequence_model(("run_command", {"command": f"{empty} && echo switched >> checks"}))
        await agent.run("check another version", model=switched)
        assert workspace.has_addon_env(AddonKind.MYSQL)

        project.write_bytes(declared)
        restored = tool_sequence_model(("run_command", {"command": f"{refreshed} && echo restored >> checks"}))
        await agent.run("check restored version", model=restored)

        workspace.set_addon_env(AddonKind.MYSQL, {})
        cleared = tool_sequence_model(("run_command", {"command": f"{empty} && echo cleared >> checks"}))
        await agent.run("check cleared", model=cleared)
    finally:
        await client.aclose()

    assert (tmp_path / "checks").read_text().splitlines() == [
        "empty",
        "cached",
        "connected",
        "refreshed",
        "switched",
        "restored",
        "cleared",
    ]


async def test_use_addon_recovers_after_runtime_recycling_before_opt_in(tmp_path: Path) -> None:
    project = tmp_path / "pyproject.toml"
    project.write_text('[tool.app-spark]\ntemplate = "django"\n')
    requests: list[tuple[str, str]] = []

    def respond(request: httpx2.Request) -> httpx2.Response:
        requests.append((request.method, request.url.path))
        host = "original" if request.method == "POST" else "restored"
        return httpx2.Response(200, json={"kind": "mysql", "env": {"MYSQL_HOST": host, "MYSQL_PASSWORD": "test-only"}})

    client = ControlPlaneClient(
        base_url="http://api.invalid/c/", token="test", transport=httpx2.MockTransport(respond)
    )
    try:
        first = create_agent(tmp_path, control_plane=client)
        await first.run("provision", model=tool_sequence_model(("provision_addon", {"kind": "mysql"})))
        assert not WorkspacePyproject(tmp_path).addons

        # New agent, same project, no credentials in memory.
        second = create_agent(tmp_path, control_plane=client)
        connect = tool_sequence_model(
            ("run_command", {"command": 'test -z "$MYSQL_HOST$MYSQL_PASSWORD" && echo hidden >> checks'}),
            ("use_addon", {"kind": "mysql"}),
            (
                "run_command",
                {"command": 'test "$MYSQL_HOST" = restored && test -n "$MYSQL_PASSWORD" && echo ready >> checks'},
            ),
        )
        await second.run("connect", model=connect)
    finally:
        await client.aclose()

    assert requests == [("POST", "/c/addons/mysql/"), ("GET", "/c/addons/mysql/")]
    assert (tmp_path / "checks").read_text().splitlines() == ["hidden", "ready"]
    assert WorkspacePyproject(tmp_path).addons == {"mysql"}
    assert "preRelease" in (tmp_path / "app_desc.yaml").read_text()
    assert "test-only" not in project.read_text()


def tool_sequence_model(*calls: tuple[str, dict[str, str]]) -> FunctionModel:
    """Issue one tool call per model response so later calls see earlier results."""
    steps = iter(calls)

    async def stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str | DeltaToolCalls]:
        step = next(steps, None)
        if step is None:
            yield "done"
            return
        name, args = step
        yield {0: DeltaToolCall(name=name, json_args=json.dumps(args), tool_call_id=f"call-{len(messages)}")}

    return FunctionModel(stream_function=stream)


def test_the_shell_does_not_find_the_agents_python_on_path(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """A bare `python -c "import fastapi"` must not succeed on the Agent's packages.

    Otherwise the model takes a project that lacks a dependency for one that already runs.
    """
    monkeypatch.setattr(settings, "MODEL_API_KEY", "not-used-by-this-test")
    monkeypatch.setattr(sys, "prefix", "/app/.venv")
    monkeypatch.setattr(sys, "base_prefix", "/usr/local")
    monkeypatch.setenv("PATH", os.pathsep.join(("/app/.venv/bin", "/usr/local/bin")))

    shell = shell_of(create_agent(tmp_path))

    assert shell.env is not None
    assert shell.env["PATH"] == "/usr/local/bin"


def provider_key_of(model: Any) -> str:
    """Return the credential the built model's provider client will authenticate with."""
    assert isinstance(model, OpenAIChatModel)
    return cast(str, cast(Any, model.client).api_key)


def test_the_injected_contract_key_reaches_the_provider(monkeypatch: MonkeyPatch) -> None:
    """`APP_SPARK_AGENT_MODEL_API_KEY` alone must be enough to start the provider."""
    monkeypatch.setattr(settings, "MODEL_API_KEY", "injected-contract-key")
    monkeypatch.setattr(settings, "BK_AIDEV_ACCESS_TOKEN", None)
    monkeypatch.setattr(settings, "MODEL_BASE_URL", "")
    monkeypatch.setattr(settings, "MODEL_ID", "")

    assert provider_key_of(build_model()) == "injected-contract-key"


def test_the_settings_key_reaches_the_provider_when_it_is_not_in_the_environment(
    monkeypatch: MonkeyPatch,
) -> None:
    """A key that only exists in the settings must still authenticate the provider.

    The value never enters os.environ, so a provider left to read the environment
    itself would come up empty.
    """
    monkeypatch.setattr(settings, "MODEL_API_KEY", "key-only-in-settings")
    monkeypatch.setattr(settings, "BK_AIDEV_ACCESS_TOKEN", None)
    monkeypatch.setattr(settings, "MODEL_BASE_URL", "")
    monkeypatch.setattr(settings, "MODEL_ID", "")

    assert provider_key_of(build_model()) == "key-only-in-settings"


def test_gateway_model_uses_access_token_header_not_bearer(monkeypatch: MonkeyPatch) -> None:
    """bkaidev 过网关靠 X-Bkapi-Authorization；OpenAI api_key 只填占位 empty。"""
    monkeypatch.setattr(settings, "BK_AIDEV_ACCESS_TOKEN", "user-access-token")
    monkeypatch.setattr(settings, "BK_AIDEV_TENANT_ID", "tenant-alice")
    monkeypatch.setattr(settings, "MODEL_API_KEY", "must-not-become-bearer")
    monkeypatch.setattr(settings, "MODEL_BASE_URL", "https://bkaidev.test/prod/openapi/aidev/gateway/llm/v1")
    monkeypatch.setattr(settings, "MODEL_ID", "deepseek-v4-flash")

    model = build_model()
    client = cast(Any, model).client
    headers = {key.lower(): value for key, value in dict(client.default_headers).items()}

    assert isinstance(model, OpenAIChatModel)
    assert model.model_name == "deepseek-v4-flash"
    assert model.profile["supports_tools"] is True
    assert model.profile["supports_json_schema_output"] is True
    assert client.api_key == OPENAI_API_KEY_PLACEHOLDER
    assert headers[BKAPI_AUTHORIZATION_HEADER.lower()] == '{"access_token":"user-access-token"}'
    assert headers["x-bk-tenant-id"] == "tenant-alice"
    assert "authorization" not in headers
    assert "must-not-become-bearer" not in headers[BKAPI_AUTHORIZATION_HEADER.lower()]
    assert "bk_app_code" not in headers[BKAPI_AUTHORIZATION_HEADER.lower()]
    assert "bk_app_secret" not in headers[BKAPI_AUTHORIZATION_HEADER.lower()]


async def test_gateway_request_omits_bearer_authorization(monkeypatch: MonkeyPatch) -> None:
    """OpenAI SDK 自动加的 Bearer 要剥掉，用户票据和租户头要保留。"""
    monkeypatch.setattr(settings, "BK_AIDEV_ACCESS_TOKEN", "user-access-token")
    monkeypatch.setattr(settings, "MODEL_API_KEY", "must-not-become-bearer")
    captured: dict[str, str] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        captured.update({key.lower(): value for key, value in request.headers.items()})
        return httpx2.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "created": 1,
                "model": "deepseek-v4-flash",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    model = _build_gateway_model(
        "deepseek-v4-flash",
        "https://bkaidev.test/v1",
        "user-access-token",
        tenant_id="tenant-alice",
        profile=settings.openai_capability_profile(),
        transport=httpx2.MockTransport(handler),
    )
    await model.client.chat.completions.create(
        model="deepseek-v4-flash",
        messages=[{"role": "user", "content": "hi"}],
    )

    assert "authorization" not in captured
    assert captured[BKAPI_AUTHORIZATION_HEADER.lower()] == '{"access_token":"user-access-token"}'
    assert captured["x-bk-tenant-id"] == "tenant-alice"
    assert "must-not-become-bearer" not in captured[BKAPI_AUTHORIZATION_HEADER.lower()]


def test_incomplete_gateway_settings_do_not_infer_a_public_provider(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """BK_AIDEV 已注入但网关地址缺失时，不得回落到官网 DeepSeek。"""
    monkeypatch.setattr(settings, "BK_AIDEV_ACCESS_TOKEN", "user-access-token")
    monkeypatch.setattr(settings, "MODEL_API_KEY", None)
    monkeypatch.setattr(settings, "MODEL_BASE_URL", "")
    monkeypatch.setattr(settings, "MODEL_ID", "deepseek-v4-flash")

    model = build_model()
    agent = create_agent(tmp_path)

    assert isinstance(model, FunctionModel)
    assert model.model_name == "unready"
    assert isinstance(agent.model, FunctionModel)


def test_compaction_escalates_from_cheap_to_expensive() -> None:
    """The summarizing tier costs a model call, so it must be the last resort, not the first."""
    compaction = build_compaction(text_model(("ok",)))

    assert [type(tier) for tier in compaction.tiers] == [
        ClampOversizedMessages,
        DeduplicateFileReads,
        ClearToolResults,
        SummarizingCompaction,
    ]
    # An absolute budget rather than a fraction of the window; `settings.py` pins why that
    # number is what it is.
    assert compaction.target_tokens == settings.COMPACTION_TARGET_TOKENS


def test_summaries_are_written_by_the_default_model(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Left without a model the summarizing tier borrows the turn's, which a user can now pick."""
    set_gateway_settings(monkeypatch)

    agent = create_agent(tmp_path)

    compaction = next(item for item in agent.root_capability.capabilities if isinstance(item, TieredCompaction))
    summarizing = next(tier for tier in compaction.tiers if isinstance(tier, SummarizingCompaction))
    assert summarizing.model is agent.model


# hy3 不命中 pydantic-ai 的任何命名规则；后三个会被误判成能生成图片（名字含 4.1）、推理模型、
# system 改用 user 角色。
@pytest.mark.parametrize("name", ["hy3", "deepseek-v4.1-flash", "o3-mini", "o1-mini"])
def test_a_turns_model_shares_the_default_models_gateway_client(monkeypatch: MonkeyPatch, name: str) -> None:
    set_gateway_settings(monkeypatch)
    default = build_model()

    model = build_run_model(default, name)

    assert isinstance(default, OpenAIChatModel)
    assert isinstance(model, OpenAIChatModel)
    assert model.model_name == name
    # Same AsyncOpenAI, so the same base URL, user token and connection pool: nothing new per turn.
    assert model.client is default.client
    assert model.profile == default.profile
    assert model.profile["supports_tool_return_schema"] is True


def test_a_turn_naming_the_default_model_gets_the_default_model(monkeypatch: MonkeyPatch) -> None:
    set_gateway_settings(monkeypatch)
    default = build_model()

    assert build_run_model(default, "deepseek-v4-flash") is default


def test_only_a_gateway_model_can_be_swapped_by_name() -> None:
    with pytest.raises(TypeError):
        build_run_model(text_model(("ok",)), "hy3")


def set_gateway_settings(monkeypatch: MonkeyPatch) -> None:
    """Configure a complete gateway whose default model is deepseek-v4-flash."""
    monkeypatch.setattr(settings, "MODEL", "deepseek:deepseek-v4-flash")
    monkeypatch.setattr(settings, "BK_AIDEV_ACCESS_TOKEN", "user-access-token")
    monkeypatch.setattr(settings, "MODEL_API_KEY", None)
    monkeypatch.setattr(settings, "MODEL_BASE_URL", "https://bkaidev.test/v1")
    monkeypatch.setattr(settings, "MODEL_ID", "deepseek-v4-flash")


def test_file_read_key_matches_the_harness_read_tool() -> None:
    """A wrong tool name silently disables deduplication; a wrong path blanks live data."""
    # `get_toolset` is typed as the filtered wrapper, so reach the registry through `Any`.
    toolset = cast(Any, FileSystem().get_toolset())
    assert "read_file" in toolset.tools

    assert file_read_key(ToolCallPart(tool_name="read_file", args={"path": "a.py"})) == "a.py"
    assert file_read_key(ToolCallPart(tool_name="write_file", args={"path": "a.py"})) is None
    # `ClampOversizedMessages` replaces oversized arguments, leaving no path to key on.
    assert file_read_key(ToolCallPart(tool_name="read_file", args={"clamped": True})) is None


def test_file_tools_cannot_see_sibling_state_dir(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """File tools are rooted at workspace and cannot list or read sibling state."""
    workspace = tmp_path / "workspace"
    state_dir = tmp_path / "state"
    workspace.mkdir()
    state_dir.mkdir()
    (state_dir / "context.json").write_text('{"secret": true}')

    monkeypatch.setattr(settings, "MODEL_API_KEY", "not-used-by-this-test")
    agent = create_agent(workspace)

    workspace_names = {path.name for path in workspace.iterdir()}
    assert "context.json" not in workspace_names
    assert "state" not in workspace_names

    for outside in (f"../{state_dir.name}/context.json", str(state_dir / "context.json")):
        assert "outside" in read_file_result(agent, outside)


async def test_agent_instructions_switch_dynamically_for_restored_legacy_fastapi_workspace(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """The same Agent instance picks Django for empty workspaces and FastAPI after restoring legacy code."""
    monkeypatch.setattr(settings, "MODEL_API_KEY", "not-used-by-this-test")
    seen_instructions: list[str] = []

    async def capture(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
        seen_instructions.append(info.instructions or "")
        yield "ok"

    agent = create_agent(tmp_path)
    model = FunctionModel(stream_function=capture)

    await agent.run("turn 1", model=model)
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "old"\ndependencies = ["fastapi>=0.143.0"]\n')
    await agent.run("turn 2", model=model)

    assert "config.wsgi:application" in seen_instructions[0]
    assert "main:app" in seen_instructions[1]


def test_create_agent_rejects_file_workspace(tmp_path: Path) -> None:
    path = tmp_path / "file"
    path.write_text("content")

    try:
        create_agent(path)
    except NotADirectoryError as exc:
        assert str(path) in str(exc)
    else:
        raise AssertionError("create_agent should reject a file workspace")


def test_build_run_usage_limits_pairs_limit_and_warning(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "RUN_MAX_REQUESTS", 500)
    usage_limits, warning = build_run_usage_limits()

    assert usage_limits.request_limit == 500
    assert isinstance(warning, WarnNearLimits)
    assert warning.max_iterations == 500
    assert warning.warning_threshold == settings.RUN_LIMIT_WARNING_THRESHOLD
    assert warning.critical_remaining_iterations == settings.RUN_LIMIT_CRITICAL_REMAINING

    monkeypatch.setattr(settings, "RUN_MAX_REQUESTS", 0)
    unlimited, no_warning = build_run_usage_limits()

    assert unlimited.request_limit is None
    assert no_warning is None


async def test_loop_detector_nudges_without_failing_the_run(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Repeated identical tool results trigger a nudge SystemPromptPart instead of raising."""
    monkeypatch.setattr(settings, "MODEL_API_KEY", "not-used-by-this-test")
    model_saw_nudge = False
    step = 0

    async def stream(messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str | DeltaToolCalls]:
        nonlocal model_saw_nudge, step
        for message in messages:
            if not isinstance(message, ModelRequest):
                continue
            for part in message.parts:
                if (
                    isinstance(part, (SystemPromptPart, UserPromptPart))
                    and isinstance(part.content, str)
                    and "Your last 3 calls to `read_file`" in part.content
                ):
                    model_saw_nudge = True
        if step < 3:
            step += 1
            yield {0: DeltaToolCall(name="read_file", json_args='{"path": "missing.txt"}', tool_call_id=f"c-{step}")}
            return
        yield "changed approach"

    detector = build_loop_detector()
    assert detector.action == "nudge"
    result = await create_agent(tmp_path).run("check missing.txt", model=FunctionModel(stream_function=stream))

    persisted_nudges = [
        part
        for message in result.all_messages()
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, SystemPromptPart)
        and isinstance(part.metadata, dict)
        and part.metadata.get("origin") == "pydantic-ai-harness.detect_loops.nudge.v1"
    ]
    assert model_saw_nudge is True
    assert len(persisted_nudges) == 1
    assert result.output == "changed approach"


async def test_edit_file_can_recover_after_multiple_retries(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Two failed edit_file attempts must not abort the run on pydantic-ai's default retries=1."""
    monkeypatch.setattr(settings, "MODEL_API_KEY", "not-used-by-this-test")
    target = tmp_path / "app.py"
    target.write_text("value = 1\n")
    attempts = [
        {"path": "app.py", "old_text": "wrong-1", "new_text": "value = 2"},
        {"path": "app.py", "old_text": "wrong-2", "new_text": "value = 2"},
        {"path": "app.py", "old_text": "value = 1", "new_text": "value = 2"},
    ]
    step = 0

    async def stream(_messages: list[ModelMessage], _info: AgentInfo) -> AsyncIterator[str | DeltaToolCalls]:
        nonlocal step
        if step < len(attempts):
            payload = json.dumps(attempts[step])
            step += 1
            yield {0: DeltaToolCall(name="edit_file", json_args=payload, tool_call_id=f"edit-{step}")}
            return
        yield "updated"

    result = await create_agent(tmp_path).run("update app.py", model=FunctionModel(stream_function=stream))

    assert result.output == "updated"
    assert target.read_text() == "value = 2\n"
