"""管理工作区的 Git 操作，包括关联远端仓库、提交、推送和恢复。

这里不依赖对话、运行状态或 HTTP，便于用真实的 Git 进程和远端仓库独立验证保存行为。

工作分支推送成功后，才用检查点标签固定该提交。分支和标签都不强制推送：
分支历史分叉时需要人工处理。检查点标签用本地时间加毫秒命名，名字被占用时再取一次当前时间。
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from app_spark_agent import settings
from app_spark_agent.git.errors import (
    GitAuthError,
    GitCommandError,
    GitDivergedError,
    GitNotConfiguredError,
    GitWorkspaceConflictError,
)
from app_spark_agent.git.policy import WorkspaceFile, WorkspacePolicy, measure
from app_spark_agent.git.runner import GitIdentity, GitRunner, RemoteConfig, classify_failure
from app_spark_agent.masking import mask_text

logger = logging.getLogger(__name__)

# What `ensure_ready` did, for the caller's log line.
ReadyAction = Literal["initialised", "cloned", "reused"]

# Push rejections that mean "the remote moved on", as opposed to a transport or auth failure.
# A ref lock ("cannot lock ref","reference already exists") or "stale info" is a race with
# another push that is still creating or moving the ref.
# Retrying that either finds the ref already at this commit or comes back as a real non-fast-forward.
_DIVERGED_MARKERS = (
    "non-fast-forward",
    "fetch first",
)

_TAG_TIME_FORMAT = "v%Y%m%d-%H%M%S"
CHECKPOINT_TAG_REGEX = re.compile(r"^v\d{8}-\d{6}-\d{3}$")
_NOTES_REF = "refs/notes/commits"
# 常见上下文约 12.8 万 token，能放下大约 512KB 文本。摘要只取四分之一，避免一次大改动占满 60 秒。
_SUMMARY_DIFF_BYTES = 128 * 1024


def make_checkpoint_tag() -> str:
    """用当前本地时间生成检查点标签，精确到毫秒。"""

    now = datetime.now()
    return f"{now.strftime(_TAG_TIME_FORMAT)}-{now.microsecond // 1000:03d}"


@dataclass(frozen=True)
class StatusEntry:
    """One path git reports as changed.

    :param path: Workspace-relative path; the destination path for a rename.
    :param index_status: Git's index (staged) status letter, a space when unstaged.
    :param worktree_status: Git's working-tree status letter, a space when clean.
    :param renamed_from: The source path when git detected a rename, otherwise ``None``.
    """

    path: str
    index_status: str
    worktree_status: str
    renamed_from: str | None = None

    @property
    def untracked(self) -> bool:
        """Whether git has never seen this path before."""
        return self.index_status == "?"


@dataclass(frozen=True)
class WorkspaceStatus:
    """Everything git considers changed right now.

    :param entries: One per changed path, in git's own order.
    """

    entries: tuple[StatusEntry, ...]

    @property
    def dirty(self) -> bool:
        """Whether there is anything at all to commit."""
        return bool(self.entries)

    @property
    def paths(self) -> tuple[str, ...]:
        """The changed paths, for a log line or an error."""
        return tuple(entry.path for entry in self.entries)


class GitWorkspace:
    """One workspace directory, managed as a Git working tree.

    Saving is blocking, so async callers use asyncio.to_thread. The optional summary reads
    a bounded diff asynchronously so it can stop Git as soon as it has enough input.

    Example::

        workspace = GitWorkspace(path=Path("/data/workspace"), runner=runner)
        workspace.ensure_ready()
        if (sha := workspace.commit("turn 1")) is not None:
            workspace.push()

    :param path: The workspace directory. Must already exist.
    :param runner: Configured git process runner; carries the remote and the commit identity.
    :param policy: File policy; the default ceilings apply when omitted.
    """

    def __init__(
        self,
        *,
        path: Path,
        runner: GitRunner,
        policy: WorkspacePolicy | None = None,
    ) -> None:
        self.path = path
        self.runner = runner
        self.policy = policy or WorkspacePolicy()

    @classmethod
    def from_settings(cls, path: Path) -> GitWorkspace:
        """Build the workspace the environment describes.

        :param path: The workspace directory.
        :return: A workspace pointed at the configured remote.
        :raises GitNotConfiguredError: If Git persistence is not configured for this Runtime.
        """
        if not settings.is_git_configured():
            raise GitNotConfiguredError(
                f"{settings.ENV_PREFIX}GIT_REMOTE_URL and {settings.ENV_PREFIX}GIT_TOKEN are "
                "both required before a workspace can be persisted"
            )
        runner = GitRunner(
            workspace=path,
            identity=GitIdentity(name=settings.GIT_AUTHOR_NAME, email=settings.GIT_AUTHOR_EMAIL),
            remote=RemoteConfig(
                url=settings.GIT_REMOTE_URL,
                branch=settings.GIT_BRANCH,
                username=settings.GIT_USERNAME,
                token=settings.GIT_TOKEN,
            ),
            timeout_seconds=settings.GIT_COMMAND_TIMEOUT_SECONDS,
        )
        return cls(
            path=path,
            runner=runner,
            policy=WorkspacePolicy(
                max_file_bytes=settings.GIT_MAX_FILE_BYTES,
                max_total_bytes=settings.GIT_MAX_TOTAL_BYTES,
            ),
        )

    @property
    def branch(self) -> str:
        """The single working branch this workspace pushes to."""
        return self.runner.remote.branch if self.runner.remote else "main"

    @property
    def initialised(self) -> bool:
        """Whether the directory is already a Git repository."""
        return (self.path / ".git").exists()

    def ensure_ready(self) -> ReadyAction:
        """Make the workspace a working tree attached to the configured remote.

        Three situations, and the fourth is refused:

        - No repository and nothing on the remote: initialise an empty one. The first push
          creates the branch.
        - No repository and a remote branch with history: fetch and check it out, which is
          ``git clone`` spelled out (clone itself insists on an empty directory, and a recycled
          sandbox may hold ignored leftovers like ``.venv``).
        - A repository already here: leave the working tree exactly as it is. Deciding whether
          to move it to some other commit is a caller's judgement, not a side effect of opening.
        - Files in the workspace *and* history on the remote: refused. Either answer loses data,
          so this one is a caller's to make.

        :return: What it did, for the caller's log line.
        :raises GitWorkspaceConflictError: The workspace and the remote both hold content.
        """
        fresh = not self.initialised
        if fresh:
            self.runner.run("init", "-b", self.branch)
        # Written before anything inspects the tree, so the very first status already applies
        # the policy rather than counting a 300MB `.venv` as pending work.
        self._write_exclude()
        self._configure_remote()

        if self.runner.remote is None or self.remote_branch_head() is None:
            # Local-only, or a remote whose branch does not exist yet. Either way there is
            # nothing to take, and the first push is what creates the branch.
            return "initialised" if fresh else "reused"
        if not fresh:
            return "reused"

        self.fetch()
        occupied = self._committable_paths()
        if occupied:
            raise GitWorkspaceConflictError(
                f"{self.path} already holds {len(occupied)} file(s) and {self.branch} on the "
                f"remote already has history; joining them would lose one side. "
                f"Local files: {', '.join(occupied[:10])}"
            )
        self.runner.run("checkout", "--force", "-B", self.branch, f"origin/{self.branch}")
        return "cloned"

    def status(self) -> WorkspaceStatus:
        """Report what has changed since the last commit, ignored files excluded."""
        result = self.runner.run("status", "--porcelain=v1", "-z", "--untracked-files=normal")
        return WorkspaceStatus(entries=tuple(_parse_status(result.stdout)))

    def committable(self) -> list[WorkspaceFile]:
        """List everything that would go into a commit, with sizes.

        Tracked files plus untracked ones that no ignore rule covers -- the exact set the policy
        has an opinion about, obtained without staging anything.
        """
        return measure(self.path, self._committable_paths())

    def commit(self, message: str, *, trailers: Mapping[str, str] | None = None) -> str | None:
        """Stage every change and record one commit.

        Additions, modifications, deletions and renames are all covered by staging the whole
        tree; git works out renames itself when a diff is later read.

        :param message: Commit subject.
        :param trailers: ``Key: value`` lines appended to the message body, which is how a
            commit is tied back to the run that produced it.
        :return: The new commit's SHA, or ``None`` when there was nothing to record. An empty
            commit is not made: a turn that changed no files must not look like one that did.
        :raises GitPolicyError: The workspace holds more than the file policy allows.
        """
        self.policy.check(self.committable())
        self.runner.run("add", "--all", "--", ".")
        if not self._has_staged_changes():
            return None
        self.runner.run("commit", "--no-verify", "--quiet", "--message", _build_message(message, trailers))
        head = self.head()
        logger.info("committed %s to the workspace repository", head)
        return head

    def push(self) -> str:
        """Push the working branch to the remote.

        :return: The SHA now on the remote branch.
        :raises GitNotConfiguredError: No remote is configured.
        :raises GitDivergedError: The remote holds commits this workspace does not.
        :raises GitAuthError: The remote rejected the token.
        :raises GitRemoteUnavailableError: The remote could not be reached.
        """
        remote = self._require_remote()
        head = self.head()
        if head is None:
            raise GitCommandError("there is nothing to push: the workspace has no commits yet")
        # Fully-qualified on both sides so the push cannot be redirected by a `push.default` or
        # a branch upstream someone configured; and never `--force`.
        result = self.runner.run(
            "push",
            "--no-verify",
            "origin",
            f"refs/heads/{remote.branch}:refs/heads/{remote.branch}",
            check=False,
        )
        if not result.ok:
            if _is_diverged(result.stderr):
                raise GitDivergedError(
                    f"the remote {remote.branch} has commits this workspace does not, so the push "
                    f"was rejected; it will not be forced: {result.message}",
                    args_=result.args,
                    returncode=result.returncode,
                    stderr=result.stderr,
                )
            raise classify_failure(result)
        logger.info("pushed %s to %s", head, remote.branch)
        return head

    def tag_checkpoint(self, commit: str) -> str:
        """给已推送的提交打上检查点标签，返回远端确认的标签名。

        标签用进程本地时间，精确到毫秒，形如 v20261125-123456-632。同一提交若远端已有这种
        标签，重试时沿用，避免回执丢失后打出第二个版本号。名字被占用时再取一次当前时间。
        """

        self._require_remote()

        # 回执丢失或进程重启后，远端可能已经钉住这次提交。
        existing = self._existing_checkpoint_tag(commit)
        if existing is not None:
            conflict = self._push_checkpoint_tag(commit, existing)
            if conflict is not None:
                raise GitCommandError(f"checkpoint tag {existing} is already in use: {conflict}")

            return existing

        # 毫秒冲突极少见，同一轮最多再取一次当前时间。
        last_conflict = ""
        for attempt in range(1, 3):
            tag = make_checkpoint_tag()
            conflict = self._push_checkpoint_tag(commit, tag)
            if conflict is None:
                return tag

            last_conflict = conflict
            logger.warning(
                "checkpoint tag %s for %s failed on attempt %d: %s",
                tag,
                commit,
                attempt,
                conflict,
            )

        raise GitCommandError(f"checkpoint tag for {commit} is already in use: {last_conflict}")

    def _existing_checkpoint_tag(self, commit: str) -> str | None:
        """返回远端已经钉住该提交的检查点标签；没有则 None。"""

        listed = self.runner.run("ls-remote", "--tags", "--refs", "origin").stdout
        names = []
        for line in listed.splitlines():
            sha, ref = line.split("\t", 1)
            name = ref.removeprefix("refs/tags/")
            if sha == commit and CHECKPOINT_TAG_REGEX.fullmatch(name):
                names.append(name)

        if not names:
            return None

        return min(names)

    def _push_checkpoint_tag(self, commit: str, tag: str) -> str | None:
        """推送检查点标签。成功返回 None，名字被占用时返回冲突原因。"""

        ref = f"refs/tags/{tag}"
        local = self.runner.run("rev-parse", "--verify", "--quiet", ref, check=False)

        # 本地已有同名标签且指向别处时，不覆盖用户标签，也不把分歧留给后续 fetch。
        if local.ok and local.stdout.strip() != commit:
            return f"local tag already points at {local.stdout.strip()}"

        # 直接按提交 SHA 推送，不会覆盖远端已有标签。
        try:
            self.runner.run("push", "--no-verify", "origin", f"{commit}:{ref}")
        except GitAuthError:
            raise
        except GitCommandError:
            # 连接断开前远端可能已接受推送。查不到标签就保留原错误，不能把网络故障当成重名。
            remote = self._remote_tag_commit(tag)
            if remote is None:
                raise

            if remote != commit:
                return f"remote tag already points at {remote}"

        # 远端确认后只补建本地缺少的标签，不能移动已有标签。
        if not local.ok:
            self.runner.run("update-ref", ref, commit, "")

        return None

    def _remote_tag_commit(self, tag: str) -> str | None:
        """返回远端该标签指向的提交；远端没有这个标签时返回 None。"""

        listed = self.runner.run("ls-remote", "--refs", "origin", f"refs/tags/{tag}").stdout
        for line in listed.splitlines():
            sha, ref = line.split("\t", 1)
            if ref == f"refs/tags/{tag}":
                return sha

        return None

    async def read_commit_diff(self, commit: str) -> str:
        """按固定提交读取供版本摘要使用的变更，首个提交与空树比较。"""

        # 工作区允许数百 MB 的文件，不能先把整份补丁读进内存再截断。
        # --format= 去掉提交说明，避免模型把标题当成这次改动。--root 让首次提交相对空树出补丁。
        # --stat 放在补丁前，截断后仍能看到文件名。三个数字分别是总宽、文件名宽和计数列宽。
        # --unified=1 只留一行上下文，同样长度能覆盖更多改动。
        # --no-ext-diff 和 --no-textconv 关掉外部 diff 与文本转换，避免执行仓库配置的命令。
        # --no-notes 不把已有摘要写进输入。--no-color 去掉颜色控制符。
        process = await asyncio.create_subprocess_exec(
            self.runner.git_binary,
            "show",
            "--format=",
            "--root",
            "--stat=100,70,40",
            "--patch",
            "--unified=1",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--no-notes",
            commit,
            "--",
            ".",
            ":(exclude,glob,icase)**/.env*",
            ":(exclude,glob,icase)**/*.pem",
            ":(exclude,glob,icase)**/*.key",
            ":(exclude,glob)**/*.lock",
            ":(exclude,glob)**/package-lock.json",
            cwd=self.path,
            env=self.runner.build_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        assert process.stdout is not None
        try:
            data = await process.stdout.readexactly(_SUMMARY_DIFF_BYTES)
        except asyncio.IncompleteReadError as exc:
            # 提前读完一般只是补丁较小，只有 Git 正常退出才能使用这部分内容。
            if await process.wait():
                raise GitCommandError(f"could not read changes for commit {commit}")

            data = exc.partial
        finally:
            # 已拿够上下文或任务被取消后，不再让 Git 继续生成余下的补丁。
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.communicate()

        return mask_text(data.decode("utf-8", errors="replace"))

    def push_commit_note(self, commit: str, summary: str) -> None:
        """把摘要附在远端提交上，不移动工作分支或检查点标签。"""

        # 每个任务只操作自己的临时引用，不碰索引、FETCH_HEAD 或其他轮次还没推完的 notes。
        local = f"refs/notes/app-spark-{uuid4().hex}"
        run = self.runner.run
        try:
            # 不同沙箱可能同时更新同一条 notes 历史。只允许快进，发生竞争就从远端重新追加一次。
            for attempt in range(2):
                if run("ls-remote", "--refs", "origin", _NOTES_REF).stdout:
                    run("fetch", "--no-tags", "--no-write-fetch-head", "origin", f"{_NOTES_REF}:{local}")

                # 同一提交已有说明时保留原文，包括推送成功但回执丢失的情况。
                if run("notes", f"--ref={local}", "show", commit, check=False).ok:
                    return

                run("notes", f"--ref={local}", "add", "-m", summary, commit)
                result = run("push", "--no-verify", "origin", f"{local}:{_NOTES_REF}", check=False)
                if result.ok:
                    return

                # 两个进程同时首次创建 notes 时，服务端报的是引用锁冲突而非普通的非快进。
                raced = _is_diverged(result.stderr) or "cannot lock ref" in result.stderr
                if attempt or not raced:
                    raise classify_failure(result)

                run("update-ref", "-d", local)
        finally:
            run("update-ref", "-d", local, check=False)

    def is_ancestor(self, commit: str, descendant: str) -> bool:
        """Whether ``commit`` is reachable from ``descendant``.

        The question a cold start has to answer before touching anything: has the Project's
        branch simply moved on past this checkpoint, or has it gone somewhere else entirely?
        """
        return self.runner.run("merge-base", "--is-ancestor", commit, descendant, check=False).ok

    def fetch(self) -> None:
        """Bring remote-tracking refs and tags up to date.

        :raises GitNotConfiguredError: No remote is configured.
        """
        self._require_remote()
        self.runner.run("fetch", "--tags", "--prune", "origin")

    def head(self) -> str | None:
        """Return the current commit, or ``None`` on a branch with no commits yet."""
        result = self.runner.run("rev-parse", "--verify", "--quiet", "HEAD", check=False)
        return result.stdout.strip() or None

    def remote_branch_head(self) -> str | None:
        """Ask the remote what the working branch points at, without fetching.

        :return: The SHA, or ``None`` when the branch does not exist there yet.
        :raises GitAuthError: The remote rejected the token.
        :raises GitRemoteUnavailableError: The remote could not be reached.
        """
        remote = self._require_remote()
        result = self.runner.run("ls-remote", "--heads", remote.url, remote.branch)
        first = result.stdout.split()
        return first[0] if first else None

    def remote_tracking_head(self) -> str | None:
        """Return the fetched tip of the configured working branch."""
        remote_ref = f"refs/remotes/origin/{self.branch}"
        result = self.runner.run("rev-parse", "--verify", "--quiet", remote_ref, check=False)
        return result.stdout.strip() or None

    def has_commit(self, commit: str) -> bool:
        """Whether ``commit`` is present in this repository."""
        return self.runner.run("cat-file", "-e", f"{commit}^{{commit}}", check=False).ok

    def unpushed_commits(self) -> int:
        """How many local commits the remote is not known to have.

        Answers from the last fetch rather than from the network: this is asked on paths that
        must not block, and a stale answer erring towards "there is something to push" is the
        harmless direction to be wrong in.

        With no remote-tracking branch -- a repository that has never fetched, or a remote where
        the working branch does not exist yet -- every local commit counts. Reporting nothing
        outstanding there would be the one wrong answer: that is precisely the state of a
        Runtime holding a first turn it has not managed to push.

        :return: The number of commits not yet known to be on the remote.
        """
        if self.head() is None:
            return 0
        remote_ref = f"origin/{self.branch}"
        span = (
            f"{remote_ref}..HEAD"
            if self.runner.run("rev-parse", "--verify", "--quiet", remote_ref, check=False).ok
            else "HEAD"
        )
        result = self.runner.run("rev-list", "--count", span, check=False)
        counted = result.stdout.strip()
        return int(counted) if result.ok and counted.isdigit() else 0

    def restore(self, commit: str) -> None:
        """Force the working tree to ``commit``.

        Destructive by design and by name: uncommitted changes and untracked files are
        discarded, because the only caller is a cold start whose whole job is to reproduce a
        checkpoint exactly. Ignored files are left alone -- re-downloading a ``.venv`` that is
        already on disk would be a slow way to achieve nothing.

        :param commit: The checkpoint's SHA.
        :raises GitCommandError: The commit is not on the remote either, so it cannot be reached.
        """
        if not self.has_commit(commit) and self.runner.remote is not None:
            self.fetch()
        if not self.has_commit(commit):
            raise GitCommandError(
                f"checkpoint commit {commit} is not in this repository and the remote does not "
                "have it either; the workspace cannot be restored to it"
            )
        self.runner.run("checkout", "--force", "-B", self.branch, commit)
        self.runner.run("clean", "--force", "-d")
        logger.info("restored the workspace to %s", commit)

    def _require_remote(self) -> RemoteConfig:
        """Return the configured remote, or explain that there is none."""
        if self.runner.remote is None:
            raise GitNotConfiguredError("this workspace has no Git remote configured")
        return self.runner.remote

    def _configure_remote(self) -> None:
        """Point ``origin`` at the configured URL, adding it when missing.

        The URL is written to ``.git/config`` deliberately -- and the credential is not. That is
        the whole reason the token travels as a request header instead.
        """
        if self.runner.remote is None:
            return
        url = self.runner.remote.url
        existing = self.runner.run("remote", "get-url", "origin", check=False)
        if not existing.ok:
            self.runner.run("remote", "add", "origin", url)
        elif existing.stdout.strip() != url:
            self.runner.run("remote", "set-url", "origin", url)

    def _write_exclude(self) -> None:
        """Refresh ``.git/info/exclude`` with the platform's default ignore rules."""
        info_dir = self.path / ".git" / "info"
        info_dir.mkdir(parents=True, exist_ok=True)
        (info_dir / "exclude").write_text(self.policy.exclude_document(), encoding="utf-8")

    def _committable_paths(self) -> list[str]:
        """List tracked and not-ignored-untracked paths, as git sees them."""
        result = self.runner.run("ls-files", "-z", "--cached", "--others", "--exclude-standard")
        return [path for path in result.stdout.split("\0") if path]

    def _has_staged_changes(self) -> bool:
        """Whether the index differs from HEAD, including on a branch with no commits."""
        head = self.head()
        if head is None:
            # No HEAD to diff against; anything in the index is a change.
            return bool(self.runner.run("ls-files", "-z", "--cached").stdout.strip("\0"))
        return not self.runner.run("diff", "--cached", "--quiet", check=False).ok


def _parse_status(raw: str) -> list[StatusEntry]:
    """Parse ``git status --porcelain=v1 -z`` output.

    The NUL-separated form is the only one that survives paths with spaces or newlines in them,
    at the cost of having to be parsed by hand: a rename entry is followed by a second record
    holding the original path.
    """
    fields = [field for field in raw.split("\0") if field]
    entries: list[StatusEntry] = []
    index = 0
    while index < len(fields):
        record = fields[index]
        index += 1
        if len(record) < 4:
            continue
        index_status, worktree_status, path = record[0], record[1], record[3:]
        renamed_from = None
        if "R" in (index_status, worktree_status) and index < len(fields):
            renamed_from = fields[index]
            index += 1
        entries.append(
            StatusEntry(
                path=path,
                index_status=index_status,
                worktree_status=worktree_status,
                renamed_from=renamed_from,
            )
        )
    return entries


def _build_message(subject: str, trailers: Mapping[str, str] | None) -> str:
    """Assemble a commit message with its trailer block."""
    if not trailers:
        return subject
    lines = "\n".join(f"{key}: {value}" for key, value in trailers.items())
    return f"{subject}\n\n{lines}\n"


def _is_diverged(stderr: str) -> bool:
    """Whether a push failure means the remote branch moved on."""
    lowered = stderr.lower()
    return any(marker in lowered for marker in _DIVERGED_MARKERS)
