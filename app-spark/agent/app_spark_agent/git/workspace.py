"""管理工作区的 Git 操作，包括关联远端仓库、提交、推送和恢复。

这里不依赖对话、运行状态或 HTTP，便于用真实的 Git 进程和远端仓库独立验证保存行为。

工作分支推送成功后，才用检查点标签固定该提交。分支和标签都不强制推送：
分支历史分叉时需要人工处理，标签已指向其他提交时则换一个名字。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, NamedTuple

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


class ReplacementTag(NamedTuple):
    """换名后需要在重试时沿用的检查点标签。"""

    commit: str
    name: str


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

    Every method is blocking; see :mod:`app_spark_agent.git.runner` for why that is deliberate
    rather than an oversight. Async callers use ``asyncio.to_thread``.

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
        # 换名后若推送回执丢失，重试须沿用新标签，避免同一提交产生多个版本。
        self._replacement_tag: ReplacementTag | None = None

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
        """为已推送的提交打上检查点标签，返回远端确认的标签名。"""

        self._require_remote()

        # 上次换名后可能只是没收到回执，同一提交重试时先用原来选定的标签。
        if self._replacement_tag is not None and self._replacement_tag.commit == commit:
            tag = self._replacement_tag.name
        else:
            # 推送可能延迟，首次命名用 Git 提交时间。进程时区由镜像固定为北京时间。
            timestamp = self.runner.run("log", "-1", "--format=%ct", commit, "--").stdout
            tag = datetime.fromtimestamp(int(timestamp)).strftime(_TAG_TIME_FORMAT)

        # 只有远端同名标签指向其他提交时，才用当前时间换名。
        if not self._push_checkpoint_tag(commit, tag):
            replacement = datetime.now().strftime(_TAG_TIME_FORMAT)
            self._replacement_tag = ReplacementTag(commit=commit, name=replacement)

            # 还在同一秒或新标签也被占用时，交给保存任务释放 Git 锁后再重试。
            if replacement == tag or not self._push_checkpoint_tag(commit, replacement):
                raise GitCommandError(f"checkpoint tag {replacement} is already in use")

            tag = replacement

        return tag

    def _push_checkpoint_tag(self, commit: str, tag: str) -> bool:
        """推送检查点标签，仅在远端同名标签指向其他提交时返回 False。"""

        ref = f"refs/tags/{tag}"

        # 直接按提交 SHA 推送，正常路径无需预查远端，也不会覆盖已有标签。
        try:
            self.runner.run("push", "--no-verify", "origin", f"{commit}:{ref}")
        except GitAuthError:
            raise
        except GitCommandError:
            # 连接断开前远端可能已接受推送。查不到标签就保留原错误，不能把网络故障当成重名。
            remote = self.runner.run("ls-remote", "--refs", "origin", ref).stdout
            if not remote:
                raise

            if remote.split()[0] != commit:
                return False

        # 远端确认后只补建本地缺少的标签，不能移动已有标签。
        if not self.runner.run("rev-parse", "--verify", "--quiet", ref, check=False).ok:
            self.runner.run("update-ref", ref, commit, "")

        return True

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
