"""登记远端检查点，异步生成并分发可发布版本的变更说明。"""

import asyncio
import logging
from typing import TYPE_CHECKING

from app_spark_agent.server.checkpoint_summary import (
    SummaryFailureReason,
    SummaryResult,
    extract_turn_text,
    generate_summary,
    generate_summary_result,
)

if TYPE_CHECKING:
    from pydantic_ai.models import Model

    from app_spark_agent.control_plane import ControlPlaneClient
    from app_spark_agent.git import Checkpoint, GitWorkspace
    from app_spark_agent.state import ContextStore, ConversationContext

logger = logging.getLogger(__name__)

__all__ = ["CheckpointPublisher", "generate_summary"]


class CheckpointPublisher:
    """向控制面登记检查点，登记完成后独立处理摘要。"""

    def __init__(
        self,
        control_plane: ControlPlaneClient,
        workspace: GitWorkspace,
        context_store: ContextStore,
        model: Model | str | None,
    ) -> None:
        self.control_plane = control_plane
        self.workspace = workspace
        self.context_store = context_store
        self.model = model
        self._tasks: set[asyncio.Task[None]] = set()

    async def report(self, checkpoint: Checkpoint) -> None:
        """只等待检查点登记，摘要不参与保存确认和推送重试。"""

        await self.control_plane.put_checkpoint(
            {
                "commit": checkpoint.commit,
                "tag": checkpoint.tag,
                "run_id": checkpoint.run_id,
                "context_version": checkpoint.context_version,
                "completed": checkpoint.completed,
                "summary_status": "generating" if checkpoint.completed else "unavailable",
            }
        )

        # 中断的检查点只能恢复工作区。完整版本则固定本轮上下文，后台任务不读后续会话或 HEAD。
        if checkpoint.completed:
            task = asyncio.create_task(self._summarize(checkpoint, self.context_store.context))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _summarize(self, checkpoint: Checkpoint, context: ConversationContext) -> None:
        commit = checkpoint.commit
        # 兜底捕获提取与生成全过程，避免意外异常让后台任务退出、版本卡在 generating。
        try:
            turn, extract_reason = extract_turn_text(context, checkpoint)
            if extract_reason is not None:
                result = SummaryResult(summary=None, failure_reason=extract_reason, attempts=0)
            else:
                result = await generate_summary_result(self.model, turn)
        except Exception as exc:  # noqa: BLE001
            logger.warning("summary unexpected error commit=%s error=%s", commit, type(exc).__name__)
            result = SummaryResult(summary=None, failure_reason=SummaryFailureReason.MODEL_ERROR, attempts=0)

        summary = result.summary
        if summary is None:
            # 只记录提交号、原因、尝试次数和输出长度，不把用户输入原文写进日志。
            logger.warning(
                "summary unavailable commit=%s reason=%s attempts=%d output_length=%d",
                commit,
                result.failure_reason,
                result.attempts,
                result.output_length,
            )
        elif result.attempts > 1:
            logger.info("summary generated after retry commit=%s attempts=%d", commit, result.attempts)

        # 两边的写入互不依赖：控制面回写失败时仍然尝试把有效摘要带到 Forgejo。
        try:
            await self.control_plane.put_checkpoint_summary(commit, summary)
        except Exception:
            logger.warning("could not report the summary for %s", commit, exc_info=True)

        if summary:
            try:
                await asyncio.to_thread(self.workspace.push_commit_note, commit, summary)
            except Exception:
                logger.warning("could not push the Git note for %s", commit, exc_info=True)

    async def aclose(self) -> None:
        """关闭时取消未完成的旁路任务，控制面会将未收到结果的版本降级为无摘要。"""

        # 控制面连接池在此之后关闭，不能再让任务发起新的请求。
        for task in self._tasks:
            task.cancel()

        await asyncio.gather(*self._tasks, return_exceptions=True)
