"""Assembly of the Runtime application from its runtime state and its views."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from pydantic_ai import Agent

from app_spark_agent import VERSION, settings
from app_spark_agent.control_plane import ControlPlaneClient
from app_spark_agent.git import Checkpoint, CheckpointReporter, GitWorkspace, WorkspaceSaver
from app_spark_agent.server.errors import install_error_handlers
from app_spark_agent.server.lifecycle import RuntimeLifecycle
from app_spark_agent.server.routes import attach_runtime, router
from app_spark_agent.server.runtime import ConversationRuntime

logger = logging.getLogger(__name__)


def create_runtime_app(
    *,
    workspace: Path,
    state_dir: Path,
    agent: Agent[Any, Any] | None = None,
    lifecycle: RuntimeLifecycle | None = None,
    control_plane: ControlPlaneClient | None = None,
    saver: WorkspaceSaver | None = None,
) -> FastAPI:
    """Create one conversation-exclusive Agent Runtime application.

    Three streams are persisted under ``state_dir``, split by how each one mutates: an
    append-only raw transcript, an append-only AG-UI event history, and the single mutable
    context blob compaction rewrites. See ``docs/harness_state.md`` for why the context can
    never be rebuilt from the transcript.

    When a control plane is supplied all three are also replicated to it, which is what makes
    ``state_dir`` disposable. Without one the Runtime is entirely self-contained.

    :param workspace: Existing directory exposed to coding tools.
    :param state_dir: Directory outside ``workspace`` holding the conversation's durable state.
    :param agent: Optional preconfigured agent, primarily for embedding the Runtime or for tests.
    :param lifecycle: Optional idle / SIGTERM controller; created from settings when omitted.
    :param control_plane: Optional client the durable state is replicated to.
    :param saver: Optional persister for the workspace files themselves. Without one the
        workspace lives only on local disk, which is the shape used by tests and by a Runtime
        with no Git repository configured.
    :return: A FastAPI application exposing health, drain, context, and AG-UI run endpoints.
    """
    runtime = ConversationRuntime.open(
        workspace=workspace,
        state_dir=state_dir,
        agent=agent,
        lifecycle=lifecycle,
        control_plane=control_plane,
        saver=saver,
    )
    if saver is not None and control_plane is not None:
        saver.bind_reporter(_checkpoint_reporter(control_plane))

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        """Run lifecycle monitoring and replication while the server is serving.

        The replicator and the saver start here rather than in
        :meth:`ConversationRuntime.open`, because they own tasks and connections, and none of
        those may outlive the event loop the server creates.
        """
        if runtime.replicator is not None:
            await runtime.replicator.start()
        if runtime.saver is not None:
            # Adopts the remote branch into the workspace before any run can touch a file.
            await runtime.saver.start()
        lifecycle_task = asyncio.create_task(runtime.lifecycle.watch())
        app_watch_task = asyncio.create_task(runtime.app_supervisor.watch())
        try:
            yield
        finally:
            app_watch_task.cancel()
            lifecycle_task.cancel()
            # 任一 watch 若因非 CancelledError 退出，串行 await 会跳过另一个任务和后面的 drain。
            await asyncio.gather(app_watch_task, lifecycle_task, return_exceptions=True)
            # 控制面 start 的那次启动可能还在装依赖。它拉起的子进程由 lifecycle.shutdown 统一停。
            await runtime.preview_starter.aclose()
            try:
                # A turn does not end with its connection, so uvicorn cutting the SSE off ends
                # nothing. It has to be stopped here, and before the drain, so that what the
                # turn wrote is part of what gets handed over.
                await runtime.runs.aclose(
                    stop_timeout_seconds=settings.RUN_STOP_TIMEOUT_SECONDS,
                    wind_down_timeout_seconds=settings.RUN_CANCEL_WIND_DOWN_SECONDS,
                )
                # The last attempt to hand over whatever the background tasks had not reached,
                # and the only one: both the workspace disk and the state directory go away with
                # this process. Bounded, so it cannot turn an orderly stop into a SIGKILL --
                # see `ConversationRuntime.drain`.
                if not await runtime.drain(timeout_seconds=settings.SHUTDOWN_DRAIN_TIMEOUT_SECONDS):
                    logger.warning(
                        "this Runtime is shutting down while still behind; the warnings above "
                        "say what did not reach its destination"
                    )
            finally:
                if runtime.saver is not None:
                    await runtime.saver.aclose()
                if runtime.replicator is not None:
                    await runtime.replicator.aclose()
                await asyncio.to_thread(runtime.lifecycle.shutdown)

    # 沙箱允许公开流量后，换个端口就能打到这里。交互文档和 OpenAPI 不校验 Bearer，
    # 会把接口结构暴露出去，所以关掉。业务路由仍各自校验 Runtime token。
    app = FastAPI(
        title="App-Spark Agent Runtime",
        version=VERSION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    # The views read the runtime back through a dependency, which is what keeps them plain
    # module-level functions instead of closures over this factory.
    attach_runtime(app, runtime)
    install_error_handlers(app)
    app.include_router(router)
    return app


def create_app_from_settings() -> FastAPI:
    """Create the application described entirely by the environment.

    When `APP_SPARK_AGENT_WORKSPACE` / `APP_SPARK_AGENT_STATE_DIR` are unset, fall
    back to `/data/workspace` and `/data/state`.

    :return: A FastAPI application for the configured workspace and state directory.
    """
    workspace = settings.WORKSPACE or Path(settings.DEFAULT_WORKSPACE)
    state_dir = settings.STATE_DIR or Path(settings.DEFAULT_STATE_DIR)
    return create_runtime_app(
        workspace=workspace,
        state_dir=state_dir,
        control_plane=_control_plane_from_settings(),
        saver=_saver_from_settings(workspace),
    )


def _checkpoint_reporter(control_plane: ControlPlaneClient) -> CheckpointReporter:
    """Build the callback that tells the control plane about a saved checkpoint.

    The version travelling in the checkpoint was taken at commit time, not read here: by the
    time a push lands, the conversation may have moved on to the next turn, and the record is
    meant to say which turn wrote these files. The control plane does not pair it with a context
    version on restore -- files follow the Project, the conversation is always the newest one.
    """

    async def report(checkpoint: Checkpoint) -> None:
        await control_plane.put_checkpoint(
            {
                "commit": checkpoint.commit,
                "tag": checkpoint.tag,
                "run_id": checkpoint.run_id,
                "context_version": checkpoint.context_version,
                "completed": checkpoint.completed,
            }
        )

    return report


def _saver_from_settings(workspace: Path) -> WorkspaceSaver | None:
    """Build the workspace saver the environment describes, if it describes one.

    Mirrors :func:`_control_plane_from_settings`: an unset remote means the workspace is
    local-only, which is how development and the whole test suite run.
    """
    if not settings.is_git_configured():
        return None
    # Lets `GitNotConfiguredError` out rather than falling back to a local-only workspace: the
    # environment asked for persistence, and quietly not persisting is the worse answer.
    return WorkspaceSaver(GitWorkspace.from_settings(workspace), project_id=settings.PROJECT_ID)


def _control_plane_from_settings() -> ControlPlaneClient | None:
    """Build the control plane client the environment describes, if it describes one.

    An unset URL is not an error: it is how a Runtime is told that it is on its own, which is
    the shape used for local development and for the whole test suite.
    """
    if not settings.CONTROL_PLANE_URL:
        return None
    # Guaranteed present alongside the URL; `settings` refuses to import with only one of them.
    assert settings.CONTROL_PLANE_TOKEN is not None
    return ControlPlaneClient(
        base_url=settings.CONTROL_PLANE_URL,
        token=settings.CONTROL_PLANE_TOKEN,
        timeout_seconds=settings.CONTROL_PLANE_TIMEOUT_SECONDS,
    )
