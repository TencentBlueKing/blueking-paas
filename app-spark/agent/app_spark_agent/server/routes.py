"""HTTP views: health, drain, context, preview start, and the AG-UI run."""

import asyncio
import json
from collections.abc import Callable
from typing import Annotated, Any, cast

from ag_ui.core import RunErrorEvent
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import RunCancelled
from pydantic_ai.models import Model
from pydantic_ai.run import AgentRunResult
from pydantic_ai.ui.ag_ui import AGUIAdapter
from starlette.responses import JSONResponse, Response

from app_spark_agent import VERSION, settings
from app_spark_agent.agent import build_run_model, build_run_usage_limits
from app_spark_agent.app_supervisor import AppLaunchConflict, AppLaunchFailed
from app_spark_agent.attachments import AttachmentResolver
from app_spark_agent.cap.ask_user import PendingAskUser
from app_spark_agent.git import GitError

# Imported under a different name: `log` already means "append-only channel" in this module.
from app_spark_agent.observability import log as logger
from app_spark_agent.recorder import TranscriptRecorder
from app_spark_agent.server.run_input import ALLOWED_FILE_URL_SCHEMES, PreparedRun, prepare_run, request_with_body
from app_spark_agent.server.run_prepare import prepare_run_opening
from app_spark_agent.server.run_task import (
    AddPrompt,
    EditPrompt,
    RunControl,
    RuntimeClosingError,
    build_prompt_message,
)
from app_spark_agent.server.runtime import ConversationRuntime, RuntimeBusyError
from app_spark_agent.server.utils import inject_after_run_started
from app_spark_agent.state import (
    AppendLog,
    AppendLogError,
    Channel,
    ConversationContext,
    ConversationStateConflict,
    ConversationStateError,
    CursorStateError,
)
from app_spark_agent.ui_events import record_ui_event, record_ui_events

router = APIRouter()

SSE_RESPONSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def attach_runtime(app: FastAPI, runtime: ConversationRuntime) -> None:
    """Give ``app`` the conversation its views will serve."""
    app.state.conversation_runtime = runtime


def get_runtime(request: Request) -> ConversationRuntime:
    """Return the conversation this process serves."""
    # `Request.app` is typed as `Any` and `State` accepts arbitrary attributes, so the type has
    # to be restored by hand -- this is the one place that does it.
    return cast(ConversationRuntime, request.app.state.conversation_runtime)


RuntimeDep = Annotated[ConversationRuntime, Depends(get_runtime)]


def require_bearer(request: Request) -> None:
    """Reject a missing or incorrect Bearer token."""
    if not settings.matches_bearer(request.headers.get("authorization")):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")


@router.get("/health", dependencies=[Depends(require_bearer)])
async def health(runtime: RuntimeDep) -> dict[str, object]:
    """Report the conversation's identity, the cursor of every stream, and replication lag.

    The ``pushed_*`` cursors are what tells the control plane whether this Runtime is safe to
    discard. They read ``0`` for a Runtime with no control plane configured, where the question
    does not apply.

    ``replication_pending`` is the same question already answered: ``running`` going false only
    means no run holds the guard, *not* that the turn reached the control plane, because a flush
    that times out still hands the guard back. A caller waiting for a turn to be durable
    elsewhere has to see both flags down.

    ``workspace`` answers the same question for the files rather than the conversation, and it
    has to be asked separately: a turn's stream ending means its files are *committed locally*,
    never that they reached the Git remote. Its ``unsaved_seconds`` and ``push_failures`` are
    there so that "is this Runtime falling behind" is a query rather than a log-reading exercise.
    """
    context = runtime.context_store.context
    replicator = runtime.replicator
    saver = runtime.saver
    dev_server_status = await runtime.app_supervisor.dev_server_status()
    # 读取轮次和队列之间不能有 await，否则可能拿到不同轮次的数据。
    active = runtime.runs.current
    return {
        "version": VERSION,
        "model_ready": settings.is_model_ready(),
        "running": runtime.run_guard.busy,
        "run_id": active.run_id if active else None,
        "run_model": active.control.model_id if active else None,
        "queued_prompts": active.control.list_prompts() if active else [],
        "dev_server_status": dev_server_status,
        "model": settings.MODEL,
        "conversation_id": context.conversation_id,
        "context_version": context.context_version,
        "log_seq": runtime.transcript.last_seq,
        "ui_event_seq": runtime.ui_events.last_seq,
        "replicating": replicator is not None,
        "replication_pending": replicator is not None and bool(replicator.outstanding()),
        "pushed_log_seq": runtime.cursors.channel(Channel.MESSAGE).pushed_seq,
        "pushed_ui_event_seq": runtime.cursors.channel(Channel.UI_EVENT).pushed_seq,
        "pushed_context_version": runtime.cursors.pushed_context_version,
        "workspace_persisted": saver is not None,
        "workspace_save_pending": saver is not None and saver.status.outstanding,
        "workspace": saver.status.as_payload() if saver is not None else None,
        "pending_questions": PendingAskUser(context.messages).as_payloads(),
    }


@router.get("/log", dependencies=[Depends(require_bearer)])
async def read_log(
    runtime: RuntimeDep,
    since: int = Query(default=0),
    limit: int = Query(default=settings.DEFAULT_DRAIN_LIMIT),
) -> JSONResponse:
    """Return one page of the raw model transcript."""
    return _drain(runtime.transcript, since, limit)


@router.get("/ui-events", dependencies=[Depends(require_bearer)])
async def read_ui_events(
    runtime: RuntimeDep,
    since: int = Query(default=0),
    limit: int = Query(default=settings.DEFAULT_DRAIN_LIMIT),
) -> JSONResponse:
    """Return one page of the AG-UI event history."""
    return _drain(runtime.ui_events, since, limit)


@router.get("/context", dependencies=[Depends(require_bearer)])
async def read_context(runtime: RuntimeDep) -> JSONResponse:
    """Export the context the next run will be given, tagged with its version."""
    context = runtime.context_store.context
    return JSONResponse(
        context.as_payload(),
        headers={"ETag": str(context.context_version)},
    )


@router.put("/context", dependencies=[Depends(require_bearer)])
async def restore_context(
    request: Request,
    runtime: RuntimeDep,
    log_seq: int = Query(default=0, ge=0),
    ui_event_seq: int = Query(default=0, ge=0),
) -> JSONResponse:
    """Inject a cold context into an empty Runtime, and tell it where its history stands.

    The two cursors ride as query parameters rather than inside the body, because the body has
    to stay byte-for-byte the document ``GET /context`` produced -- that is what makes a
    conversation movable by copying one file. They are the sequence numbers the control plane
    already holds for this conversation; this Runtime's channels continue after them instead of
    restarting at 1 and colliding.

    :param log_seq: Sequence number the raw transcript should continue from.
    :param ui_event_seq: Sequence number the AG-UI event history should continue from.
    """
    async with runtime.run_guard.exclusive():
        current = runtime.context_store.context.context_version
        expected = request.headers.get("if-match")
        if expected is not None and expected != str(current):
            raise HTTPException(
                status_code=status.HTTP_412_PRECONDITION_FAILED,
                detail=f"contextVersion does not match; Runtime is at {current}.",
            )
        try:
            raw = await request.json()
            context = ConversationContext.from_payload(raw)
            restored = await runtime.restore(
                context,
                log_seq=log_seq,
                ui_event_seq=ui_event_seq,
            )
        except (ConversationStateConflict, AppendLogError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ConversationStateError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except CursorStateError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=422, detail="Invalid JSON context payload.") from exc
        return JSONResponse(
            restored.as_payload(),
            headers={"ETag": str(restored.context_version)},
        )


@router.put("/cursors", dependencies=[Depends(require_bearer)])
async def adopt_cursors(
    runtime: RuntimeDep,
    log_seq: int = Query(ge=0),
    ui_event_seq: int = Query(ge=0),
) -> JSONResponse:
    """Tell an empty Runtime where a conversation's history stands, with no context to inject.

    The counterpart of ``PUT /context`` for a conversation whose entries reached the control
    plane but whose first context never did. Both cursors are required: unlike a context
    restore there is nothing else in the request, so omitting one can only be a mistake.

    :param log_seq: Sequence number the raw transcript should continue from.
    :param ui_event_seq: Sequence number the AG-UI event history should continue from.
    """
    async with runtime.run_guard.exclusive():
        try:
            await runtime.adopt_numbering(log_seq=log_seq, ui_event_seq=ui_event_seq)
        except (ConversationStateConflict, AppendLogError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except CursorStateError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return JSONResponse({"log_seq": runtime.transcript.last_seq, "ui_event_seq": runtime.ui_events.last_seq})


@router.post("/workspace/restore", dependencies=[Depends(require_bearer)])
async def restore_workspace(runtime: RuntimeDep, commit: str = Query(min_length=7)) -> JSONResponse:
    """Bring the workspace to a checkpoint, before any context is injected or any run accepted.

    Files first is not a preference, it is the order the restore has to happen in: injecting the
    conversation first would leave a window in which the Runtime would accept a turn whose model
    remembers files that are not on disk yet.

    Held under the run guard for the same reason ``PUT /context`` is -- rewriting the working
    tree underneath a run in progress would corrupt both.

    :param commit: The checkpoint's commit SHA.
    :return: What had to be done; see ``RestoreOutcome``. ``superseded`` is a success, and means
        the Project has been developed in another conversation since and that work was kept.
    """
    if runtime.saver is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This Runtime has no Git repository, so it has nothing to restore from.",
        )
    async with runtime.run_guard.exclusive():
        try:
            outcome = await runtime.saver.restore_to(commit)
        except GitError as exc:
            # Deliberately loud, and deliberately not a silent empty workspace: a Runtime that
            # started on the wrong files does not show it until several turns later.
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"The workspace could not be restored to {commit}: {exc}",
            ) from exc
    return JSONResponse({"outcome": str(outcome), "head": runtime.saver.status.local_sha})


@router.post("/preview/start", dependencies=[Depends(require_bearer)])
async def start_preview(runtime: RuntimeDep) -> Response:
    """Bring the workspace application up for preview, unless it is already up.

    Meant for a workspace that already holds a project, typically right after the user reopens
    it and ``POST /workspace/restore`` has put its files back. A live application is left alone
    rather than restarted, and a start already under way absorbs a repeated request.

    Returns without waiting: installing the dependencies of a freshly restored workspace can take
    minutes. Follow ``dev_server_status`` on ``/health``, which reads ``starting`` until the
    process answers; falling back to ``not_started`` or ``stopped`` means the start failed, and
    the reason is in the application log. A successful start is recorded as ``app.launched`` in
    ``/ui-events``, the same as the model's own launch.

    Not held under the run guard: starting the preview does not touch the conversation, and a
    turn in progress may want the preview just as much.

    :return: ``202`` once a start is under way or the application is already running; ``409``
        with ``code=no_project`` when the workspace has no project yet, or ``code=port_taken``
        when a process this Runtime did not start holds the port.
    """
    try:
        runtime.preview_starter.start()
    except AppLaunchFailed as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "no_project", "message": "The workspace has no project to start yet."},
        ) from exc
    except AppLaunchConflict as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"code": "port_taken", "message": str(exc)},
        ) from exc
    return Response(status_code=status.HTTP_202_ACCEPTED)


@router.post("/runs", dependencies=[Depends(require_bearer)])
async def run(
    request: Request,
    runtime: RuntimeDep,
    allow_unsaved: bool = Query(default=False),
) -> Response:
    """Start one conversation turn and stream it back as AG-UI events.

    The turn runs as a task of its own: this response only follows it. A client that hangs up
    stops receiving events and nothing else -- the turn runs to its end, and what it produced
    reaches the control plane the same way as for a client that stayed. Stopping a turn is
    ``POST /runs/{run_id}/stop``. Refused with ``503`` once shutdown has begun.

    :param allow_unsaved: Proceed even though the previous turn's files have not reached the Git
        remote. The escape hatch from the gate below; the next turn's changes pile on top of the
        unsaved ones, which is a choice for the user to make rather than one to make for them.
    """
    if not settings.is_model_ready():
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Model not ready")
    if not allow_unsaved:
        await _require_previous_turn_saved(runtime)
    lease = await runtime.run_guard.try_acquire()
    if lease is None:
        raise RuntimeBusyError("An Agent run is already in progress.")

    try:
        return await _start_run(runtime, request, release=lease.release)
    except RuntimeClosingError as exc:
        lease.release()
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    except BaseException:
        lease.release()
        raise


@router.get("/runs/{run_id}/stream", dependencies=[Depends(require_bearer)])
async def stream_run(run_id: str, runtime: RuntimeDep) -> StreamingResponse:
    """Attach to the AG-UI event stream of the turn currently in progress.

    Replays every chunk emitted by ``run_id`` from the beginning and follows new ones until the
    turn closes. A client that hangs up stops receiving events and nothing else -- the turn keeps
    running unaffected, the same as on ``POST /runs``.

    :param run_id: The turn to follow. Naming it keeps a late subscriber from attaching to the
        turn after it.
    :return: The open AG-UI event stream, or ``404`` when ``run_id`` is not the turn in progress
        (including one that has already ended).
    """
    active = runtime.runs.get(run_id)
    if active is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such run in progress.")
    return StreamingResponse(
        active.events.subscribe(),
        media_type=active.content_type,
        headers={**active.response_headers, **SSE_RESPONSE_HEADERS},
    )


@router.post("/runs/{run_id}/prompts", dependencies=[Depends(require_bearer)])
async def change_prompt(run_id: str, command: AddPrompt | EditPrompt, runtime: RuntimeDep) -> list[dict[str, Any]]:
    """在当前轮次追加输入、提高消息优先级或撤回消息。"""

    active = runtime.runs.get(run_id)
    if active is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such run in progress.")

    # 追加带附件时先下载到工作区再入队，保证下一次模型请求拿得到本地文件和图片字节。
    if isinstance(command, AddPrompt) and command.attachments:
        await runtime.attachments.ensure([build_prompt_message(command)])

    try:
        changed = await active.control.change_prompt(command)
    except asyncio.QueueFull as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail="Prompt queue full.") from exc

    if changed is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such run in progress.")

    # 消息可能已经投递，修改失败时不能把它重新入队。
    if not changed:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Prompt is no longer available.")

    return active.control.list_prompts()


@router.post("/runs/{run_id}/stop", dependencies=[Depends(require_bearer)])
async def stop_run(run_id: str, runtime: RuntimeDep) -> JSONResponse:
    """Ask the turn in progress to stop, and return without waiting for it to.

    The turn winds down the way a finished one does: its event stream ends with
    ``RUN_FINISHED``, what it had done so far is committed as the conversation's context, and
    its files are committed as an interrupted turn. ``running`` on ``/health`` going false is
    the sign it is over.

    :param run_id: The turn to stop. Naming it is what keeps a late request from stopping the
        turn after it.
    :return: ``202`` while the turn winds down, also for a repeated request; ``404`` when
        ``run_id`` is not the turn in progress, including one that has already ended.
    """
    if not runtime.runs.request_stop(run_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such run in progress.")
    logger.info("run stop requested run_id=%s", run_id)
    return JSONResponse({"run_id": run_id, "stopping": True}, status_code=status.HTTP_202_ACCEPTED)


async def _require_previous_turn_saved(runtime: ConversationRuntime) -> None:
    """Hold the next turn back until the previous one's files are on the Git remote.

    The first version keeps one writer's worth of change in flight at a time: letting a second
    turn edit files whose predecessor has not been saved makes "what does this checkpoint
    contain" a much harder question than it needs to be.

    Refused with the same 409 the run guard uses, because from the client's side both mean "not
    now, try again" -- but with a distinct ``code`` and an explicit way out, since a network
    partition would otherwise make this rule an indefinite lockout rather than a delay.

    :raises HTTPException: 409 when the previous turn is still unsaved after the wait.
    """
    if runtime.saver is None:
        return
    if await runtime.await_workspace_saved(timeout_seconds=settings.GIT_SAVE_WAIT_TIMEOUT_SECONDS):
        return
    status_payload = runtime.saver.status
    logger.warning(
        "refusing a new run: the previous turn is still unsaved after %.0fs (%s)",
        settings.GIT_SAVE_WAIT_TIMEOUT_SECONDS,
        status_payload.state,
    )
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": "workspace_save_pending",
            "message": (
                "The previous turn's files have not reached the Git repository yet. Wait and "
                "retry, or repeat this request with ?allow_unsaved=true to continue without "
                "saving that work first."
            ),
            "workspace": status_payload.as_payload(),
        },
    )


async def _start_run(
    runtime: ConversationRuntime,
    request: Request,
    *,
    release: Callable[[], None],
) -> StreamingResponse:
    """Validate one AG-UI run, start it, and return a response following its events.

    :param release: Hands the run guard back. From the moment the run has started it belongs to
        the run's task, which calls it once the turn is over; until then the caller still owns it.
    :return: The open AG-UI stream.
    """
    context = runtime.context_store.context
    prepared = prepare_run(await request.body(), context, runtime.transcript)
    run_model = _resolve_run_model(runtime, prepared)

    # 额度按轮清零：防的是一轮里反复重试，不是给整个会话设总量。
    runtime.launch_tool.begin_run()
    # 模型 ID 来自用户输入，用 %r 把换行等控制字符转义掉，否则能在日志里伪造出新的一行。
    logger.info(
        "run started run_id=%s conversation_id=%s context_version=%s model=%r",
        prepared.run_id,
        prepared.conversation_id,
        prepared.context_version,
        run_model.model_name if run_model is not None else _get_default_model_id(runtime),
    )
    adapter = await AGUIAdapter.from_request(
        request_with_body(request, prepared.body),
        agent=runtime.agent,
        # 'server' mode attaches `ReinjectSystemPrompt(replace_existing=True)`, which
        # strips every `SystemPromptPart` the history starts the run with. It cannot tell a
        # client's from one an earlier run of this Runtime left there -- `RepoContext` leaves
        # one in the history for each nested AGENTS.md it discovers -- so server mode would
        # silently drop those. The protection it offers is redundant here anyway:
        # `prepare_run` already reduces the request to a single trusted user turn, so no
        # client-supplied system prompt can reach the model.
        manage_system_prompt="client",
        # The adapter drops client file URLs outside this set, and its default (http, https) would
        # drop every attachment reference. prepare_run accepts exactly these three schemes.
        allowed_file_url_schemes=ALLOWED_FILE_URL_SCHEMES,
    )

    # 先把本轮和上下文里引用的附件放进工作区，模型从第一次请求起就能按说明里的路径去读；
    # 换了沙箱时上下文里的附件也在这里补齐。放在写对话记录之前：下载是网络操作，这期间
    # 被取消时还没有任何东西落盘，同一个 run_id 可以原样重试。
    await runtime.attachments.ensure([*context.messages, *adapter.messages])

    opening = await prepare_run_opening(
        prepared=prepared,
        prior_messages=context.messages,
        user_turn_messages=adapter.sanitize_messages(adapter.messages),
        transcript=runtime.transcript,
    )

    recorder = TranscriptRecorder(
        log=runtime.transcript,
        context_store=runtime.context_store,
        conversation_id=prepared.conversation_id,
        run_id=prepared.run_id,
        initial_message_count=opening.initial_message_count,
    )
    control = RunControl(model_id=prepared.model_id)

    # 本轮模型读不了图时一张图也不发：最近几轮的图本来会照发，换了纯文本模型之后发过去只会让
    # 模型调用失败。说明照样给，模型仍知道文件在哪。
    attachment_resolver = AttachmentResolver(
        runtime.attachments, recent_turns=settings.ATTACHMENT_IMAGE_TURNS, send_images=prepared.image_input
    )

    # Set by the agent itself, not inferred from the stop request: a stop that lands as the
    # turn is finishing anyway is a no-op, and that turn did complete.
    cancelled = False

    async def commit_context(result: AgentRunResult[Any]) -> None:
        all_messages = result.all_messages()
        # 并行工具调用 + ask_user_question 暂停时，其他工具的返回在最后一次响应之后落盘、
        # 不会触发下一次 before_model_request，在此补齐写入原始 transcript。
        await recorder.flush_trailing(all_messages)
        # The authoritative end-of-run context: whatever compaction left behind, which
        # is exactly what the next run must be given.
        await runtime.context_store.commit(
            all_messages,
            conversation_id=prepared.conversation_id,
        )

    async def commit_stopped_context(stopped: RunCancelled) -> None:
        nonlocal cancelled
        cancelled = True
        # A stopped turn still happened: its files are on disk, and the next turn's model has
        # to know what it did to them. pydantic-ai has already closed out the tool calls that
        # never returned, so this history can be handed to a model as it is.
        await runtime.context_store.commit(
            stopped.all_messages(),
            conversation_id=prepared.conversation_id,
        )

    async def finish(stream_completed: bool) -> None:
        # 启动失败时可能根本没进入 wrap_run，也要让等待中的请求结束。
        control.close()

        # Local, fast, and deterministic, which is what makes it safe here: this also runs for
        # a turn cancelled outright at shutdown, where a network push could not be relied on
        # to finish. Pushing is the background saver's job.
        await runtime.save_workspace(
            run_id=prepared.run_id,
            conversation_id=prepared.conversation_id,
            completed=stream_completed and not cancelled,
        )
        # Shutting down: the lifespan drains right after this, against the deadline it has left,
        # which a full flush timeout here would overrun.
        if runtime.runs.closing:
            return
        # The barrier makes a normally completed Runtime disposable. A failed flush must still
        # release the guard: local files remain durable and the background replicator keeps
        # retrying, while `/health` exposes that the control plane is behind.
        if not await runtime.flush_replication():
            logger.warning(
                "releasing the run guard while the control plane is still behind; "
                "this Runtime is not safe to discard yet"
            )

    usage_limits, limit_warning = build_run_usage_limits()
    run_capabilities: list[AbstractCapability[Any]] = [recorder, control, attachment_resolver]
    if limit_warning is not None:
        run_capabilities.append(limit_warning)

    events = adapter.run_stream(
        message_history=opening.message_history,
        deferred_tool_results=prepared.deferred_tool_results,
        conversation_id=prepared.conversation_id,
        run_id=prepared.run_id,
        # None 时 pydantic-ai 用 agent 构造时的默认模型。
        model=run_model,
        usage_limits=usage_limits,
        capabilities=run_capabilities,
        on_complete=commit_context,
        on_cancel=commit_stopped_context,
    )
    if opening.opening_ui_events:
        events = inject_after_run_started(events, opening.opening_ui_events)

    events = record_ui_events(
        events,
        log=runtime.ui_events,
        run_id=prepared.run_id,
        user_prompt_ids=control.user_prompt_ids,
        prompt_attachments=control.prompt_attachments,
    )
    encoder = adapter.build_event_stream()

    async def end_with_error(message: str) -> str:
        event = RunErrorEvent(message=message)
        # Stored as well as streamed: a client that reconnects replays the log, and the control
        # plane renews the Runtime on a run's last event. Best effort, because the stream most
        # likely broke on this very log, and the subscribers still deserve their final event.
        try:
            await record_ui_event(event, log=runtime.ui_events, run_id=prepared.run_id)
        except Exception:  # noqa: BLE001
            logger.exception("the error ending run %s could not be stored", prepared.run_id)
        return encoder.encode_event(event)

    run = runtime.runs.start(
        run_id=prepared.run_id,
        control=control,
        events=encoder.encode_stream(events),
        finish=finish,
        release=release,
        record_error=end_with_error,
        content_type=encoder.content_type,
        response_headers=encoder.response_headers,
    )
    return StreamingResponse(
        run.events.subscribe(),
        media_type=run.content_type,
        headers={**run.response_headers, **SSE_RESPONSE_HEADERS},
    )


def _resolve_run_model(runtime: ConversationRuntime, prepared: PreparedRun) -> Model | None:
    """Return the model this turn asked for, or None to run it on the default model."""
    if prepared.model_id is None:
        return None

    # 第二道防线：控制面在 direct 下本来就不发 modelId。direct 的钥匙只对那一个内置模型有效，
    # fake 是脚本，按 ID 换都没有意义；照单全收会让用户以为换了模型，实际还是原来那个。
    if settings.model_mode() != settings.ModelMode.GATEWAY:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="forwardedProps.modelId is only accepted when the model is called through the gateway.",
        )

    return build_run_model(runtime.agent.model, prepared.model_id)


def _get_default_model_id(runtime: ConversationRuntime) -> str:
    """ID of the model a turn without modelId runs on, for the logs."""
    default = runtime.agent.model
    return default.model_name if isinstance(default, Model) else str(default)


def _drain(log: AppendLog, since: int, limit: int) -> JSONResponse:
    """Return one page of an append-only channel, plus the cursor to resume from."""
    if since < 0:
        raise HTTPException(status_code=422, detail="since must be a non-negative integer.")
    if not 1 <= limit <= settings.MAX_DRAIN_LIMIT:
        raise HTTPException(
            status_code=422,
            detail=f"limit must be between 1 and {settings.MAX_DRAIN_LIMIT}.",
        )
    try:
        records = log.read_since(since, limit)
    except AppendLogError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return JSONResponse(
        {
            "since": since,
            "last_seq": log.last_seq,
            "records": log.dump(records),
        }
    )
