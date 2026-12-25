"""The save state machine: what a turn commits, and what the push reports afterwards.

Runs against real ``git`` and a real bare remote, like the rest of ``tests/git``. The failure
cases are produced by breaking the remote rather than by stubbing git's output, because the
question these tests answer -- "which failures does the saver treat as worth retrying" -- is
only meaningful against the errors git actually emits.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock, call

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai_harness.ask_user import TOOL_NAME as ASK_USER_TOOL_NAME

from app_spark_agent.cap.ask_user.bypass import BYPASSED_BY_USER_MESSAGE
from app_spark_agent.control_plane import ControlPlaneClient
from app_spark_agent.fake_model import last_user_prompt
from app_spark_agent.git.errors import GitCommandError, GitError, GitPolicyError, GitTimeoutError
from app_spark_agent.git.policy import WorkspacePolicy
from app_spark_agent.git.runner import GitResult
from app_spark_agent.git.saver import (
    Checkpoint,
    CheckpointReporter,
    RestoreOutcome,
    SaveState,
    SaveStatus,
    WorkspaceSaver,
)
from app_spark_agent.git.workspace import GitWorkspace
from app_spark_agent.server.checkpoint_summary import (
    SummaryFailureReason,
    extract_turn_text,
    generate_summary_result,
)
from app_spark_agent.server.checkpoints import CheckpointPublisher, generate_summary
from app_spark_agent.state import ContextStore
from tests.git.conftest import clone_to, make_workspace, plain_git


@pytest.fixture
def saver(workspace: GitWorkspace) -> WorkspaceSaver:
    """A saver with no backoff, so a retry does not make the test wait for it."""
    return WorkspaceSaver(workspace, project_id="proj-1", retry_backoff_seconds=0.0)


async def wait_until(predicate: Callable[[], bool], *, timeout: float = 10.0) -> None:
    """Poll until ``predicate`` holds, so a test never races the background push task.

    Polling rather than an event, deliberately: the thing being waited on is the saver's public
    status, and a test that instead awaited some internal signal would stop checking the one
    surface the server and ``/health`` actually read.
    """
    async with asyncio.timeout(timeout):
        while not predicate():  # noqa: ASYNC110
            await asyncio.sleep(0.01)


async def wait_for_saved(saver: WorkspaceSaver, *, timeout: float = 10.0) -> SaveStatus:
    """Wait for the background task to get everything to the remote."""
    await wait_until(lambda: not saver.status.outstanding, timeout=timeout)
    return saver.status


async def commit_turn(
    saver: WorkspaceSaver,
    *,
    run_id: str,
    conversation_id: str = "conv-1",
    context_version: int = 1,
    completed: bool = True,
) -> str | None:
    """Commit a turn without every test having to name a context version it does not care about.

    The version only matters to the checkpoint, so the tests that are about commits and pushes
    take the default and the ones that are about checkpoints pass their own.
    """
    return await saver.commit_turn(
        run_id=run_id,
        conversation_id=conversation_id,
        context_version=context_version,
        completed=completed,
    )


class TestCommitTurn:
    async def test_a_turn_that_changed_files_is_committed_and_then_pushed(
        self, saver: WorkspaceSaver, workspace_dir: Path, bare_remote: Path, tmp_path: Path
    ) -> None:
        await saver.start()
        (workspace_dir / "app.py").write_text("print('hi')\n")

        sha = await commit_turn(saver, run_id="run-1", conversation_id="conv-1")

        assert sha is not None
        assert saver.status.local_sha == sha
        status = await wait_for_saved(saver)
        assert status.state is SaveState.SAVED
        assert status.pushed_sha == sha
        await saver.aclose()

        clone = clone_to(bare_remote, tmp_path / "clone")
        assert (clone / "app.py").read_text() == "print('hi')\n"

    async def test_a_turn_that_changed_nothing_records_no_commit(
        self, saver: WorkspaceSaver, workspace_dir: Path
    ) -> None:
        await saver.start()
        (workspace_dir / "app.py").write_text("first\n")
        first = await commit_turn(saver, run_id="run-1", conversation_id="conv-1")
        await wait_for_saved(saver)

        # A turn where the model only read files, or just answered a question.
        second = await commit_turn(saver, run_id="run-2", conversation_id="conv-1")

        assert second is None
        assert saver.status.local_sha == first
        assert saver.status.state is SaveState.SAVED
        await saver.aclose()

    async def test_the_commit_records_which_run_produced_it(self, saver: WorkspaceSaver, workspace_dir: Path) -> None:
        await saver.start()
        (workspace_dir / "app.py").write_text("hi\n")

        await commit_turn(saver, run_id="run-7", conversation_id="conv-3")

        message = plain_git("log", "-1", "--format=%B", cwd=workspace_dir)
        assert "App-Spark turn run-7" in message
        assert "Run-Id: run-7" in message
        assert "Conversation-Id: conv-3" in message
        assert "Project-Id: proj-1" in message
        assert "Turn-Status: completed" in message
        await saver.aclose()

    async def test_an_interrupted_turn_is_committed_and_says_so(
        self, saver: WorkspaceSaver, workspace_dir: Path
    ) -> None:
        # A client that hung up mid-turn: the work is worth keeping, but a later reader must not
        # mistake it for the output of a turn that ran to its end.
        await saver.start()
        (workspace_dir / "half.py").write_text("def f(\n")

        sha = await commit_turn(saver, run_id="run-9", conversation_id="conv-1", completed=False)

        assert sha is not None
        message = plain_git("log", "-1", "--format=%B", cwd=workspace_dir)
        assert "(interrupted)" in message
        assert "Turn-Status: interrupted" in message
        await saver.aclose()

    async def test_cancelling_during_commit_still_registers_the_new_commit(
        self,
        saver: WorkspaceSaver,
        workspace_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        saver.workspace.ensure_ready()
        (workspace_dir / "app.py").write_text("work worth preserving\n")
        started = threading.Event()
        release = threading.Event()
        original_commit = saver.workspace.commit

        def slow_commit(message: str, **kwargs) -> str | None:
            started.set()
            assert release.wait(timeout=10)
            return original_commit(message, **kwargs)

        monkeypatch.setattr(saver.workspace, "commit", slow_commit)
        committing = asyncio.create_task(commit_turn(saver, run_id="run-1", conversation_id="conv-1"))
        assert await asyncio.to_thread(started.wait, 10)

        committing.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await committing

        assert saver.status.local_sha == saver.workspace.head()
        assert saver.status.outstanding

    async def test_an_interrupted_turn_is_reported_as_interrupted(
        self, saver: WorkspaceSaver, workspace_dir: Path, bare_remote: Path
    ) -> None:
        reported: list[Checkpoint] = []
        saver.bind_reporter(_collect(reported))
        await saver.start()
        (workspace_dir / "half.py").write_text("def unfinished(\n")

        sha = await commit_turn(
            saver,
            run_id="run-interrupted",
            conversation_id="conv-1",
            completed=False,
        )
        await wait_for_saved(saver)

        assert sha is not None
        assert len(reported) == 1
        assert reported[0].commit == sha
        assert reported[0].completed is False
        assert re.fullmatch(r"v\d{8}-\d{6}-\d{3}", reported[0].tag)
        pinned = plain_git("rev-parse", f"refs/tags/{reported[0].tag}", cwd=bare_remote)
        assert pinned.strip() == sha
        await saver.aclose()

    async def test_consecutive_turns_each_produce_a_commit(
        self, saver: WorkspaceSaver, workspace_dir: Path, bare_remote: Path, tmp_path: Path
    ) -> None:
        await saver.start()
        (workspace_dir / "app.py").write_text("one\n")
        await commit_turn(saver, run_id="run-1", conversation_id="conv-1")
        (workspace_dir / "app.py").write_text("two\n")
        await commit_turn(saver, run_id="run-2", conversation_id="conv-1")
        await wait_for_saved(saver)
        await saver.aclose()

        clone = clone_to(bare_remote, tmp_path / "clone")
        assert (clone / "app.py").read_text() == "two\n"
        assert plain_git("rev-list", "--count", "HEAD", cwd=clone).strip() == "2"


class TestUnsavedReporting:
    async def test_an_unreachable_remote_reports_pending_and_saves_once_it_comes_back(
        self, workspace_dir: Path, bare_remote: Path, tmp_path: Path
    ) -> None:
        # The plan's acceptance case: with the network down the turn still completes and the
        # Runtime says the work is unsaved; the save lands on its own once the remote returns.
        saver = WorkspaceSaver(make_workspace(workspace_dir, bare_remote), retry_backoff_seconds=0.01)
        await saver.start()
        moved = _take_remote_offline(bare_remote)
        (workspace_dir / "app.py").write_text("offline\n")

        sha = await commit_turn(saver, run_id="run-1", conversation_id="conv-1")

        assert sha is not None
        await wait_until(lambda: saver.status.push_failures > 0)
        assert saver.status.outstanding
        assert saver.status.state is SaveState.FAILED
        # Retriable: nothing about this failure says the work can never be saved.
        assert saver.status.retriable

        moved.rename(bare_remote)

        status = await wait_for_saved(saver)
        assert status.state is SaveState.SAVED
        assert status.push_failures == 0
        await saver.aclose()

        clone = clone_to(bare_remote, tmp_path / "clone")
        assert (clone / "app.py").read_text() == "offline\n"

    async def test_the_unsaved_age_tracks_the_oldest_commit_not_the_newest(
        self, workspace_dir: Path, bare_remote: Path
    ) -> None:
        saver = WorkspaceSaver(make_workspace(workspace_dir, bare_remote), retry_backoff_seconds=60.0)
        await saver.start()
        moved = _take_remote_offline(bare_remote)
        (workspace_dir / "a.py").write_text("one\n")
        await commit_turn(saver, run_id="run-1", conversation_id="conv-1")
        first_since = saver.status.unsaved_since

        (workspace_dir / "b.py").write_text("two\n")
        await commit_turn(saver, run_id="run-2", conversation_id="conv-1")

        assert saver.status.unsaved_since == first_since
        await saver.aclose()
        moved.rename(bare_remote)

    async def test_a_diverged_remote_is_reported_as_needing_attention(
        self, saver: WorkspaceSaver, workspace_dir: Path, bare_remote: Path, tmp_path: Path
    ) -> None:
        # Retrying cannot get past this, and a saver that spun on it would bury the one signal
        # saying a human has to look.
        await saver.start()
        (workspace_dir / "app.py").write_text("mine\n")
        await commit_turn(saver, run_id="run-1", conversation_id="conv-1")
        await wait_for_saved(saver)

        other = clone_to(bare_remote, tmp_path / "other")
        (other / "theirs.py").write_text("theirs\n")
        plain_git("add", "-A", cwd=other)
        plain_git("commit", "-m", "another writer", cwd=other)
        plain_git("push", "origin", "HEAD:main", cwd=other)

        (workspace_dir / "app.py").write_text("mine again\n")
        await commit_turn(saver, run_id="run-2", conversation_id="conv-1")
        await wait_until(lambda: saver.status.state is SaveState.FAILED)

        assert not saver.status.retriable
        assert saver.status.outstanding
        assert saver.status.as_payload()["needs_attention"] is True
        await saver.aclose()

    async def test_a_file_over_the_size_ceiling_fails_the_commit_loudly(
        self, workspace_dir: Path, bare_remote: Path
    ) -> None:
        workspace = make_workspace(workspace_dir, bare_remote)
        workspace = GitWorkspace(
            path=workspace_dir,
            runner=workspace.runner,
            policy=WorkspacePolicy(max_file_bytes=64),
        )
        saver = WorkspaceSaver(workspace, retry_backoff_seconds=0.0)
        await saver.start()
        (workspace_dir / "huge.bin").write_bytes(b"x" * 128)

        sha = await commit_turn(saver, run_id="run-1", conversation_id="conv-1")

        assert sha is None
        assert saver.status.state is SaveState.FAILED
        # Names the offending path, so the message is actionable without opening a shell.
        assert "huge.bin" in saver.status.detail
        assert saver.status.outstanding
        assert saver.status.uncommitted
        assert not saver.status.retriable
        assert saver.status.as_payload()["needs_attention"] is True
        await saver.aclose()


class TestStartup:
    async def test_a_reopened_workspace_pushes_what_the_previous_runtime_left_behind(
        self, workspace_dir: Path, bare_remote: Path, tmp_path: Path
    ) -> None:
        # A Runtime killed between the barrier's commit and the background push. The commit is
        # durable on disk; the next incarnation is what gets it to the remote.
        first = WorkspaceSaver(make_workspace(workspace_dir, bare_remote), retry_backoff_seconds=60.0)
        await first.start()
        moved = _take_remote_offline(bare_remote)
        (workspace_dir / "app.py").write_text("unpushed\n")
        sha = await commit_turn(first, run_id="run-1", conversation_id="conv-1")
        # aclose() cancels the background task but not the git push already handed to a
        # worker thread. Wait until that attempt has failed against the missing remote
        # before putting the directory back, or the abandoned push and the next Runtime
        # create refs/heads/main at the same time.
        async with asyncio.timeout(10):
            while first.status.push_failures == 0:  # noqa: ASYNC110
                await asyncio.sleep(0.01)
        await first.aclose()
        moved.rename(bare_remote)

        reopened = WorkspaceSaver(make_workspace(workspace_dir, bare_remote), retry_backoff_seconds=0.0)
        await reopened.start()

        assert reopened.status.local_sha == sha
        status = await wait_for_saved(reopened)
        assert status.pushed_sha == sha
        await reopened.aclose()

        clone = clone_to(bare_remote, tmp_path / "clone")
        assert (clone / "app.py").read_text() == "unpushed\n"

    async def test_an_unreachable_remote_at_startup_is_reported_rather_than_raised(
        self, workspace_dir: Path, bare_remote: Path
    ) -> None:
        # Refusing to start would leave the user with no way of being told what went wrong.
        moved = _take_remote_offline(bare_remote)
        saver = WorkspaceSaver(make_workspace(workspace_dir, bare_remote), retry_backoff_seconds=60.0)

        await saver.start()

        assert saver.status.state is SaveState.FAILED
        assert saver.status.detail
        await saver.aclose()
        moved.rename(bare_remote)


class TestPolicyReporting:
    def test_the_policy_error_carries_the_offending_paths(self, workspace_dir: Path, bare_remote: Path) -> None:
        base = make_workspace(workspace_dir, bare_remote)
        workspace = GitWorkspace(path=workspace_dir, runner=base.runner, policy=WorkspacePolicy(max_file_bytes=64))
        workspace.ensure_ready()
        (workspace_dir / "huge.bin").write_bytes(b"x" * 128)

        with pytest.raises(GitPolicyError) as excinfo:
            workspace.commit("nope")

        assert excinfo.value.paths == ("huge.bin",)


class TestCheckpointReporting:
    """What a saved turn tells the control plane, and when it is allowed to call itself saved."""

    async def test_summaries_follow_their_commits_without_holding_up_the_next_turn(
        self, saver: WorkspaceSaver, workspace: GitWorkspace, bare_remote: Path, tmp_path: Path
    ) -> None:
        # 第一轮摘要故意不返回。保存和第二轮摘要都应先完成，且两份说明仍写回各自的 commit。
        release_first = asyncio.Event()
        context = ContextStore(tmp_path / "context.json")
        first_prompt = "麻烦帮我加宽提交按钮，谢谢"
        second_prompt = "新增预览入口"

        async def summarize(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            # 摘要请求只能包含对应轮次的用户输入，不能混入历史消息或仓库内容。
            payload = json.loads(last_user_prompt(messages))
            if payload == {"user_message": first_prompt}:
                await release_first.wait()
                return ModelResponse(parts=[TextPart("fix(button): 加宽提交按钮")])

            assert payload == {"user_message": second_prompt}
            return ModelResponse(parts=[TextPart("feat(preview): 新增预览入口")])

        control = AsyncMock(spec=ControlPlaneClient)
        publisher = CheckpointPublisher(control, workspace, context, FunctionModel(summarize))
        saver.bind_reporter(publisher.report)
        workspace.ensure_ready()

        history = [ModelRequest(parts=[UserPromptPart(first_prompt)], run_id="first")]
        await context.commit(history, conversation_id="conv-1")
        (workspace.path / "button.css").write_text("button {width: 200px;}\n")
        first = await commit_turn(saver, run_id="first")
        assert first is not None
        # 摘要还卡着时，推送和检查点登记必须已经结束。
        assert await asyncio.wait_for(saver.push_now(), 5)
        assert not saver.status.outstanding

        history.append(ModelRequest(parts=[UserPromptPart(second_prompt)], run_id="second"))
        await context.commit(history, conversation_id="conv-1")
        (workspace.path / "preview.py").write_text("show_preview()\n")
        second = await commit_turn(saver, run_id="second", context_version=2)
        assert second is not None
        assert await saver.push_now()

        def get_note(commit: str) -> str:
            return plain_git("notes", "show", commit, cwd=bare_remote).strip()

        # 后一轮先写出 notes，再放行第一轮。
        await wait_until(lambda: workspace.runner.run("notes", "show", second, cwd=bare_remote, check=False).ok)
        release_first.set()
        await wait_until(lambda: workspace.runner.run("notes", "show", first, cwd=bare_remote, check=False).ok)
        await publisher.aclose()

        assert control.put_checkpoint_summary.await_args_list == [
            call(second, "feat(preview): 新增预览入口"),
            call(first, "fix(button): 加宽提交按钮"),
        ]
        assert get_note(first) == "fix(button): 加宽提交按钮"
        assert get_note(second) == "feat(preview): 新增预览入口"
        # 写 notes 不能移动分支。
        assert plain_git("rev-parse", "HEAD", cwd=bare_remote).strip() == second

    @pytest.mark.parametrize(
        ("prompt_run", "context_commits", "model_behavior", "expected_reason", "expected_attempts"),
        [
            pytest.param("old", 1, "unused", "missing_turn_text", 0, id="missing-prompt"),
            pytest.param("current", 2, "unused", "context_mismatch", 0, id="context-mismatch"),
            pytest.param("current", 1, "bad_model", "model_error", 0, id="unexpected-error"),
            pytest.param("current", 1, "none", "model_returned_none", 1, id="model-none"),
            pytest.param("current", 1, "too_long", "too_long", 3, id="too-long-exhausted"),
            pytest.param("current", 1, "timeout", "timeout", 3, id="timeout-exhausted"),
            pytest.param("current", 1, "mixed", "too_long", 3, id="shared-retry-limit"),
        ],
    )
    async def test_summary_failures_report_none_and_log_reason(
        self,
        workspace: GitWorkspace,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
        *,
        prompt_run: str,
        context_commits: int,
        model_behavior: str,
        expected_reason: str,
        expected_attempts: int,
    ) -> None:
        control = AsyncMock(spec=ControlPlaneClient)
        context = ContextStore(tmp_path / "context.json")
        secret_prompt = "加宽登录页提交按钮不要动其他区域"
        await context.commit(
            [ModelRequest(parts=[UserPromptPart(secret_prompt)], run_id=prompt_run)],
            conversation_id="conv",
        )
        if context_commits == 2:
            await context.commit(
                [ModelRequest(parts=[UserPromptPart("改颜色")], run_id="next")], conversation_id="conv"
            )

        calls = 0

        def respond(_: list[ModelMessage], __: AgentInfo) -> ModelResponse:
            nonlocal calls
            calls += 1
            if model_behavior == "timeout":
                raise TimeoutError

            # 第一次和第三次输出超长，中间一次网关报错，不能再发第四次。
            if model_behavior == "mixed" and calls == 2:
                raise RuntimeError("gateway 502")

            text = "NONE" if model_behavior == "none" else "feat(button): " + "长" * 120
            return ModelResponse(parts=[TextPart(content=text)])

        model: FunctionModel | str = "invalid:model" if model_behavior == "bad_model" else FunctionModel(respond)
        publisher = CheckpointPublisher(control, workspace, context, model)
        checkpoint = Checkpoint("current", "conv", "a" * 40, "v1", 1, True)

        # 中断轮次不生成摘要；完整轮次按失败类型控制重试次数，最终回写 None 并打原因日志，不记录用户原文。
        with caplog.at_level(logging.WARNING, logger="app_spark_agent.server.checkpoints"):
            await publisher.report(Checkpoint("stop", "conv", "b" * 40, "v2", 2, False))
            await publisher.report(checkpoint)
            await wait_until(lambda: control.put_checkpoint_summary.await_count > 0)
            await publisher.aclose()

        assert calls == expected_attempts
        control.put_checkpoint_summary.assert_awaited_once_with(checkpoint.commit, None)
        assert control.put_checkpoint.await_count == 2
        assert any(
            checkpoint.commit in record.getMessage()
            and f"reason={expected_reason}" in record.getMessage()
            and f"attempts={expected_attempts}" in record.getMessage()
            and secret_prompt not in record.getMessage()
            for record in caplog.records
        )

    @pytest.mark.parametrize(
        ("failures", "expected_hint"),
        [
            pytest.param(["请加宽按钮"], "格式", id="invalid-format"),
            pytest.param(["feat(button): " + "长" * 120], "120", id="too-long"),
            pytest.param(["  "], "为空", id="empty-output"),
            pytest.param(["fix: 加宽\t按钮", TimeoutError()], "非法字符", id="retry-during-correction"),
            pytest.param(
                [RuntimeError("gateway 502 secret-body"), RuntimeError("gateway 502 secret-body")],
                None,
                id="transient-error",
            ),
        ],
    )
    async def test_summary_retries_and_recovers(
        self,
        caplog: pytest.LogCaptureFixture,
        failures: list[str | Exception],
        expected_hint: str | None,
    ) -> None:
        seen_messages: list[list[ModelMessage]] = []

        def respond(messages: list[ModelMessage], _: AgentInfo) -> ModelResponse:
            seen_messages.append(messages)
            step = len(seen_messages) - 1
            if step < len(failures):
                item = failures[step]
                if isinstance(item, Exception):
                    raise item

                return ModelResponse(parts=[TextPart(content=item)])

            return ModelResponse(parts=[TextPart(content="style(button): 加宽提交按钮")])

        with caplog.at_level(logging.WARNING, logger="app_spark_agent.server.checkpoint_summary"):
            result = await generate_summary_result(FunctionModel(respond), "请加宽提交按钮")

        assert result.summary == "style(button): 加宽提交按钮"
        assert result.attempts == len(seen_messages) == len(failures) + 1
        if expected_hint is not None:
            # 纠错请求超时后仍要保留上一版输出和修正提示。
            assert len(seen_messages[-1]) == 3
            assert expected_hint in last_user_prompt(seen_messages[-1])
        else:
            # 重试日志只记异常类型，不把异常正文里的请求内容或凭据写进日志。
            assert any("error=RuntimeError" in record.getMessage() for record in caplog.records)
            assert all(
                "secret-body" not in record.getMessage() and record.exc_info is None for record in caplog.records
            )

    async def test_summary_total_timeout_preserves_last_output_length(self) -> None:
        too_long = "feat(button): " + "长" * 120
        calls = 0

        async def respond(_: list[ModelMessage], __: AgentInfo) -> ModelResponse:
            nonlocal calls
            calls += 1
            if calls == 1:
                return ModelResponse(parts=[TextPart(content=too_long)])

            await asyncio.sleep(1)
            return ModelResponse(parts=[TextPart(content="style(button): 加宽提交按钮")])

        result = await generate_summary_result(FunctionModel(respond), "请加宽提交按钮", timeout_seconds=0.05)
        assert result.summary is None
        assert result.failure_reason == SummaryFailureReason.TIMEOUT
        assert result.attempts == 2
        assert result.output_length == len(too_long)

    async def test_ask_user_resume_combines_original_prompt_and_answers(self, tmp_path: Path) -> None:
        context = ContextStore(tmp_path / "context.json")
        ask_call = ToolCallPart(tool_name=ASK_USER_TOOL_NAME, args={"questions": []}, tool_call_id="call-ask-1")
        messages: list[ModelMessage] = [
            ModelRequest(parts=[UserPromptPart("Hello, World 做成动态效果")], run_id="ask-run"),
            ModelResponse(parts=[ask_call], run_id="ask-run"),
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name=ASK_USER_TOOL_NAME,
                        tool_call_id="call-ask-1",
                        content={"动画效果": ["渐变流光"], "背景联动": ["背景不动"]},
                    )
                ],
                run_id="resume-run",
            ),
        ]
        await context.commit(messages, conversation_id="conv")

        text, reason = extract_turn_text(context.context, Checkpoint("resume-run", "conv", "a" * 40, "v1", 1, True))
        assert reason is None
        assert text == "Hello, World 做成动态效果\n\n动画效果: 渐变流光\n背景联动: 背景不动"

        # 用户直接发新消息跳过追问时，只取新消息，不混入旧问题。
        bypass_messages: list[ModelMessage] = [
            *messages[:2],
            ModelRequest(
                parts=[
                    ToolReturnPart(
                        tool_name=ASK_USER_TOOL_NAME,
                        tool_call_id="call-ask-1",
                        content=BYPASSED_BY_USER_MESSAGE,
                    ),
                    UserPromptPart("算了，改成静态蓝字"),
                ],
                run_id="bypass-run",
            ),
        ]
        await context.commit(bypass_messages, conversation_id="conv")
        text, reason = extract_turn_text(context.context, Checkpoint("bypass-run", "conv", "b" * 40, "v2", 2, True))
        assert (text, reason) == ("算了，改成静态蓝字", None)

    @pytest.mark.parametrize(
        "output",
        [
            "请加宽按钮",
            "(button): 加宽按钮",
            "fix(): 加宽按钮",
            "update: 加宽按钮",
            "fix(button): ...",
            "fix(button): 加宽提交按钮\n缺少空行",
            "feat(button): " + "长" * 120,
            "NONE",
        ],
    )
    async def test_unusable_summaries_are_not_published(self, output: str) -> None:
        assert await generate_summary(TestModel(custom_output_text=output), "请加宽按钮") is None

    @pytest.mark.parametrize(
        ("prompt", "output"),
        [
            ("帮我修一下偶尔闪退的问题", "fix: 修复偶发闪退"),
            ("Please fix occasional crashes", "fix: Prevent intermittent crashes"),
            ("请优化 dashboard 的 loading 效果", "style(dashboard): 优化加载效果"),
            ("Widen the submit button on desktop only", "style(button): Widen submit button\n\n- Keep mobile width"),
            ("请加宽提交按钮，手机上不要改", "style(button): 加宽提交按钮\n\n- 保持移动端宽度不变"),
        ],
    )
    async def test_summary_allows_optional_scope_and_body(self, prompt: str, output: str) -> None:
        assert await generate_summary(TestModel(custom_output_text=output), prompt) == output

    async def test_each_turn_gets_a_millisecond_timestamp_tag(
        self, saver: WorkspaceSaver, workspace: GitWorkspace, bare_remote: Path
    ) -> None:
        workspace.ensure_ready()
        reported: list[Checkpoint] = []
        saver.bind_reporter(_collect(reported))
        (workspace.path / "app.py").write_text("first\n")
        first = await commit_turn(saver, run_id="run-1")
        assert await saver.push_now()
        (workspace.path / "app.py").write_text("second\n")
        second = await commit_turn(saver, run_id="run-2", context_version=2)
        assert second is not None
        assert await saver.push_now()

        assert [point.commit for point in reported] == [first, second]
        assert reported[0].tag != reported[1].tag
        for point in reported:
            assert re.fullmatch(r"v\d{8}-\d{6}-\d{3}", point.tag)
            assert plain_git("rev-parse", f"refs/tags/{point.tag}", cwd=bare_remote).strip() == point.commit

        assert workspace.tag_checkpoint(second) == reported[1].tag
        assert plain_git("rev-list", "--count", "HEAD", cwd=bare_remote).strip() == "2"

    def test_a_lost_acknowledgement_reuses_the_remote_tag(
        self, workspace: GitWorkspace, bare_remote: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        workspace.ensure_ready()
        (workspace.path / "app.py").write_text("first\n")
        workspace.commit("first")
        commit = workspace.push()
        run = workspace.runner.run
        attempts: list[str] = []

        def push_with_failures(*args: str, **kwargs) -> GitResult:
            if args[0] != "push" or ":refs/tags/" not in args[-1]:
                return run(*args, **kwargs)

            attempts.append(args[-1].split(":refs/tags/")[1])
            # 首次推送没有到达远端，网络故障应原样失败，留给下次重试。
            if len(attempts) == 1:
                raise GitCommandError("push failed")

            # 第二次推送已成功，只是回执丢失，应根据远端标签确认结果。
            run(*args, **kwargs)
            raise GitTimeoutError("lost acknowledgement")

        monkeypatch.setattr(workspace.runner, "run", push_with_failures)
        with pytest.raises(GitCommandError, match="push failed"):
            workspace.tag_checkpoint(commit)

        tag = workspace.tag_checkpoint(commit)
        assert attempts[-1] == tag
        assert workspace.tag_checkpoint(commit) == tag
        assert plain_git("tag", "--points-at", commit, cwd=bare_remote).split() == [tag]

    async def test_a_turn_is_not_saved_until_its_checkpoint_has_been_taken(
        self, saver: WorkspaceSaver, workspace_dir: Path
    ) -> None:
        """ "Saved" has to mean restorable, not merely durable.

        A reporter that keeps failing leaves the files safely on the remote and the checkpoint
        nowhere, and resuming from a commit nothing recorded is not something anyone can do. So
        the turn stays outstanding, which is what the pre-run gate reads.
        """
        attempts = 0

        async def refuse(_: Checkpoint) -> None:
            nonlocal attempts
            attempts += 1
            raise RuntimeError("the control plane is not answering")

        saver.bind_reporter(refuse)
        await saver.start()
        (workspace_dir / "app.py").write_text("print('hi')\n")

        await commit_turn(saver, run_id="run-1")
        await wait_until(lambda: attempts >= 2)

        assert saver.status.outstanding
        assert saver.status.pushed_sha == saver.status.local_sha
        await saver.aclose()

    async def test_a_retried_report_carries_the_same_commit_rather_than_a_new_one(
        self, saver: WorkspaceSaver, workspace_dir: Path
    ) -> None:
        """The work is already on the remote; committing again would only duplicate the tree."""
        seen: list[Checkpoint] = []

        async def refuse_once(checkpoint: Checkpoint) -> None:
            seen.append(checkpoint)
            if len(seen) == 1:
                raise RuntimeError("lost the acknowledgement")

        saver.bind_reporter(refuse_once)
        await saver.start()
        (workspace_dir / "app.py").write_text("print('hi')\n")

        await commit_turn(saver, run_id="run-1")
        await wait_for_saved(saver)

        assert len(seen) == 2
        assert seen[0] == seen[1]
        await saver.aclose()


class TestRestore:
    """Putting a workspace back, and the two cases where putting it back would be wrong."""

    async def test_a_workspace_behind_its_checkpoint_is_moved_forward(
        self, saver: WorkspaceSaver, workspace_dir: Path
    ) -> None:
        """The case the restore exists for: files that do not go as far as the conversation.

        Reproduced by walking the working tree back, which is what a recycled sandbox holding an
        older snapshot of the same repository looks like from here.
        """
        await saver.start()
        (workspace_dir / "app.py").write_text("first\n")
        first = await commit_turn(saver, run_id="run-1")
        await wait_for_saved(saver)
        (workspace_dir / "app.py").write_text("second\n")
        second = await commit_turn(saver, run_id="run-2")
        await wait_for_saved(saver)
        await saver.aclose()
        plain_git("reset", "--hard", str(first), cwd=workspace_dir)

        assert second is not None
        outcome = await saver.restore_to(second)

        assert outcome is RestoreOutcome.RESTORED
        assert (workspace_dir / "app.py").read_text() == "second\n"

    async def test_a_workspace_already_at_the_checkpoint_is_left_alone(
        self, saver: WorkspaceSaver, workspace_dir: Path
    ) -> None:
        await saver.start()
        (workspace_dir / "app.py").write_text("first\n")
        sha = await commit_turn(saver, run_id="run-1")
        await wait_for_saved(saver)
        await saver.aclose()

        assert sha is not None
        assert await saver.restore_to(sha) is RestoreOutcome.ALREADY_THERE

    async def test_a_stale_local_workspace_adopts_the_newer_remote_tip(
        self, saver: WorkspaceSaver, workspace_dir: Path, bare_remote: Path, tmp_path: Path
    ) -> None:
        await saver.start()
        (workspace_dir / "app.py").write_text("checkpoint\n")
        checkpoint = await commit_turn(saver, run_id="run-1")
        await wait_for_saved(saver)
        await saver.aclose()

        assert checkpoint is not None
        other = clone_to(bare_remote, tmp_path / "other")
        (other / "later.py").write_text("newer project work\n")
        plain_git("add", "--all", cwd=other)
        plain_git("commit", "--message", "later", cwd=other)
        plain_git("push", "origin", "HEAD:main", cwd=other)

        outcome = await saver.restore_to(checkpoint)

        assert outcome is RestoreOutcome.SUPERSEDED
        assert (workspace_dir / "later.py").read_text() == "newer project work\n"

    async def test_newer_work_is_not_rolled_back_to_an_older_checkpoint(
        self, saver: WorkspaceSaver, workspace_dir: Path
    ) -> None:
        """Reopening an old conversation must not undo what the Project did since.

        A checkpoint records where *that conversation* left the files, not where the Project is.
        Rolling the workspace back to it would delete another conversation's work, which is a
        far worse outcome than the model finding files it does not remember writing.
        """
        await saver.start()
        (workspace_dir / "app.py").write_text("first\n")
        old = await commit_turn(saver, run_id="run-1")
        await wait_for_saved(saver)
        (workspace_dir / "later.py").write_text("somebody else's turn\n")
        await commit_turn(saver, run_id="run-2")
        await wait_for_saved(saver)
        await saver.aclose()

        assert old is not None
        outcome = await saver.restore_to(old)

        assert outcome is RestoreOutcome.SUPERSEDED
        assert (workspace_dir / "later.py").exists()

    async def test_a_commit_the_remote_does_not_have_fails_loudly(
        self, saver: WorkspaceSaver, workspace_dir: Path
    ) -> None:
        """Better to refuse than to start a fresh, empty workspace as if nothing were missing."""
        await saver.start()
        (workspace_dir / "app.py").write_text("first\n")
        await commit_turn(saver, run_id="run-1")
        await wait_for_saved(saver)
        await saver.aclose()

        with pytest.raises(GitError):
            await saver.restore_to("0" * 40)


def _collect(sink: list[Checkpoint]) -> CheckpointReporter:
    """An async reporter that just remembers what it was told."""

    async def report(checkpoint: Checkpoint) -> None:
        sink.append(checkpoint)

    return report


class TestStatusSnapshot:
    def test_an_untouched_workspace_reports_nothing_outstanding(self) -> None:
        assert SaveStatus().outstanding is False
        assert SaveStatus().unsaved_seconds() == 0.0

    def test_a_pushed_commit_is_not_outstanding(self) -> None:
        status = SaveStatus(state=SaveState.SAVED, local_sha="abc", pushed_sha="abc")
        assert status.outstanding is False

    def test_the_age_is_measured_from_the_oldest_unsaved_commit(self) -> None:
        status = SaveStatus(state=SaveState.PENDING, local_sha="abc", unsaved_since=100.0)
        assert status.unsaved_seconds(now=142.0) == 42.0

    def test_the_payload_carries_the_signals_an_operator_needs(self) -> None:
        status = SaveStatus(
            state=SaveState.FAILED,
            local_sha="abc",
            unsaved_since=100.0,
            push_failures=3,
            detail="boom",
            retriable=False,
        )

        payload = status.as_payload(now=130.0)

        assert payload["unsaved_seconds"] == 30.0
        assert payload["push_failures"] == 3
        assert payload["needs_attention"] is True


def _take_remote_offline(bare_remote: Path) -> Path:
    """Move the remote out from under the workspace, standing in for an unreachable host.

    A path that stopped resolving is the closest a local remote gets to a network partition, and
    it exercises the same branch: git fails the transport, and the saver has to decide what that
    means for the work already committed.

    :return: Where the remote went, so the test can put it back.
    """
    moved = bare_remote.parent / "remote-offline.git"
    bare_remote.rename(moved)
    return moved
