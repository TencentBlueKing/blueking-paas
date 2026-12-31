import { computed, reactive, ref, watch } from 'vue';
import { defineStore } from 'pinia';
import Message from '@/common/message';
import { createAnswerRunRequest, createStartRunRequest } from '@/common/model-catalog';
import type {
  ChatAttachment,
  ChatMessage,
  ChatSendLifecycle,
} from '@/components/project/interaction/types';
import { MAX_ATTACHMENT_COUNT } from '@/components/project/interaction/attachment';
import { toAttachmentBlock } from '@/components/project/interaction/message-attachment';
import { usePageVisibility } from '@/composables/use-page-visibility';
import {
  buildConversationAttachmentUrl,
  changeConversationPrompt,
  closeConversation,
  createConversation,
  getConversation,
  getProjectIntRenaming,
  listConversations,
  listHistory,
  listUiEvents,
  startConversationPreview,
  startConversationRun,
  stopConversationRun,
  streamConversationRun,
} from '@/http/api';
import {
  PromptEditAction,
  PromptPriority,
  type AskUserResponseInput,
  type ConversationHistoryRecord,
  type ConversationHistoryResponse,
  type ConversationResponse,
  type DeliveryHint,
  type PendingQuestion,
  type ProjectIntRenamingResponse,
  type PromptCommand,
  type QueuedPrompt,
  type QueuedPromptAttachment,
  type RuntimeStateResponse,
  type StartRunRequest,
} from '@/http/types';
import { ApiErrorCode, isApiError } from '@/http/error-codes';
import RequestError from '@/http/fetch/request-error';
import type { AgUiApplyContext } from '@/services/agent/ag-ui';
import {
  appendRunError,
  appendUserMessage,
  applyAgUiEvent,
  collectPendingAskUsers,
  createApplyContext,
  currentTurnAssistant,
  getRecordSeq,
  hydratePendingAskUsers,
  markRunStopped,
  messageHasContent,
  readSseEvents,
  unwrapUiRecord,
} from '@/services/agent/ag-ui';
import { ASK_USER_TOOL_NAME } from '@/services/agent/ask-user';
import { useModelCatalogStore } from '@/store/model-catalog';

export type ProjectStatus = 'idle' | 'thinking' | 'streaming';
export type ProjectIntRenamingStatus = 'idle' | ProjectIntRenamingResponse['status'];

// 打断重发由前端串联停止和发送，不属于 Runtime 的队列优先级。
export const REPLACE_PROMPT = 'replace';

type VisibilityRecovery = {
  kind: 'incremental';
} | {
  kind: 'interrupted-run';
  projectId: string;
  conversationNumber: number;
  runGeneration: number;
  seqBeforeRun: number;
  terminalRunError: boolean;
};

const PREPARING_RUNTIME_TEXT = '正在准备运行环境…';
const RUNTIME_STREAM_ERROR_PREFIX = 'The Agent Runtime stopped responding:';
// Runtime 暂未提供结构化错误码。只把当前已知的模型请求错误识别为明确终态；
// 其他 RUN_ERROR 保守地按断流恢复，避免漏掉仍在后台执行并入库的后续事件。
const STATUS_CODE_RUN_ERROR_PATTERN = /^status_code:\s*\d+\b/;
/** 回复进行中，历史是分批入库的。两秒补一次，能跟上已经写进来的字，又不会把接口打满。 */
const CATCH_UP_INTERVAL_MS = 2000;
/** 追赶接口连续失败这么多次就停，并把输入框放开。成功一次就重新计数。 */
const MAX_CATCH_UP_FAILURES = 3;
/** 附着到进行中实时流连续半路断开这么多次后，改走轮询补历史，避免在异常代理下无限重连。 */
const MAX_ATTACH_STREAM_FAILURES = 3;
const MAX_QUEUED_PROMPTS = 10;
const PENDING_PROMPT_PREFIX = 'pending-';
const INT_RENAMING_POLL_INTERVAL_MS = 2000;
const INT_RENAMING_MAX_DURATION_MS = 30000;
const READ_ONLY_WORKSPACE_TOOLS = new Set([
  'read_file',
  'list_directory',
  'file_info',
  'find_files',
  'search_files',
  'check_command',
  'read_app_log',
  ASK_USER_TOOL_NAME,
]);

const isDeliverySending = (hint?: DeliveryHint | null) => hint === 'sending';

const createId = () => `msg-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
const toolMayMutateWorkspace = (name: unknown) => {
  const normalized = String(name || '');
  return Boolean(normalized) && !READ_ONLY_WORKSPACE_TOOLS.has(normalized);
};

export const useProjectStore = defineStore('project', () => {
  const modelCatalogStore = useModelCatalogStore();
  const pageVisible = usePageVisibility();
  const projectId = ref('');
  const projectName = ref('');
  const intRenamingStatus = ref<ProjectIntRenamingStatus>('idle');
  const conversationNumber = ref<number | null>(null);
  const conversationId = ref('');
  const isLive = ref(true);
  // 项目当前活跃会话的编号，与「正在看的会话」是两件事：翻看归档时后者会变，前者不变，
  // 于是才有地方可回。
  const liveNumber = ref<number | null>(null);
  const uiEventSeq = ref(0);
  const running = ref(false);
  /** 正在跑的那一轮的 ID，停止时要点名它。直播时取自 RUN_STARTED，其余时候取自会话状态。 */
  const runId = ref<string | null>(null);
  const draft = ref('');
  // 停轮、报错或入队被拒时退回给输入框的已上传附件；由 ChatComposer 消费并放回预览区。
  const restoredDraftAttachments = ref<QueuedPromptAttachment[]>([]);
  const serverQueuedPrompts = ref<QueuedPrompt[]>([]);
  // 运行环境还没就绪（没有 runId）时暂存在本地的排队输入；拿到 runId 后按序补发给 Runtime。
  const pendingPrompts = ref<QueuedPrompt[]>([]);
  // 接口在途时先乐观展示的新增项，消除点击发送/引导后的短暂空白感；响应回来后由服务端列表替换。
  const optimisticPrompts = ref<QueuedPrompt[]>([]);
  const queuedPrompts = computed(() => [
    ...serverQueuedPrompts.value,
    ...pendingPrompts.value,
    ...optimisticPrompts.value,
  ]);
  const changingPrompt = ref(false);
  let pendingPromptSeq = 0;
  let flushingPendingPrompts = false;
  // 断线重连仍是同一会话，只有离开会话才清掉正在编辑的内容。
  watch(conversationId, () => {
    draft.value = '';
    restoredDraftAttachments.value = [];
    serverQueuedPrompts.value = [];
    pendingPrompts.value = [];
    optimisticPrompts.value = [];
    changingPrompt.value = false;
    pendingStop = null;
  }, { flush: 'sync' });
  /** 上一轮通过 ask_user_question 暂停后挂起、等待用户回答的问题。 */
  const pendingQuestions = ref<PendingQuestion[]>([]);
  const hasPendingQuestions = computed(() => pendingQuestions.value.length > 0);
  /** 本页发出的这一轮还没被 Runtime 接受（多半在准备运行环境），这时还没有 run ID 可点名。 */
  const awaitingRunStart = ref(false);
  /** 已经请求停止，等这一轮收尾。回到空闲就清掉，见下面对 status 的 watch。 */
  const stopping = ref(false);
  /**
   * 按停止或打断重发时这一轮还没有 run ID（还没被 Runtime 接受），请求还没发出去。哪条路先拿到 run ID
   * 就由哪条路补发：直播的 RUN_STARTED，或者 SSE 中断后按会话状态恢复时的 applyState。
   * 回到空闲就清掉：要么这一轮已经结束，要么换了会话。
   */
  let pendingStop: {
    projectId: string;
    number: number;
    replace?: { content: string; attachments?: ChatAttachment[]; modelId?: string };
  } | null = null;
  const replicationPending = ref(false);
  // 下一轮能不能直接用现有运行环境；不能时，发消息后要先等运行环境准备好。
  const runtimeReady = ref(false);
  const entering = ref(false);
  /** 进入会话时发出的「拉起预览」请求还没回来。要先拉 Runtime、恢复工作区，可能要几十秒。 */
  const previewStarting = ref(false);
  /** 每回来一次「拉起预览」就加一。预览面板据此重新问状态：之前那次可能在 Runtime 起来前就问完停了。 */
  const previewStartSeq = ref(0);
  const messages = ref<ChatMessage[]>([]);
  const status = ref<ProjectStatus>('idle');
  /** 本轮由 Runtime 明确以 RUN_ERROR 结束；预览不应把失败误当成代码更新并重载 iframe。 */
  const runEndedWithError = ref(false);
  /** 失败前有修改型工具真正返回过，最终预览同步后需要重载 iframe。 */
  const failedRunMayHaveChangedWorkspace = ref(false);
  /** 普通 RUN_ERROR 完成状态与游标校准后递增，预览据此强制做一次最终状态查询。 */
  const failedRunPreviewSyncSeq = ref(0);
  /** RUN_ERROR 后核对服务端状态期间保持输入框锁定，但不把状态拨回 thinking 触发预览轮询。 */
  const settlingRunError = ref(false);
  /** 最新一条后台预写消息的只读发送提示（sending / unconfirmed / null）。 */
  const deliveryHint = ref<DeliveryHint | null>(null);
  // 首页刚创建项目跳转过来时的轻量提示：只用来定位首会话与启动顶部自动命名轮询。
  // 首条消息由服务端同事务落库并在后台发出，不再靠前端内存保存或补发用户需求。
  const createdProjectHint = ref<{
    projectId: string;
    conversationNumber: number;
  } | null>(null);
  // 取更早一页历史用的游标，null 表示已经翻到会话开头（或者还没拉过第一页）。
  const historyCursor = ref<string | null>(null);
  const loadingEarlier = ref(false);
  /** 每次切换/重置会话递增，用来作废在途的 `loadEarlierHistory` 请求，避免旧请求污染新会话。 */
  let earlierLoadGeneration = 0;
  /** 附着实时流已完整回放的 run ID；翻看更早历史页时若遇到该轮残留事件则跳过，防止重复显示。 */
  let skippedHistoryRunId: string | null = null;

  const resetEarlierHistoryState = () => {
    earlierLoadGeneration += 1;
    historyCursor.value = null;
    loadingEarlier.value = false;
    skippedHistoryRunId = null;
  };
  const busy = computed(() => status.value !== 'idle' || entering.value || settlingRunError.value || changingPrompt.value);
  /**
   * 眼前这一轮能不能停。只剩回写（`replication_pending`）时这一轮已经跑完，没有可停的。
   * 还在等 Runtime 接受时也算能停：先记下，拿到 run ID 再发，见 :func:`stopRun`。
   */
  const canStop = computed(() => (
    status.value !== 'idle'
    && !changingPrompt.value
    && !entering.value
    && isLive.value
    && !stopping.value
    && (runId.value != null || awaitingRunStart.value)
  ));
  // 准备运行环境期间也允许先在本地排队、编辑或打断重发，拿到 run ID 后再按序补发，与 canStop 一致。
  const canPrompt = computed(() => canStop.value);
  /** 还有更早的历史可以往前翻。 */
  const hasEarlierHistory = computed(() => historyCursor.value !== null);
  /** 正在翻看归档：会话已经结束，只能读，发不出新的一轮对话。 */
  const viewingArchive = computed(() => conversationNumber.value != null && !isLive.value);
  /** 归档看完之后能不能回到当前对话——上一次新建失败过的话，项目里可能根本没有活跃会话。 */
  const canReturnToLive = computed(() => (
    liveNumber.value != null && liveNumber.value !== conversationNumber.value
  ));

  let applyCtx = createApplyContext(messages.value);

  const resolveAgUiAttachmentUrl = (attachmentId: string) => (
    projectId.value && conversationNumber.value !== null
      ? buildConversationAttachmentUrl(projectId.value, conversationNumber.value, attachmentId)
      : ''
  );

  const toQueuedPromptAttachments = (items: ChatAttachment[] = []): QueuedPromptAttachment[] => (
    items
      .filter((item): item is ChatAttachment & { attachmentId: string } => Boolean(item.attachmentId))
      .map(item => ({
        id: item.attachmentId,
        filename: item.name,
        mime_type: item.mimeType || (item.kind === 'image' ? 'image/png' : 'application/octet-stream'),
        size: item.size,
        url: item.url || resolveAgUiAttachmentUrl(item.attachmentId) || undefined,
      }))
  );

  const appendRestoredAttachments = (items: QueuedPromptAttachment[]) => {
    if (!items.length) return;
    const seen = new Set(restoredDraftAttachments.value.map(item => item.id));
    const additions = items.filter(item => !seen.has(item.id));
    if (additions.length) {
      restoredDraftAttachments.value = [...restoredDraftAttachments.value, ...additions];
    }
  };

  const consumeRestoredDraftAttachments = (): QueuedPromptAttachment[] => {
    if (!restoredDraftAttachments.value.length) return [];
    const items = restoredDraftAttachments.value;
    restoredDraftAttachments.value = [];
    return items;
  };

  const restorePromptsToDraft = (items: QueuedPrompt[]) => {
    if (!items.length) return;
    draft.value = [draft.value, ...items.map(item => item.content)].filter(Boolean).join('\n');
    appendRestoredAttachments(items.flatMap(item => item.attachments ?? []));
  };

  // 停下的一轮和正常结束的一轮走同一条收尾路线，最后都回到空闲；切走、重置也都会先回到空闲。
  // 用 sync：同一个 tick 里 idle 之后紧接着又进了下一轮时，不能漏掉这一次。
  watch(status, (value) => {
    if (value === 'idle') {
      stopping.value = false;
      const pending = pendingStop;
      pendingStop = null;
      if (
        pending?.replace
        && pending.projectId === projectId.value
        && pending.number === conversationNumber.value
      ) {
        draft.value = [draft.value, pending.replace.content].filter(Boolean).join('\n');
        appendRestoredAttachments(toQueuedPromptAttachments(pending.replace.attachments));
      }
      // 还没拿到 run ID 就已结束或失败时，把本地暂存的排队输入放回草稿；正在补发中则由补发流程兜底。
      if (!flushingPendingPrompts && pendingPrompts.value.length) {
        const items = pendingPrompts.value;
        pendingPrompts.value = [];
        restorePromptsToDraft(items);
      }
    }
  }, { flush: 'sync' });

  let enterToken = 0;
  // 只认最后一次「拉起预览」：换了会话再回来的旧请求，不能把新会话的标记清掉。
  let previewStartGeneration = 0;
  // 还没返回的那次「拉起预览」请求。和代数分开记：切走再回来时界面已经不认它，但它在后端还在
  // 拉 Runtime，发消息照样要等它。
  let previewStartInFlight: { projectId: string; number: number; done: Promise<void> } | null = null;
  // 正在读的那一轮 SSE。切项目、换会话都会把消息列表换掉，不中断的话后续事件会写进新列表。
  // 后端这一轮不靠这条连接：abort、刷新页面、网络中断都只让当前页面停止读取，这一轮在 Runtime 里
  // 照常跑完；切回来优先重新附着到实时流，不可附着时再回退到轮询补已入库的内容。
  let liveRunAbort: AbortController | null = null;
  /** 正在通过 GET /runs/{id}/stream/ 附着回放的 run ID；期间 uiEventSeq 停在本轮之前，禁止按游标补增量。 */
  let attachedRunId: string | null = null;
  let liveRunGeneration = 0;
  // 附着到的实时流若反复半路断开，超过上限后改走轮询兜底，避免在异常代理下无限重连。
  let consecutiveAttachFailures = 0;
  const isLiveStreamActive = () => liveRunAbort != null || attachedRunId != null;
  // 切进一个正在回复的会话时，靠轮询把已经入库的新内容补上。离开或这一轮落定后必须停。
  let catchUpTimer: ReturnType<typeof setTimeout> | null = null;
  let catchUpGeneration = 0;
  // 从定时器等待开始，到状态及事件请求全部结束为止都算活跃，避免请求在途时因 timer 为空而漏记恢复。
  let catchUpActive = false;
  // 普通追赶可以从当前游标继续；中断的 SSE 必须按历史重画，否则会把已经展示的增量再追加一次。
  let visibilityRecovery: VisibilityRecovery | null = null;
  let intRenamingGeneration = 0;

  const pauseIncrementalCatchUp = () => {
    // 中断 SSE 的全量恢复优先级更高，不能被普通追赶覆盖。
    if (visibilityRecovery?.kind !== 'interrupted-run') {
      visibilityRecovery = { kind: 'incremental' };
    }
  };

  const stopCatchUp = () => {
    catchUpGeneration += 1;
    catchUpActive = false;
    if (catchUpTimer != null) {
      clearTimeout(catchUpTimer);
      catchUpTimer = null;
    }
  };

  const cancelLiveRun = () => {
    liveRunGeneration += 1;
    liveRunAbort?.abort();
    liveRunAbort = null;
    attachedRunId = null;
    awaitingRunStart.value = false;
  };

  const syncApplyCtx = () => {
    applyCtx.messages = messages.value;
  };

  /** 换了一段要渲染的消息，事件里那些认 id 的索引（消息、工具调用、思考）得跟着清掉。 */
  const resetApplyCtx = () => {
    applyCtx = createApplyContext(messages.value);
  };

  const markCreatedProject = (id: string, number: number) => {
    createdProjectHint.value = id && Number.isInteger(number) && number > 0
      ? { projectId: id, conversationNumber: number }
      : null;
  };

  const consumeCreatedProject = (id: string) => {
    const hint = createdProjectHint.value;
    createdProjectHint.value = null;
    return hint?.projectId === id ? hint : null;
  };

  const setProjectName = (id: string, name: string) => {
    if (id === projectId.value && name) projectName.value = name;
  };

  /**
   * 仅在「从第一句话创建项目」后调用。任务结束或 30 秒后静默停止；
   * 用户已手动改名时，页面上的名称不再是占位项目 ID，因此不会被 AI 结果覆盖。
   */
  const pollProjectIntRenaming = async (id: string) => {
    const generation = intRenamingGeneration;
    const deadline = Date.now() + INT_RENAMING_MAX_DURATION_MS;
    intRenamingStatus.value = 'pending';
    while (Date.now() < deadline) {
      if (generation !== intRenamingGeneration || projectId.value !== id) return;
      let result: ProjectIntRenamingResponse;
      try {
        result = await getProjectIntRenaming(id);
      } catch {
        if (generation === intRenamingGeneration && projectId.value === id) {
          intRenamingStatus.value = 'idle';
        }
        return;
      }
      if (generation !== intRenamingGeneration || projectId.value !== id) return;
      if (result.status === 'completed') {
        if (
          result.name
          && (!projectName.value || projectName.value === id || projectName.value === result.name)
        ) {
          projectName.value = result.name;
          intRenamingStatus.value = 'completed';
        } else {
          intRenamingStatus.value = 'idle';
        }
        return;
      }
      if (result.status === 'failed') {
        intRenamingStatus.value = 'failed';
        return;
      }
      const remaining = deadline - Date.now();
      if (remaining <= 0) {
        intRenamingStatus.value = 'idle';
        return;
      }
      await new Promise(resolve => setTimeout(
        resolve,
        Math.min(INT_RENAMING_POLL_INTERVAL_MS, remaining),
      ));
    }
    if (generation === intRenamingGeneration && projectId.value === id) {
      intRenamingStatus.value = 'idle';
    }
  };

  /**
   * 请求停止给定的一轮。失败时把按钮放开，好让用户再试；这一轮已经结束则不算失败。
   */
  const requestStop = async (targetRunId: string) => {
    const targetProjectId = projectId.value;
    const targetNumber = conversationNumber.value;
    if (!targetProjectId || targetNumber == null) return;
    const stillThisRun = () => (
      projectId.value === targetProjectId
      && conversationNumber.value === targetNumber
      && runId.value === targetRunId
    );
    try {
      await stopConversationRun(targetProjectId, targetNumber, targetRunId);
    } catch (error) {
      // 已经跑完了，要的本来就是它不再跑。收尾照常交给 SSE 或轮询。
      if (isApiError(error, ApiErrorCode.RUN_NOT_RUNNING) || !stillThisRun()) return;
      stopping.value = false;
      Message({ theme: 'error', message: error instanceof Error ? error.message : '停止失败' });
    }
  };

  /** 有待补发的停止（或打断重发）、并且已经知道这一轮的 run ID 时，把请求发出去。 */
  const flushPendingStop = () => {
    const pending = pendingStop;
    if (!pending || !runId.value) return;
    pendingStop = null;
    // 换过会话的话，记下的停止属于上一段会话，眼前这一轮不是用户要停的那一轮。
    if (pending.projectId !== projectId.value || pending.number !== conversationNumber.value) return;
    if (pending.replace) {
      void replaceRunningPrompt(
        pending.projectId,
        pending.number,
        runId.value,
        pending.replace.content,
        pending.replace.attachments ?? [],
        pending.replace.modelId,
        enterToken,
      );
      return;
    }
    void requestStop(runId.value);
  };

  const applyQueue = (items: QueuedPrompt[]) => {
    // 投递事件可能抢在 HTTP 响应前到达，已画到对话中的消息不能再排一次。
    serverQueuedPrompts.value = items.filter(item => !applyCtx.byId.has(item.id));
  };

  const applyState = (state: RuntimeStateResponse, options?: { syncEventSeq?: boolean }) => {
    conversationNumber.value = state.number;
    conversationId.value = state.conversation_id;
    isLive.value = state.is_live;
    running.value = state.running;
    runId.value = state.run_id ?? null;
    applyQueue(state.queued_prompts ?? []);
    pendingQuestions.value = state.pending_questions ?? [];
    if (pendingQuestions.value.length) {
      hydratePendingAskUsers(messages.value, pendingQuestions.value);
    }
    replicationPending.value = state.replication_pending;
    runtimeReady.value = state.runtime_ready;
    deliveryHint.value = state.delivery_hint ?? null;
    if (!isLiveStreamActive()) {
      awaitingRunStart.value = isDeliverySending(state.delivery_hint);
    }
    // 直播的 SSE 在 RUN_STARTED 之前断了，按停止或排队时没能点名的那一轮要靠这里拿到的 run ID 补发。
    flushPendingStop();
    void flushPendingPrompts();
    // 顺手校准「哪个会话是活跃的」。反过来那一支同样重要：我们记着的那个会话被读出来是已结束
    // 的，说明它在别处（另一个标签页、后端回收）被归档了，这里必须忘掉它，否则「返回当前会话」
    // 会指向一个只读的归档。
    if (state.is_live) {
      liveNumber.value = state.number;
    } else if (liveNumber.value === state.number) {
      liveNumber.value = null;
    }
    // 追赶进行中的回复时不能在这里把游标拨到最新：后面还要按旧游标把新事件补进对话框。
    if (options?.syncEventSeq !== false && state.ui_event_seq > uiEventSeq.value) {
      uiEventSeq.value = state.ui_event_seq;
    }
  };

  const reset = () => {
    stopCatchUp();
    visibilityRecovery = null;
    cancelLiveRun();
    consecutiveAttachFailures = 0;
    intRenamingGeneration += 1;
    enterToken += 1;
    projectId.value = '';
    projectName.value = '';
    intRenamingStatus.value = 'idle';
    conversationNumber.value = null;
    conversationId.value = '';
    isLive.value = true;
    liveNumber.value = null;
    uiEventSeq.value = 0;
    running.value = false;
    runId.value = null;
    restoredDraftAttachments.value = [];
    serverQueuedPrompts.value = [];
    pendingPrompts.value = [];
    optimisticPrompts.value = [];
    changingPrompt.value = false;
    pendingStop = null;
    pendingQuestions.value = [];
    awaitingRunStart.value = false;
    replicationPending.value = false;
    runtimeReady.value = false;
    entering.value = false;
    previewStartGeneration += 1;
    previewStarting.value = false;
    status.value = 'idle';
    runEndedWithError.value = false;
    failedRunMayHaveChangedWorkspace.value = false;
    failedRunPreviewSyncSeq.value = 0;
    settlingRunError.value = false;
    deliveryHint.value = null;
    resetEarlierHistoryState();
    messages.value = [];
    resetApplyCtx();
  };

  /**
   * 把一条事件的作用落到界面上。
   *
   * `trackStatus` 只在直播（一轮对话的 SSE 流）时为真。回放历史必须传 false：入库的事件是「发生
   * 过什么」的记录，不是「此刻在发生什么」，用它推 `status` 会让一条尾巴不完整的历史（Runtime
   * 还没回写最后一批事件、进程被回收、上一轮被打断）把界面永久钉在「正在回复」上，输入框和右上
   * 角两个按钮跟着一起灰掉，刷新也没用——因为回放的还是同一段历史。眼下这一刻到底有没有在跑，
   * 由会话状态里的 `running` 说，见 :func:`bindConversation`。
   *
   * `ctx` 必须显式传：回放更早的一页历史用的是一个独立的 ctx（见 `replayHistoryPage`），而
   * `progress` / `errorText` 都是接在「这一段最后一轮的助手消息」上的，认错 ctx 就会把更早那一页
   * 的进度文字写到当前这一轮的气泡里。
   */
  const applyResult = (
    ctx: AgUiApplyContext,
    result: ReturnType<typeof applyAgUiEvent>,
    { trackStatus = true }: { trackStatus?: boolean } = {},
  ) => {
    if (trackStatus && result.status) status.value = result.status;
    if (result.deliveredPromptId && ctx === applyCtx) {
      serverQueuedPrompts.value = serverQueuedPrompts.value.filter(item => item.id !== result.deliveredPromptId);
    }
    // 已确认停轮或模型报错时，未投递输入放回草稿。单纯断流要等重连，不能重复发送。
    if (trackStatus && (result.stopped || runEndedWithError.value)) {
      if (serverQueuedPrompts.value.length) {
        restorePromptsToDraft(serverQueuedPrompts.value);
        serverQueuedPrompts.value = [];
      }
      if (!flushingPendingPrompts && pendingPrompts.value.length) {
        const items = pendingPrompts.value;
        pendingPrompts.value = [];
        restorePromptsToDraft(items);
      }
    }
    const assistant = currentTurnAssistant(ctx.messages);
    if (assistant && result.progress !== undefined) {
      assistant.progress = result.progress;
    }
    if (result.errorText) appendRunError(ctx, result.errorText);
    if (result.stopped) markRunStopped(ctx);
  };

  const advanceUiEventSeq = (seq: number | null | undefined) => {
    const value = Number(seq);
    if (Number.isFinite(value) && value > uiEventSeq.value) {
      uiEventSeq.value = value;
    }
  };

  const UI_EVENT_PAGE_LIMIT = 30;

  /**
   * 把一页展示历史回放成消息，落到给定的 ctx 上。
   *
   * ignoreUser 跳过轮首已有 user_message 的输入，同轮插话由投递快照定位。
   */
  const replayHistoryPage = (ctx: AgUiApplyContext, records: ConversationHistoryRecord[]) => {
    for (const record of records) {
      if (record.user_message) {
        appendUserMessage(ctx, record.user_message);
        continue;
      }
      if (!record.ui_event) continue;
      applyResult(
        ctx,
        applyAgUiEvent(ctx, record.ui_event, {
          ignoreUser: true,
          resolveAttachmentUrl: resolveAgUiAttachmentUrl,
        }),
        { trackStatus: false },
      );
    }
  };

  /**
   * 把拉回来的最新一页历史写入当前会话并校准游标、分页锚点与挂起提问卡片。
   *
   * 附着到进行中的实时流时传入 `skipUiEventsForRunId`：SSE 会从该轮首条事件起完整回放，跳过库里
   * 已回写的那一截 `ui_event` 避免重复渲染，同时保留该轮的用户输入（`user_message`）与之前轮次。
   * 服务端按 `exclude_run_id` 返回时 `data.last_seq` 已是该轮开始前的权威水位；若收到未过滤的响应，
   * 则以该轮在页内最早一条事件的 `seq - 1` 兜底，避免被本轮期间插入的异构事件（如 `app.launched`）抬高水位。
   */
  const applyHistoryPage = (
    data: ConversationHistoryResponse,
    { skipUiEventsForRunId }: { skipUiEventsForRunId?: string } = {},
  ): number => {
    // 先独立回放，再一次替换列表和事件索引。索引里要保存响应式对象，后续 SSE 才能继续更新气泡。
    const next = createApplyContext(reactive<ChatMessage[]>([]));
    const records = data.records || [];
    if (skipUiEventsForRunId) {
      skippedHistoryRunId = skipUiEventsForRunId;
      let minActiveSeq: number | null = null;
      const priorRecords: ConversationHistoryRecord[] = [];
      for (const record of records) {
        if (record.ui_event?.run_id === skipUiEventsForRunId) {
          const seq = getRecordSeq(record.ui_event);
          if (seq != null && (minActiveSeq == null || seq < minActiveSeq)) {
            minActiveSeq = seq;
          }
          continue;
        }
        priorRecords.push(record);
      }
      replayHistoryPage(next, priorRecords);
      const seqBeforeRun = minActiveSeq != null
        ? Math.max(0, minActiveSeq - 1)
        : (Number.isFinite(data.last_seq) ? data.last_seq : 0);
      uiEventSeq.value = seqBeforeRun;
    } else {
      skippedHistoryRunId = null;
      replayHistoryPage(next, records);
      // 水位取响应里的 `last_seq`，而不是本页最后一条事件的 seq：本页一定读到了频道末尾（它没有上
      // 界），而「频道到哪了」是频道自己的事，一并给出来就省掉一次额外的状态查询。
      advanceUiEventSeq(data.last_seq);
    }
    historyCursor.value = data.next_cursor;
    if (pendingQuestions.value.length) {
      hydratePendingAskUsers(next.messages, pendingQuestions.value);
    }
    applyCtx = next;
    messages.value = next.messages;
    return uiEventSeq.value;
  };

  /**
   * 回放会话**最新**的一页展示历史。
   *
   * 轮首的用户输入单独存储，只有 history 会把它和事件按对话顺序合并。
   *
   * 只拉一页，更早的由 `loadEarlierHistory` 按需往前取：一个长会话里 `TOOL_CALL_ARGS` 事件带着完
   * 整的工具参数（write_file 的参数就是整份文件），全量拉的代价跟对话长度成正比，而用户一打开只
   * 看得到最后几轮。
   *
   * 这一页用的是共享的 `applyCtx`，不是独立的：接下来直播过来的事件要按 id 认回这一页尾巴上那条
   * 还没说完的助手消息。
   */
  const pullHistory = async (still?: () => boolean): Promise<boolean> => {
    if (!projectId.value || conversationNumber.value == null) return false;
    const project = projectId.value;
    const number = conversationNumber.value;
    const data = await listHistory(project, number);
    // 请求在路上时可能已经切到别的项目，或同一项目又打开了一次。这份历史属于上一段，不能写进去。
    if (projectId.value !== project || conversationNumber.value !== number) return false;
    if (still && !still()) return false;
    applyHistoryPage(data);
    return true;
  };

  /**
   * 往列表头部接上更早的一页历史。
   *
   * 每页一个独立的 ctx：`byId` / `toolCalls` 是按事件自带的 id 认人的索引，而一页就是若干个完整
   * 的 run（页边界由后端卡在 run 边界上），所以页内自洽，不需要跨页共享。反过来也必须独立——更早
   * 的页是**后**拉的，混进当前 ctx 的话，一次工具调用会按 id 认回别的页里那一行，续写到一个根本
   * 不属于它的气泡上。
   *
   * 用 `unshift` 原地改而不是 `messages.value = [...earlier, ...messages.value]`：后者换掉了数组
   * 本身，而 `applyCtx.messages` 指着的是原来那个，直播事件会写进一个已经没人渲染的数组里。
   */
  const loadEarlierHistory = async (onBeforePrepend?: () => void): Promise<boolean> => {
    const initialCursor = historyCursor.value;
    const target = conversationNumber.value;
    const project = projectId.value;
    if (!initialCursor || loadingEarlier.value || !project || target == null) return false;

    const generation = earlierLoadGeneration;
    const skipRunId = skippedHistoryRunId;
    loadingEarlier.value = true;
    try {
      let cursor: string | null = initialCursor;
      const earlier: ChatMessage[] = [];
      for (let hop = 0; hop < UI_EVENT_PAGE_LIMIT && cursor; hop++) {
        const data = await listHistory(project, target, { cursor });
        // 这一页在路上时可能已经切走了（打开归档、新建会话），那它属于上一段对话，不能接到眼前这
        // 段的头上。代数与游标一并核对：`resetEarlierHistoryState` 会在切会话时递增代数并清空游标。
        if (
          earlierLoadGeneration !== generation
          || projectId.value !== project
          || conversationNumber.value !== target
          || historyCursor.value !== initialCursor
        ) {
          return false;
        }

        const rawRecords = data.records || [];
        const pageRecords = skipRunId
          ? rawRecords.filter(record => !record.ui_event || record.ui_event.run_id !== skipRunId)
          : rawRecords;
        replayHistoryPage(createApplyContext(earlier), pageRecords);

        const nextCursor = data.next_cursor;
        const nextCursorChanged = nextCursor !== cursor;
        cursor = nextCursor;
        // 若这一页全部属于已由附着 SSE 完整回放的 run（例如兼容未按 exclude_run_id 切页的响应），
        // 继续往前翻直到拿到更早内容或到达会话开头，避免出现「点了加载更多却什么也没多出来」。
        if (earlier.length > 0 || !skipRunId || !cursor || !nextCursorChanged) {
          break;
        }
      }

      // 网络与回放完成后、真正改消息数组前的同一微任务里通知调用方记下当前视口锚点，
      // 避免请求耗时期间用户继续滚动导致锚点位置过期。
      onBeforePrepend?.();
      if (earlier.length) {
        messages.value.unshift(...earlier);
      }
      historyCursor.value = cursor;
      return earlier.length > 0;
    } catch (error) {
      // 在途期间已切走会话时，旧会话的失败不再抛出给当前视图。
      if (earlierLoadGeneration !== generation) return false;
      throw error;
    } finally {
      if (earlierLoadGeneration === generation) {
        loadingEarlier.value = false;
      }
    }
  };

  /**
   * 从 `uiEventSeq` 起把已落库的 AG-UI 事件追上来，用于一轮 SSE 走完之后补齐尾巴。
   *
   * 与 `pullHistory` 的分工：这里补的是增量，用户本轮发的内容在调用它之前就已经在界面上了，所以
   * 只认事件，不碰用户输入。
   */
  const pullUiEvents = async (stillCurrent?: () => boolean) => {
    const targetProjectId = projectId.value;
    const targetNumber = conversationNumber.value;
    const generation = liveRunGeneration;
    // 实时/附着 SSE 进行期间 uiEventSeq 停在本轮之前，严禁按游标增量拉取以免重复渲染。
    if (!targetProjectId || targetNumber == null || isLiveStreamActive()) return;
    let since = uiEventSeq.value;

    const stillThisConversation = () => (
      liveRunGeneration === generation
      && !isLiveStreamActive()
      && projectId.value === targetProjectId
      && conversationNumber.value === targetNumber
      && (!stillCurrent || stillCurrent())
    );

    for (let page = 0; page < UI_EVENT_PAGE_LIMIT; page++) {
      const data = await listUiEvents(targetProjectId, targetNumber, {
        since,
        limit: 200,
      }, { globalError: false });
      // 这一页在路上时可能已经切走了。事件属于上一段对话，不能补进眼前这段。
      if (!stillThisConversation()) return;
      const records = data.records || [];
      syncApplyCtx();
      for (const record of records) {
        applyResult(
          applyCtx,
          applyAgUiEvent(applyCtx, record, {
            ignoreUser: true,
            resolveAttachmentUrl: resolveAgUiAttachmentUrl,
          }),
          { trackStatus: false },
        );
        advanceUiEventSeq(getRecordSeq(record));
      }
      advanceUiEventSeq(data.last_seq);

      if (data.exhausted || !records.length) break;
      const lastRecordSeq = getRecordSeq(records[records.length - 1]);
      const nextSince = Math.max(lastRecordSeq ?? 0, Number(data.last_seq) || 0);
      if (nextSince <= since) break;
      if (page === UI_EVENT_PAGE_LIMIT - 1) {
        console.warn(`[project] ui-events 已拉取 ${UI_EVENT_PAGE_LIMIT} 页仍未结束，停止追赶`);
        break;
      }
      since = nextSince;
    }
  };

  const syncConversationOnce = async ({
    pullEvents = true,
    finishedRunId = null,
  }: {
    pullEvents?: boolean;
    finishedRunId?: string | null;
  } = {}) => {
    const targetProjectId = projectId.value;
    const targetNumber = conversationNumber.value;
    const generation = liveRunGeneration;
    if (!targetProjectId || targetNumber == null) return;
    const state = await getConversation(targetProjectId, targetNumber);
    if (
      liveRunGeneration !== generation
      || projectId.value !== targetProjectId
      || conversationNumber.value !== targetNumber
    ) return;
    const liveStreaming = isLiveStreamActive();
    // 实时流正常结束后收尾：若服务端已经切到另一轮运行中（例如其他标签页紧接着发起新轮），
    // 不能把本地水位直接拨到包含新轮事件的最新值，而应重新绑定以附着新流或按历史补齐。
    if (
      !liveStreaming
      && !pullEvents
      && state.running
      && (state.run_id ?? null) !== finishedRunId
    ) {
      await bindConversation(state);
      return;
    }
    const prevSeq = uiEventSeq.value;
    // 实时/附着流进行期间不推进 uiEventSeq、也不按游标拉取增量事件，避免把本轮已落库事件重复渲染。
    applyState(state, { syncEventSeq: !liveStreaming });
    if (!pullEvents || liveStreaming) return;
    if (prevSeq === 0 && messages.value.some(messageHasContent)) {
      uiEventSeq.value = state.ui_event_seq;
      return;
    }
    if (state.ui_event_seq > prevSeq) {
      await pullUiEvents();
    }
  };

  /**
   * 本页读的 SSE 没读到 `RUN_FINISHED` 就结束了，把这一段会话对齐到服务端。
   *
   * 流断了不等于这一轮结束：网络中断、本服务重启都会让流提前断开，而这一轮仍在 Runtime 里跑，
   * 甚至已经跑完存好了。眼前画出来的只是断开之前的那一截，所以：
   *
   * - 服务端比发送前多存了事件，或这一轮还在跑、还没回写完：整段按历史重画，再按
   *   `running || replication_pending` 轮询补齐，和进入一个正在回复的会话走同一条路。不在原地
   *   续补：读 SSE 时游标不前进，从本轮开头再拉入库事件，会把已经画出来的字再接一遍；
   * - 服务端什么都没多存（请求没到、一轮没开始就失败）：没有可补的，留着眼前的报错。
   *
   * 服务端明确拒绝的一轮（比如别的标签页正在跑而回 409）不走这里，调用方直接按原样收尾。
   *
   * 状态没问到之前不算这一轮结束：让流断开的那次故障，往往也让紧接着的这一问失败。所以有界
   * 重试，期间输入框一直锁着；离开会话就不再问；连续失败到上限才放开并提示。
   *
   * @param stillCurrent 这一轮所在的会话是否还在眼前
   * @param seqBeforeRun 发送这一轮之前本地的事件游标；读 SSE 时它不前进，服务端超过它说明这一轮有入库的内容
   */
  const settleAfterInterruptedRun = async (
    stillCurrent: () => boolean,
    seqBeforeRun: number,
    { terminalRunError = false }: { terminalRunError?: boolean } = {},
  ) => {
    const targetProjectId = projectId.value;
    const targetNumber = conversationNumber.value;
    const runGeneration = liveRunGeneration;
    if (!targetProjectId || targetNumber == null) {
      status.value = 'idle';
      return;
    }
    const pauseInterruptedRun = () => {
      visibilityRecovery = {
        kind: 'interrupted-run',
        projectId: targetProjectId,
        conversationNumber: targetNumber,
        runGeneration,
        seqBeforeRun,
        terminalRunError,
      };
    };
    if (!terminalRunError) status.value = 'thinking';
    if (!pageVisible.value) {
      pauseInterruptedRun();
      return;
    }

    let state: RuntimeStateResponse | null = null;
    for (let attempt = 1; attempt <= MAX_CATCH_UP_FAILURES; attempt++) {
      try {
        state = await getConversation(targetProjectId, targetNumber, { globalError: false });
        break;
      } catch {
        if (!stillCurrent()) return;
        if (!pageVisible.value) {
          pauseInterruptedRun();
          return;
        }
        if (attempt === MAX_CATCH_UP_FAILURES) {
          status.value = 'idle';
          Message({ theme: 'error', message: '回复同步失败，刷新页面可重试。' });
          return;
        }
        await new Promise(resolve => setTimeout(resolve, CATCH_UP_INTERVAL_MS));
        if (!stillCurrent()) return;
        if (!pageVisible.value) {
          pauseInterruptedRun();
          return;
        }
      }
    }
    // 问的路上切走了：状态属于上一段会话。
    if (!state || !stillCurrent()) return;
    if (!pageVisible.value) {
      applyState(state, { syncEventSeq: false });
      pauseInterruptedRun();
      return;
    }

    // Runtime 自己发出的 RUN_ERROR 是本轮终态，SSE 已经完整画出了错误。即使事件正在回写或游标增长，
    // 也只同步状态与水位，不能为了同一条错误清空消息再拉整段历史。
    if (terminalRunError && !state.running) {
      // RUN_ERROR 已经按顺序带完了本轮的 SSE；只等异步回写结束后把本地游标拨到最终水位，
      // 不重新应用同一批事件，否则回复文本和工具块会重复。
      let consecutiveFailures = 0;
      while (state.replication_pending && stillCurrent()) {
        applyState(state);
        if (!pageVisible.value) {
          pauseInterruptedRun();
          return;
        }
        try {
          state = await getConversation(targetProjectId, targetNumber, { globalError: false });
          consecutiveFailures = 0;
        } catch {
          consecutiveFailures += 1;
          if (consecutiveFailures >= MAX_CATCH_UP_FAILURES) {
            status.value = 'idle';
            Message({ theme: 'error', message: '回复状态同步失败，刷新页面可重试。' });
            return;
          }
        }
        if (state.running || !state.replication_pending) break;
        await new Promise(resolve => setTimeout(resolve, CATCH_UP_INTERVAL_MS));
      }
      if (state.running) {
        runEndedWithError.value = false;
        failedRunMayHaveChangedWorkspace.value = false;
        await bindConversation(state);
        return;
      }
      applyState(state);
      status.value = 'idle';
      return;
    }
    // RUN_ERROR 后状态仍说在运行，说明它不是本轮真实终态，按断流恢复，不能漏掉后续事件。
    if (terminalRunError) runEndedWithError.value = false;
    if (
      state.running
      || state.replication_pending
      || state.ui_event_seq > seqBeforeRun
    ) {
      await bindConversation(state);
      return;
    }
    applyState(state);
    status.value = 'idle';
  };

  /**
   * 把已经入库、但眼前这页还没画出来的事件补上。
   *
   * 不在这里把游标直接拨到会话状态上的最新值：拨过去之后再拉，就会从最新处开始，新字被跳过。
   */
  const catchUpOnce = async (still: () => boolean) => {
    const targetProjectId = projectId.value;
    const targetNumber = conversationNumber.value;
    if (!targetProjectId || targetNumber == null || !still()) return null;
    const wasSending = isDeliverySending(deliveryHint.value);
    const prevSeq = uiEventSeq.value;
    const state = await getConversation(targetProjectId, targetNumber, { globalError: false });
    if (!still()) return null;

    // 等待后台发送期间，只要出现任一状态推进（Runtime 已开跑、已产生新事件，或 delivery_hint 离开 sending），
    // 直接交给 bindConversation 统一 applyState 并附着实时 SSE 流或重读 `/history/`，避免重复 applyState
    // 用旧快照里的空队列覆盖刚补发成功的服务端队列。
    const shouldRebindAfterSending = wasSending && (
      (state.running && Boolean(state.run_id))
      || state.ui_event_seq > prevSeq
      || !isDeliverySending(state.delivery_hint)
    );
    if (shouldRebindAfterSending) {
      return {
        settled: true,
        targetSeq: state.ui_event_seq,
        rebind: state,
      };
    }

    applyState(state, { syncEventSeq: false });

    if (state.ui_event_seq > prevSeq) {
      await pullUiEvents(still);
      if (!still()) return null;
    }

    return {
      settled: !state.running && !state.replication_pending && !isDeliverySending(state.delivery_hint),
      targetSeq: state.ui_event_seq,
      rebind: null as RuntimeStateResponse | null,
    };
  };

  /**
   * 这一轮还在跑、或者最后一批还没写完时，隔一段时间补一次历史。
   *
   * 本页自己正在读 SSE 时不轮询，两边一起写会把同一段字接两遍。
   * 停的条件是这轮已经落定，并且本地序号已经追上这次问到的水位。只看到落定还不够：
   * 紧接着的增量请求失败时，最后一批还在库里，下一拍还要再试。
   * 连续失败达到上限就停，并把输入框放开。状态接口正常返回且仍在跑时，继续问。
   * 离开这个会话或页面进入后台也会停；恢复可见时先按最新状态追一次，不在后台追别的项目。
   */
  const scheduleCatchUp = (
    lockComposer: boolean,
    { immediate = false, force = false }: { immediate?: boolean; force?: boolean } = {},
  ) => {
    stopCatchUp();
    if (isLiveStreamActive()) return;
    if (!projectId.value || conversationNumber.value == null) return;
    const waiting = (
      running.value
      || replicationPending.value
      || isDeliverySending(deliveryHint.value)
    );
    if (!force && !waiting) return;
    if (!pageVisible.value) {
      pauseIncrementalCatchUp();
      return;
    }

    const generation = catchUpGeneration;
    const targetProjectId = projectId.value;
    const targetNumber = conversationNumber.value;
    let consecutiveFailures = 0;
    catchUpActive = true;
    if (lockComposer) status.value = 'thinking';

    const still = () => (
      generation === catchUpGeneration
      && !isLiveStreamActive()
      && pageVisible.value
      && projectId.value === targetProjectId
      && conversationNumber.value === targetNumber
    );

    const tick = async () => {
      catchUpTimer = null;
      if (!still()) return;
      const seqBefore = uiEventSeq.value;
      try {
        const outcome = await catchUpOnce(still);
        if (!still() || !outcome) return;
        if (outcome.rebind) {
          catchUpActive = false;
          void bindConversation(outcome.rebind).catch(() => {
            if (projectId.value === targetProjectId && conversationNumber.value === targetNumber) {
              Message({ theme: 'error', message: '会话历史加载失败，刷新页面可重试。' });
            }
          });
          return;
        }
        consecutiveFailures = 0;
        const caughtUp = uiEventSeq.value >= outcome.targetSeq;
        // 已经落定，这一拍却没再拉到新事件：水位不会自己涨了，再问也是同一份。
        const stalled = outcome.settled && !caughtUp && uiEventSeq.value === seqBefore;
        const done = outcome.settled && (caughtUp || stalled);
        if (lockComposer) status.value = done ? 'idle' : 'thinking';
        if (done) {
          catchUpActive = false;
          return;
        }
      } catch {
        if (!still()) return;
        consecutiveFailures += 1;
        if (consecutiveFailures >= MAX_CATCH_UP_FAILURES) {
          catchUpActive = false;
          status.value = 'idle';
          Message({ theme: 'error', message: '回复同步失败，刷新页面可重试。' });
          return;
        }
      }
      if (!still()) return;
      catchUpTimer = setTimeout(() => {
        void tick();
      }, CATCH_UP_INTERVAL_MS);
    };

    if (immediate) void tick();
    else {
      catchUpTimer = setTimeout(() => {
        void tick();
      }, CATCH_UP_INTERVAL_MS);
    }
  };

  const handlePageVisibility = (visible: boolean) => {
    if (!visible) {
      if (
        !isLiveStreamActive()
        && (
          catchUpActive
          || catchUpTimer != null
          || running.value
          || replicationPending.value
          || isDeliverySending(deliveryHint.value)
        )
      ) {
        pauseIncrementalCatchUp();
      }
      stopCatchUp();
      return;
    }
    const recovery = visibilityRecovery;
    visibilityRecovery = null;
    if (!recovery) {
      // 回到前台只补其他页面对队列的修改，正在读取的 SSE 不需要重连。
      if (canPrompt.value) void refreshQueue();
      return;
    }
    if (recovery.kind === 'incremental') {
      // 后台期间状态可能已经结束，先立即按服务端最新状态追一次，再决定是否继续每 2 秒补齐。
      scheduleCatchUp(true, { immediate: true, force: true });
      return;
    }

    const stillCurrent = () => (
      liveRunGeneration === recovery.runGeneration
      && projectId.value === recovery.projectId
      && conversationNumber.value === recovery.conversationNumber
    );
    if (!stillCurrent()) return;
    // SSE 的部分内容已经画过，但事件游标仍停在本轮之前。复用前台中断后的历史重画流程，
    // 不能从旧游标增量追赶，否则恢复可见时会把已画出的回复再追加一遍。
    if (recovery.terminalRunError) settlingRunError.value = true;
    void settleAfterInterruptedRun(stillCurrent, recovery.seqBeforeRun, {
      terminalRunError: recovery.terminalRunError,
    })
      .catch(() => undefined)
      .finally(() => {
        settlingRunError.value = false;
      });
  };

  watch(pageVisible, handlePageVisibility);

  /**
   * 历史没拉回来时摆进对话区的那一条。
   *
   * 不能只靠调用方那句 toast：它几秒就消失了，剩下的是一片空白，而空白跟「这是个刚开的新会
   * 话」长得一模一样。用户会以为对话真的是空的，接着在这段自己都不知道残缺的历史上往下发。
   */
  const createHistoryErrorMessage = (): ChatMessage => ({
    id: 'history-error',
    role: 'assistant',
    tone: 'error',
    blocks: [{ type: 'text', text: '会话历史加载失败，这里显示的不是完整对话，刷新页面可重试。' }],
  });

  interface ConsumeRunStreamOutcome {
    /** RUN_FINISHED 一定完整。 */
    sawRunFinished: boolean;
    /** Runtime 自己发出的终态 RUN_ERROR；本服务在 Runtime 断流时补的同名事件仍按断流恢复。 */
    sawTerminalRunError: boolean;
    /** 本条实时流已确认归属的 run ID（附着时已知，发起时来自 RUN_STARTED / RUN_FINISHED）。 */
    consumedRunId: string | null;
  }

  /**
   * 消费一条 AG-UI SSE 流并将事件应用到当前会话，供新建一轮与附着进行中一轮共用。
   *
   * 终态标记直接写入调用方传入的 `outcome`：这样即便在收到 `RUN_FINISHED` 或终态 `RUN_ERROR` 后、
   * 响应体正常结束前发生传输中断，外层收尾仍能保留已确认的终态，不会误走普通断流恢复或漏掉预览同步。
   */
  const consumeRunStreamEvents = async (
    response: Response,
    stillCurrent: () => boolean,
    outcome: ConsumeRunStreamOutcome,
    onFirstEvent?: () => void,
  ): Promise<void> => {
    let receivedFirstEvent = false;
    const mutatingToolCalls = new Set<string>();
    let workspaceMayHaveChanged = false;

    for await (const event of readSseEvents(response)) {
      // 读到的是上一轮的事件。列表已经换成别的项目或会话，不能再 syncApplyCtx 跟着写过去。
      if (!stillCurrent()) break;
      if (!receivedFirstEvent) {
        receivedFirstEvent = true;
        onFirstEvent?.();
      }
      if (event.type === 'RUN_STARTED') {
        if (awaitingRunStart.value) awaitingRunStart.value = false;
        if (typeof event.runId === 'string' && event.runId) {
          runId.value = event.runId;
          outcome.consumedRunId = event.runId;
          // 准备运行环境期间按下的停止、打断重发或排队消息，拿到 run ID 后立即补发。
          flushPendingStop();
          void flushPendingPrompts();
        }
      }
      if (event.type === 'RUN_FINISHED') {
        if (!outcome.consumedRunId && typeof event.runId === 'string' && event.runId) {
          outcome.consumedRunId = event.runId;
        }
        outcome.sawRunFinished = true;
        runEndedWithError.value = false;
        failedRunMayHaveChangedWorkspace.value = false;
      }
      if (event.type === 'TOOL_CALL_START' && toolMayMutateWorkspace(event.toolCallName)) {
        mutatingToolCalls.add(String(event.toolCallId || ''));
      }
      if (
        event.type === 'TOOL_CALL_RESULT'
        && mutatingToolCalls.has(String(event.toolCallId || ''))
      ) {
        workspaceMayHaveChanged = true;
      }
      if (event.type === 'RUN_ERROR') {
        const message = String(event.message || '');
        const transportInterrupted = message.startsWith(RUNTIME_STREAM_ERROR_PREFIX);
        const knownTerminalError = !transportInterrupted
          && STATUS_CODE_RUN_ERROR_PATTERN.test(message);
        if (knownTerminalError) {
          outcome.sawTerminalRunError = true;
          runEndedWithError.value = true;
          failedRunMayHaveChangedWorkspace.value = workspaceMayHaveChanged;
          settlingRunError.value = true;
        }
      }
      syncApplyCtx();
      applyResult(applyCtx, applyAgUiEvent(applyCtx, event, {
        ignoreUser: true,
        resolveAttachmentUrl: resolveAgUiAttachmentUrl,
      }));
    }
  };

  interface RunLiveStreamOptions {
    mode: 'start' | 'attach';
    controller: AbortController;
    runGeneration: number;
    runProjectId: string;
    runNumber: number;
    seqBeforeRun: number;
    /** 附着模式下已知的目标 run ID，用于收尾同步时核对服务端是否已切到并发新轮。 */
    expectedRunId?: string | null;
    /** 附着模式直接传入已握手的 SSE Response；发起模式通过 `openStream` 打开。 */
    response?: Response;
    openStream?: (stillCurrent: () => boolean) => Promise<Response | null>;
    /** 发起模式下预建的助手占位气泡，收尾时清理进度并按需补兜底文案。 */
    liveAssistant?: ChatMessage;
    onFirstEvent?: () => void;
    /** 发起模式下打开流或非终态读流抛错时的额外处理；返回 `refused: true` 表示服务端明确拒绝。 */
    onError?: (error: unknown) => Promise<{ refused: boolean }>;
  }

  /**
   * 驱动一条实时 AG-UI SSE 流的完整生命周期（读取、提问兜底、断流恢复、终态同步与预览通知），
   * 供 `POST /runs/` 与 `GET /runs/{run_id}/stream/` 共用，避免两条路径的收尾状态机漂移。
   */
  const runLiveStream = async ({
    mode,
    controller,
    runGeneration,
    runProjectId,
    runNumber,
    seqBeforeRun,
    expectedRunId,
    response: attachedResponse,
    openStream,
    liveAssistant,
    onFirstEvent,
    onError,
  }: RunLiveStreamOptions): Promise<boolean> => {
    // 代数在取消时立刻加一，比项目号、会话号变得更早：openConversation 还在等接口时，
    // 消息列表仍是上一段，不能靠「当前会话号已经变了」来判断。
    const stillCurrent = () => (
      liveRunGeneration === runGeneration
      && projectId.value === runProjectId
      && conversationNumber.value === runNumber
    );
    const outcome: ConsumeRunStreamOutcome = {
      sawRunFinished: false,
      sawTerminalRunError: false,
      consumedRunId: expectedRunId ?? null,
    };
    // 服务端明确拒绝了这一轮（4xx/5xx 响应）：没有一轮在跑，眼前的报错就是结果，不用去对齐。
    let refused = false;
    let failed = false;

    try {
      const response = attachedResponse ?? (openStream ? await openStream(stillCurrent) : null);
      if (!response || !stillCurrent()) return false;
      await consumeRunStreamEvents(response, stillCurrent, outcome, onFirstEvent);
      if (outcome.sawRunFinished && stillCurrent()) {
        // 先按本轮事件流里挂起的提问兜底，紧接着 `syncConversationOnce` 会用服务端权威状态覆盖。
        pendingQuestions.value = collectPendingAskUsers(currentTurnAssistant(messages.value));
      }
      return true;
    } catch (error) {
      // 切走时 abort 会落到这里。那条助手消息已经不在眼前的列表里，错误不能写到新对话上。
      if (!stillCurrent()) return false;
      // 已经收到本轮明确的终态事件后连接再异常关闭：保留终态，不把传输异常追加到已完成/已报错的气泡上。
      if (outcome.sawRunFinished || outcome.sawTerminalRunError) {
        if (outcome.sawRunFinished) {
          pendingQuestions.value = collectPendingAskUsers(currentTurnAssistant(messages.value));
        }
        return outcome.sawRunFinished;
      }
      failed = true;
      if (onError) {
        ({ refused } = await onError(error));
      }
      return false;
    } finally {
      if (liveRunAbort === controller) {
        liveRunAbort = null;
        attachedRunId = null;
      }
      if (stillCurrent()) {
        awaitingRunStart.value = false;
        const currentAssistant = currentTurnAssistant(messages.value);
        if (currentAssistant) currentAssistant.progress = '';
        if (liveAssistant) {
          liveAssistant.progress = '';
          const stillInMessages = messages.value.some(item => item.id === liveAssistant.id);
          const textBlock = liveAssistant.blocks.find(block => block.type === 'text');
          // 已有可见内容（提问卡片、工具调用、思考或已停止）或消息已撤回时，不再补兜底文案。
          if (stillInMessages && textBlock && !messageHasContent(liveAssistant)) {
            textBlock.text = '本轮对话已结束。';
          }
        }
        if (mode === 'attach') {
          if (outcome.sawRunFinished || outcome.sawTerminalRunError) {
            consecutiveAttachFailures = 0;
          } else {
            consecutiveAttachFailures += 1;
          }
        }
        if (!outcome.sawRunFinished && !refused) {
          try {
            await settleAfterInterruptedRun(stillCurrent, seqBeforeRun, {
              terminalRunError: outcome.sawTerminalRunError,
            });
          } catch {
            // 只有按历史重画失败会到这里，bindConversation 已在对话区留了报错；它也已把状态改对。
          }
        } else {
          status.value = 'idle';
          if (
            !failed
            && projectId.value
            && conversationNumber.value != null
          ) {
            try {
              // 这一轮已经完整画出来了：游标直接拨到最新，并拉回服务端权威的 pending_questions；
              // 若服务端已切到另一轮运行中，syncConversationOnce 会改为重新绑定并附着新流，不跳水位。
              await syncConversationOnce({
                pullEvents: false,
                finishedRunId: outcome.consumedRunId,
              });
            } catch {
              // 发送结果已展示，追赶失败不覆盖当前消息。
            }
          }
        }
      }
      if (outcome.sawTerminalRunError && runEndedWithError.value) {
        failedRunPreviewSyncSeq.value += 1;
      }
      settlingRunError.value = false;
    }
  };

  const bindConversation = async (state: RuntimeStateResponse) => {
    // 换一段要渲染的历史之前先停掉上一轮直播和补历史。两边都属于上一段会话。
    stopCatchUp();
    cancelLiveRun();
    const token = enterToken;
    const stillBound = () => enterToken === token;
    // 同一会话从准备中切到实时流时，握手和拉历史都要等网络，保留当前首句直到新历史就绪。
    if (conversationId.value !== state.conversation_id) {
      messages.value = [];
      resetApplyCtx();
    }
    applyState(state);
    uiEventSeq.value = 0;
    // 清在拉第一页之前：这一页失败的话，游标就该是「不知道能往前翻到哪」，而不是上一个会话的。
    resetEarlierHistoryState();

    const project = projectId.value;
    const number = conversationNumber.value;
    if (!project || number == null) return;

    let historyData: ConversationHistoryResponse | null = null;
    let attachedStream: {
      response: Response;
      controller: AbortController;
      runGeneration: number;
      activeRunId: string;
    } | null = null;
    let attachFallbackImmediate = false;

    const releaseAttachedStream = () => {
      if (!attachedStream) return;
      attachedStream.controller.abort();
      if (liveRunAbort === attachedStream.controller) {
        liveRunAbort = null;
        attachedRunId = null;
      }
      attachedStream = null;
    };

    try {
      if (!stillBound()) return;

      const activeRunId = state.running && state.run_id ? state.run_id : null;
      if (
        activeRunId
        && pageVisible.value
        && consecutiveAttachFailures < MAX_ATTACH_STREAM_FAILURES
      ) {
        const controller = new AbortController();
        const runGeneration = liveRunGeneration;
        liveRunAbort = controller;
        attachedRunId = activeRunId;
        try {
          const response = await streamConversationRun(
            project,
            number,
            activeRunId,
            controller.signal,
          );
          if (!stillBound() || liveRunGeneration !== runGeneration) {
            controller.abort();
            if (liveRunAbort === controller) {
              liveRunAbort = null;
              attachedRunId = null;
            }
            return;
          }
          attachedStream = { response, controller, runGeneration, activeRunId };
        } catch {
          if (liveRunAbort === controller) {
            liveRunAbort = null;
            attachedRunId = null;
          }
          if (!stillBound() || liveRunGeneration !== runGeneration) return;
          // 这一轮可能刚结束（409 RUN_NOT_RUNNING）或实时流暂不可达：回退到完整历史 + 立即追赶。
          attachFallbackImmediate = true;
        }
      }

      // 先完成附着握手再拉历史：附着成功时带 exclude_run_id，让后端在单次查询里直接排除本轮已落库事件、
      // 把分页游标与 last_seq 水位对齐到本轮开始之前；附着失败则直接拉全量历史，两种路径都只查一次。
      historyData = await listHistory(
        project,
        number,
        attachedStream ? { exclude_run_id: attachedStream.activeRunId } : {},
      );
      if (
        projectId.value !== project
        || conversationNumber.value !== number
        || !stillBound()
        || (attachedStream && liveRunGeneration !== attachedStream.runGeneration)
      ) {
        releaseAttachedStream();
        return;
      }

      if (attachedStream) {
        const seqBeforeRun = applyHistoryPage(historyData, {
          skipUiEventsForRunId: attachedStream.activeRunId,
        });
        status.value = 'thinking';
        const { response, controller, runGeneration, activeRunId } = attachedStream;
        void runLiveStream({
          mode: 'attach',
          controller,
          runGeneration,
          runProjectId: project,
          runNumber: number,
          seqBeforeRun,
          expectedRunId: activeRunId,
          response,
        });
        return;
      }

      applyHistoryPage(historyData);
    } catch (error) {
      releaseAttachedStream();
      // 切走之后这段历史已经不属于眼前的项目，错误不能写到新对话上，也不再往外抛。
      if (!stillBound()) return;
      console.error('[project] 会话历史加载失败', error);
      messages.value = [createHistoryErrorMessage()];
      // 回放到一半断掉的话，byId / toolCalls 里攒着的是半条消息、半次工具调用。清掉，免得后面
      // 直播来的事件按 id 认回这些残骸，续写到一个根本没画完的块上。
      resetApplyCtx();
      const shouldKeepPolling = state.running || isDeliverySending(state.delivery_hint);
      status.value = shouldKeepPolling ? 'thinking' : 'idle';
      if (shouldKeepPolling) {
        // 保持 thinking 时必须继续追赶轮询，否则没有任何定时器或 SSE 会把界面带回 idle。
        scheduleCatchUp(true, { force: true });
      }
      // 继续往外抛：调用方那句 toast 才是「刚刚这一下失败了」的即时反馈，两者不重复。
      throw error;
    }

    if (!stillBound()) return;
    const waiting = state.running || isDeliverySending(state.delivery_hint);
    status.value = waiting ? 'thinking' : 'idle';
    scheduleCatchUp(
      true,
      attachFallbackImmediate ? { immediate: true, force: true } : undefined,
    );
  };

  /**
   * 进入一个活跃会话时，在后台把它的工作区应用拉起来，不等。
   *
   * 查看会话不会拉 Runtime，没有一轮对话模型也不会去启动应用，进入一个已有代码的项目时预览就会
   * 一直空着。和拉历史并行发：要先拉 Runtime、恢复工作区，比拉历史慢得多。应用已在跑后端不会动它，
   * 每次进入都发也安全。失败只记日志，预览面板照常按状态显示，不影响对话。
   *
   * 对话要等它：两者都会去拉同一个 Runtime，E2B 多 worker 下后到的那个会被 AGENT_WORKSPACE_BUSY
   * 拒掉，见 sendMessage。
   */
  const startPreviewInBackground = (state: RuntimeStateResponse) => {
    if (!state.is_live || !projectId.value) return;
    const id = projectId.value;
    const needsStateRefresh = !state.runtime_ready;
    previewStartGeneration += 1;
    const generation = previewStartGeneration;
    const stillHere = () => (
      generation === previewStartGeneration
      && projectId.value === id
      && conversationNumber.value === state.number
    );
    previewStarting.value = true;
    const done = startConversationPreview(id, state.number)
      .then(async () => {
        if (!stillHere()) return;
        // 后端已经把 Runtime 拉起来了，下一轮不用再等准备运行环境。
        runtimeReady.value = true;
        // 冷 Runtime 的首次状态只来自数据库，不含 pending_questions；恢复上下文后必须重读一次，
        // 否则历史里只会留下「需求确认未完成」，输入框上方却没有可继续作答的卡片。
        if (needsStateRefresh) {
          try {
            await syncConversationOnce();
          } catch (error) {
            if (stillHere()) {
              console.warn('[project] Runtime 恢复后同步会话状态失败', error);
            }
          }
        }
      })
      .catch((error) => {
        if (!stillHere()) return;
        console.warn('[project] 拉起预览失败', error);
      })
      .finally(() => {
        if (previewStartInFlight?.done === done) previewStartInFlight = null;
        if (generation !== previewStartGeneration) return;
        previewStarting.value = false;
        previewStartSeq.value += 1;
      });
    previewStartInFlight = { projectId: id, number: state.number, done };
  };

  /** 项目里还活着的那个会话，一个都没有则返回 null。 */
  const findLiveConversation = async (id: string): Promise<ConversationResponse | null> => {
    const listed = await listConversations(id, {
      is_live: true,
      page: 1,
      page_size: 1,
    });
    return listed.items?.[0] ?? null;
  };

  const startNewConversation = async (id: string) => {
    try {
      return await createConversation(id);
    } catch (error) {
      // 别人（另一个标签页）在我们查完与建之间抢先建好了活跃会话，接回它就是了。
      if (isApiError(error, ApiErrorCode.AGENT_WORKSPACE_BUSY)) {
        const live = await findLiveConversation(id);
        if (live) {
          return getConversation(id, live.number);
        }
      }
      throw error;
    }
  };

  /**
   * 会话状态接口失败时仍把已经入库的对话画出来。
   *
   * 列表接口已经给出了会话编号。历史只读库，不依赖这次状态查询。状态里的运行信息拿不到，
   * 这一轮就不轮询补字，输入框保持可发送。
   */
  const showStoredConversation = async (summary: ConversationResponse) => {
    stopCatchUp();
    cancelLiveRun();
    conversationNumber.value = summary.number;
    conversationId.value = summary.conversation_id;
    isLive.value = summary.is_live;
    if (summary.is_live) {
      liveNumber.value = summary.number;
    } else if (liveNumber.value === summary.number) {
      liveNumber.value = null;
    }
    running.value = false;
    runId.value = null;
    pendingQuestions.value = [];
    replicationPending.value = false;
    runtimeReady.value = false;
    deliveryHint.value = null;
    uiEventSeq.value = 0;
    resetEarlierHistoryState();
    messages.value = [];
    resetApplyCtx();
    status.value = 'idle';
    const token = enterToken;
    try {
      await pullHistory(() => enterToken === token);
    } catch (error) {
      if (enterToken !== token) return;
      console.error('[project] 会话历史加载失败', error);
      messages.value.push(createHistoryErrorMessage());
      resetApplyCtx();
    }
  };

  const enterProject = async (id: string, preferredNumber?: number) => {
    reset();
    const token = enterToken;
    projectId.value = id;
    entering.value = true;
    try {
      if (preferredNumber != null) {
        const state = await getConversation(id, preferredNumber);
        if (token !== enterToken) return;
        await bindConversation(state);
        return;
      }
      const live = await findLiveConversation(id);
      if (token !== enterToken) return;
      if (!live) {
        const state = await startNewConversation(id);
        if (token !== enterToken) return;
        // 项目可能是旧的：没有活跃会话时新建一个，workspace 里照样是之前写好的代码。
        // bindConversation 先把会话编号定下来，这里不 await 它的历史，才能和拉历史并行。
        const bound = bindConversation(state);
        startPreviewInBackground(state);
        await bound;
        return;
      }
      let state: RuntimeStateResponse;
      try {
        state = await getConversation(id, live.number);
      } catch (error) {
        if (token !== enterToken) return;
        console.error('[project] 会话状态加载失败，改为只拉历史', error);
        await showStoredConversation(live);
        return;
      }
      if (token !== enterToken) return;
      const bound = bindConversation(state);
      if (!isDeliverySending(state.delivery_hint)) {
        startPreviewInBackground(state);
      }
      await bound;
    } finally {
      if (token === enterToken) entering.value = false;
    }
  };

  const openConversation = async (number: number) => {
    if (!projectId.value) return;
    // 先停掉正在读的那一轮。bindConversation 里还会再停一次，这里要盖住等接口的这段时间。
    cancelLiveRun();
    consecutiveAttachFailures = 0;
    enterToken += 1;
    const token = enterToken;
    const project = projectId.value;
    entering.value = true;
    status.value = 'idle';
    try {
      const state = await getConversation(project, number);
      if (token !== enterToken || projectId.value !== project) return;
      // 归档只读，不拉；回到活跃会话时拉，它的 Runtime 可能在翻归档期间被空闲回收了。
      const bound = bindConversation(state);
      if (!isDeliverySending(state.delivery_hint)) {
        startPreviewInBackground(state);
      }
      await bound;
    } finally {
      if (token === enterToken) entering.value = false;
    }
  };

  /** 归档项目当前的活跃会话。已经被结束过则视作成功——想要的结果本就是「它不再活跃」。 */
  const archiveLiveConversation = async (id: string) => {
    const target = liveNumber.value;
    if (target == null) return;
    try {
      await closeConversation(id, target);
    } catch (error) {
      if (!isApiError(error, ApiErrorCode.CONVERSATION_CLOSED)) throw error;
    }
    liveNumber.value = null;
  };

  /**
   * 把视图落回一个真实存在的会话，用于新建失败之后收场。
   *
   * 先问项目里还有没有活跃会话，而不是直接回退：新建失败可能是「会话行已建好、Agent Runtime
   * 没拉起来」这种半成功（AGENT_WORKSPACE_BUSY 就是如此），那条会话是活着的，接回它比退回归档
   * 更接近用户按下按钮时想要的东西。
   */
  const recoverConversationView = async (id: string, fallbackNumber: number | null) => {
    const token = enterToken;
    try {
      const number = (await findLiveConversation(id))?.number ?? fallbackNumber;
      if (number == null || token !== enterToken || projectId.value !== id) return;
      const state = await getConversation(id, number);
      if (token !== enterToken || projectId.value !== id) return;
      await bindConversation(state);
    } catch {
      // 收场也失败就维持现状，真正的失败原因由调用方报给用户
    }
  };

  /**
   * 归档当前会话，并用一个全新的会话取代它。
   *
   * 顺序不能反：一个项目的 workspace 同时只容得下一个 Agent Runtime，活跃会话不先让位，新会话
   * 就会被后端以 AGENT_WORKSPACE_BUSY 拒绝。
   */
  const startFreshConversation = async () => {
    if (!projectId.value || busy.value) return;
    const id = projectId.value;
    const viewedNumber = conversationNumber.value;

    entering.value = true;
    enterToken += 1;
    const token = enterToken;
    const stillHere = () => token === enterToken && projectId.value === id;
    status.value = 'idle';
    try {
      await archiveLiveConversation(id);
      if (!stillHere()) return;
      const created = await createConversation(id);
      if (!stillHere()) return;
      const bound = bindConversation(created);
      startPreviewInBackground(created);
      await bound;
    } catch (error) {
      if (!stillHere()) return;
      await recoverConversationView(id, viewedNumber);
      throw error;
    } finally {
      if (token === enterToken) entering.value = false;
    }
  };

  /** 从归档回到项目当前的活跃会话。 */
  const returnToLiveConversation = async () => {
    const target = liveNumber.value;
    if (target == null || target === conversationNumber.value) return;
    await openConversation(target);
  };

  /**
   * 当前活跃会话的概要（编号、会话 ID、创建时间），没有活跃会话则返回 null。
   *
   * 现查而不是拿 store 里的 `conversationId`：后者说的是「正在看的那个会话」，翻看归档时它恰好
   * 就不是活跃的那个。
   */
  const fetchLiveConversation = async () => (
    projectId.value ? findLiveConversation(projectId.value) : null
  );

  /** 列出已归档的会话。活跃的那个不在其中：它就是眼下这段对话本身，不该出现在归档里。 */
  const fetchArchivedConversations = async (page = 1, pageSize = 20) => {
    if (!projectId.value) {
      return { items: [] as ConversationResponse[], count: 0 };
    }
    return listConversations(projectId.value, {
      is_live: false,
      page,
      page_size: pageSize,
    });
  };

  /**
   * 停下眼前正在跑的那一轮。
   *
   * 只发请求，不改 status：被停下的一轮照常收尾，直播的 SSE 以 RUN_FINISHED 结束，补历史的轮询
   * 看到 `running` 变回 false，界面沿原路回到空闲。这一轮还没被 Runtime 接受时没有 run ID，只先
   * 记下，拿到 run ID 时补发，见 `pendingStop`；不能 abort 本页的请求代替，那只会让本页不再读，
   * Runtime 照样会接下这一轮。
   */
  const stopRun = async () => {
    if (!canStop.value) return;
    stopping.value = true;
    // 准备运行环境期间排进本地队列的消息不再补发给即将被取消的一轮，直接放回草稿。
    if (!flushingPendingPrompts && pendingPrompts.value.length) {
      const items = pendingPrompts.value;
      pendingPrompts.value = [];
      restorePromptsToDraft(items);
    }
    if (runId.value) {
      await requestStop(runId.value);
    } else if (projectId.value && conversationNumber.value != null) {
      pendingStop = { projectId: projectId.value, number: conversationNumber.value };
    }
  };

  const refreshQueue = async () => {
    if (!conversationNumber.value || !runId.value) return;
    const queue = serverQueuedPrompts.value;
    const state = await getConversation(projectId.value, conversationNumber.value, { globalError: false })
      .catch(() => null);
    if (state && state.run_id === runId.value && queue === serverQueuedPrompts.value) {
      applyQueue(state.queued_prompts ?? []);
    }
  };

  const stopBeforeResend = async (project: string, number: number, id: string, token: number) => {
    // 停止只返回 202，等旧轮释放工作区并完成回写后才能发送。
    await stopConversationRun(project, number, id);
    const deadline = Date.now() + 15000;
    while (token === enterToken) {
      const state = await getConversation(project, number, { globalError: false });
      if (token !== enterToken) return;
      if (state.run_id && state.run_id !== id) throw new Error('当前会话已开始新一轮，请确认后重发');
      if (!state.running && !state.replication_pending) {
        // 停止回执比 SSE 先到时，按完整历史收尾，避免旧回调覆盖新轮。
        if (isLiveStreamActive() || status.value !== 'idle') await bindConversation(state);
        return;
      }
      if (Date.now() >= deadline) throw new Error('上一轮尚未停止，请稍后重试');
      await new Promise(resolve => setTimeout(resolve, 250));
    }
  };

  const replaceRunningPrompt = async (
    project: string,
    number: number,
    id: string,
    content: string,
    attachments: ChatAttachment[],
    modelId: string | undefined,
    token: number,
  ): Promise<void> => {
    const queuedAttachments = toQueuedPromptAttachments(attachments);
    const restore = () => {
      if (token === enterToken) {
        draft.value = [draft.value, content].filter(Boolean).join('\n');
        appendRestoredAttachments(queuedAttachments);
      }
    };
    changingPrompt.value = true;
    try {
      await stopBeforeResend(project, number, id, token);
      if (token !== enterToken) return;
      changingPrompt.value = false;
      void sendMessage(content, attachments, modelId, { onRejected: restore });
    } catch (error) {
      if (token !== enterToken) return;
      restore();
      stopping.value = false;
      Message({ theme: 'warning', message: error instanceof Error ? error.message : '操作失败，请确认后重试' });
      await refreshQueue();
    } finally {
      if (token === enterToken) changingPrompt.value = false;
    }
  };

  const formatPromptErrorMessage = (error: unknown) => {
    if (isApiError(error, ApiErrorCode.PROMPT_QUEUE_FULL)) return '队列已满，请先删除部分消息';
    if (isApiError(error, ApiErrorCode.MODEL_IMAGE_INPUT_UNSUPPORTED)) return '当前模型不支持图片输入';
    return error instanceof Error ? error.message : '操作失败，请确认后重试';
  };

  const flushPendingPrompts = async (): Promise<void> => {
    if (flushingPendingPrompts || !pendingPrompts.value.length) return;
    const id = runId.value;
    const number = conversationNumber.value;
    const project = projectId.value;
    if (!id || number === null || !project || stopping.value || pendingStop) return;

    const token = enterToken;
    flushingPendingPrompts = true;
    changingPrompt.value = true;
    try {
      while (pendingPrompts.value.length) {
        if (token !== enterToken) return;
        if (runId.value !== id || status.value === 'idle' || stopping.value || runEndedWithError.value) {
          const remaining = pendingPrompts.value;
          pendingPrompts.value = [];
          restorePromptsToDraft(remaining);
          break;
        }
        const next = pendingPrompts.value[0];
        try {
          const attachmentIds = (next.attachments ?? []).map(item => item.id);
          const payload: PromptCommand = attachmentIds.length
            ? { content: next.content, priority: next.priority, attachment_ids: attachmentIds }
            : { content: next.content, priority: next.priority };
          const items = await changeConversationPrompt(project, number, id, payload);
          if (token !== enterToken) return;
          pendingPrompts.value = pendingPrompts.value.filter(item => item.id !== next.id);
          if (runId.value !== id || status.value === 'idle' || runEndedWithError.value) {
            const remaining = pendingPrompts.value;
            pendingPrompts.value = [];
            const undelivered = items.filter(item => !applyCtx.byId.has(item.id));
            restorePromptsToDraft([...undelivered, ...remaining]);
            break;
          }
          applyQueue(items);
        } catch (error) {
          if (token !== enterToken) return;
          const remaining = pendingPrompts.value;
          pendingPrompts.value = [];
          restorePromptsToDraft(remaining);
          Message({ theme: 'warning', message: formatPromptErrorMessage(error) });
          await refreshQueue();
          break;
        }
      }
    } finally {
      flushingPendingPrompts = false;
      if (token === enterToken) changingPrompt.value = false;
    }
  };

  type PromptSubmitCommand =
    | PromptCommand
    | { content: string; priority: PromptPriority | typeof REPLACE_PROMPT; attachments?: ChatAttachment[] };

  const changePrompt = async (command: PromptSubmitCommand) => {
    const number = conversationNumber.value;
    if (!canPrompt.value || number === null) return;
    const project = projectId.value;
    const id = runId.value;
    const submittedAttachments = 'attachments' in command && command.attachments ? command.attachments : [];
    const queuedAttachments = toQueuedPromptAttachments(submittedAttachments);
    const attachmentIds = 'attachment_ids' in command && command.attachment_ids?.length
      ? command.attachment_ids
      : queuedAttachments.map(item => item.id);

    // 还没拿到 run ID（正在准备运行环境或等待后台发出首条消息）时，先在本地维护队列，拿到 run ID 后按序补发。
    if (!id) {
      if ('action' in command) {
        const index = pendingPrompts.value.findIndex(item => item.id === command.id);
        if (index < 0) return false;
        if (command.action === PromptEditAction.REMOVE) {
          pendingPrompts.value = pendingPrompts.value.filter(item => item.id !== command.id);
          return true;
        }
        pendingPrompts.value = pendingPrompts.value.map(item => (
          item.id === command.id ? { ...item, priority: PromptPriority.ASAP } : item
        ));
        return true;
      }

      if (command.priority === REPLACE_PROMPT) {
        draft.value = '';
        if (pendingPrompts.value.length) {
          const items = pendingPrompts.value;
          pendingPrompts.value = [];
          restorePromptsToDraft(items);
        }
        stopping.value = true;
        pendingStop = {
          projectId: project,
          number,
          replace: {
            content: command.content,
            attachments: submittedAttachments,
            modelId: modelCatalogStore.requestModelId,
          },
        };
        return true;
      }

      if (queuedPrompts.value.length >= MAX_QUEUED_PROMPTS) {
        Message({ theme: 'warning', message: '队列已满，请先删除部分消息' });
        return false;
      }
      draft.value = '';
      pendingPromptSeq += 1;
      pendingPrompts.value = [
        ...pendingPrompts.value,
        {
          id: `${PENDING_PROMPT_PREFIX}${pendingPromptSeq}`,
          content: command.content,
          priority: command.priority,
          ...(queuedAttachments.length ? { attachments: queuedAttachments } : {}),
        },
      ];
      return true;
    }

    const token = enterToken;
    if ('priority' in command && command.priority === REPLACE_PROMPT) {
      draft.value = '';
      await replaceRunningPrompt(
        project,
        number,
        id,
        command.content,
        submittedAttachments,
        modelCatalogStore.requestModelId,
        token,
      );
      return;
    }

    const restore = () => {
      if (token === enterToken && 'content' in command) {
        draft.value = [draft.value, command.content].filter(Boolean).join('\n');
        appendRestoredAttachments(queuedAttachments);
      }
    };

    changingPrompt.value = true;
    const prevQueue = serverQueuedPrompts.value;
    let optimisticId: string | null = null;
    const wireCommand: PromptCommand = 'content' in command
      ? (attachmentIds.length
        ? { content: command.content, priority: command.priority, attachment_ids: attachmentIds }
        : { content: command.content, priority: command.priority })
      : command;
    if ('content' in command) {
      draft.value = '';
      pendingPromptSeq += 1;
      optimisticId = `optimistic-${pendingPromptSeq}`;
      optimisticPrompts.value = [
        ...optimisticPrompts.value,
        {
          id: optimisticId,
          content: command.content,
          priority: command.priority,
          ...(queuedAttachments.length ? { attachments: queuedAttachments } : {}),
        },
      ];
    } else if (command.action === PromptEditAction.PROMOTE) {
      // 提优操作先乐观切换为 asap，让消息立刻从队列移到对话区。
      serverQueuedPrompts.value = serverQueuedPrompts.value.map(item => (
        item.id === command.id ? { ...item, priority: PromptPriority.ASAP } : item
      ));
    }
    try {
      const items = await changeConversationPrompt(project, number, id, wireCommand);
      if (token !== enterToken || runId.value !== id) return;
      if (optimisticId) {
        optimisticPrompts.value = optimisticPrompts.value.filter(item => item.id !== optimisticId);
      }
      applyQueue(items);
      return true;
    } catch (error) {
      if (token !== enterToken) return;
      if (optimisticId) {
        optimisticPrompts.value = optimisticPrompts.value.filter(item => item.id !== optimisticId);
      } else if (runId.value === id) {
        serverQueuedPrompts.value = prevQueue;
      }
      restore();
      Message({ theme: 'warning', message: formatPromptErrorMessage(error) });
      await refreshQueue();
    } finally {
      if (optimisticId) {
        optimisticPrompts.value = optimisticPrompts.value.filter(item => item.id !== optimisticId);
      }
      if (token === enterToken) changingPrompt.value = false;
    }
  };

  const removeMessagesById = (ids: string[]) => {
    const idSet = new Set(ids);
    for (let index = messages.value.length - 1; index >= 0; index--) {
      if (idSet.has(messages.value[index].id)) messages.value.splice(index, 1);
    }
  };

  interface ExecuteRunOptions {
    payload: StartRunRequest;
    liveAssistant: ChatMessage;
    /** 后端直接拒绝（4xx/5xx）或抛错时的收尾钩子；返回 true 表示已完成错误展示与清理。 */
    onError: (error: unknown, refused: boolean) => Promise<boolean>;
  }

  /**
   * 发起一轮 `/runs/` SSE 并推进界面状态，供普通发送消息与提交澄清回答共用。
   */
  const executeRun = async ({ payload, liveAssistant, onError }: ExecuteRunOptions) => {
    const runProjectId = projectId.value;
    const runNumber = conversationNumber.value;
    if (!runProjectId || runNumber == null) return false;

    const runGeneration = liveRunGeneration;
    // 读 SSE 时游标不前进，所以它一直是「这一轮之前」的位置。
    const seqBeforeRun = uiEventSeq.value;
    consecutiveAttachFailures = 0;
    const controller = new AbortController();
    liveRunAbort = controller;

    syncApplyCtx();
    runEndedWithError.value = false;
    failedRunMayHaveChangedWorkspace.value = false;
    status.value = 'thinking';
    runId.value = null;
    serverQueuedPrompts.value = [];
    pendingPrompts.value = [];
    optimisticPrompts.value = [];
    awaitingRunStart.value = true;

    // 本轮开始输出或已经失败后就不再提示：迟到的状态查询不能把提示又盖回去。
    let preparingOver = false;
    const showPreparingRuntime = () => {
      if (
        !preparingOver
        && liveRunGeneration === runGeneration
        && projectId.value === runProjectId
        && conversationNumber.value === runNumber
      ) {
        liveAssistant.progress = PREPARING_RUNTIME_TEXT;
      }
    };

    // 已知没有可用运行环境：这一轮要先准备环境，可能要几十秒，先说清楚在等什么。
    if (!runtimeReady.value) showPreparingRuntime();

    // 手里的状态可能早已过期（离开半小时回来，运行环境已被回收），所以和发消息并行再问一次。
    // 只看 runtime_ready，不走 applyState：它会按 running=false 把「正在回复」改回空闲。
    // 失败不弹窗，最多是少一句提示。
    getConversation(runProjectId, runNumber, { globalError: false })
      .then((state) => {
        if (!state.runtime_ready) showPreparingRuntime();
      })
      .catch(() => undefined);

    try {
      return await runLiveStream({
        mode: 'start',
        controller,
        runGeneration,
        runProjectId,
        runNumber,
        seqBeforeRun,
        liveAssistant,
        openStream: async (stillCurrent) => {
          // 「拉起预览」还在拉这个会话的 Runtime 时先等它回来，失败也照常发。两边同时拉，跨 worker 时
          // 后到的这一轮会被 AGENT_WORKSPACE_BUSY 拒掉。它回来时 Runtime 已经起来并恢复好，这一轮
          // 本来也要做这些，几乎不多等。
          const pendingPreview = previewStartInFlight;
          if (pendingPreview?.projectId === runProjectId && pendingPreview.number === runNumber) {
            await pendingPreview.done;
            if (!stillCurrent()) return null;
          }
          return startConversationRun(runProjectId, runNumber, payload, controller.signal);
        },
        onFirstEvent: () => {
          preparingOver = true;
          // 开始输出，运行环境已就绪。只清自己设的那句，事件带来的进度留给 applyResult。
          if (liveAssistant.progress === PREPARING_RUNTIME_TEXT) liveAssistant.progress = '';
        },
        onError: async (error) => {
          const refused = error instanceof RequestError;
          const handled = await onError(error, refused);
          if (!handled) {
            const detail = error instanceof Error ? error.message : '发起对话失败';
            liveAssistant.tone = 'error';
            const textBlock = liveAssistant.blocks.find(block => block.type === 'text');
            if (textBlock && !textBlock.text) {
              textBlock.text = detail;
            } else {
              liveAssistant.blocks.push({ type: 'text', text: detail });
            }
          }
          return { refused };
        },
      });
    } finally {
      preparingOver = true;
    }
  };

  const sendMessage = async (
    text: string,
    attachments: ChatAttachment[] = [],
    modelId?: string,
    lifecycle?: ChatSendLifecycle,
  ) => {
    const content = text.trim();
    const readyAttachments = attachments.filter(attachment => (
      attachment.status === 'ready' && Boolean(attachment.attachmentId)
    ));
    const attachmentIds = [...new Set(readyAttachments
      .map(attachment => attachment.attachmentId)
      .filter((id): id is string => Boolean(id)))];
    const restoreRejectedDraft = () => {
      try {
        lifecycle?.onRejected?.();
      } catch (error) {
        console.error('[project] 恢复被拒绝的草稿失败', error);
      }
    };
    if (
      (!content && !attachmentIds.length)
      || attachments.length !== readyAttachments.length
      || attachmentIds.length !== readyAttachments.length
      || attachmentIds.length > MAX_ATTACHMENT_COUNT
      || (
        readyAttachments.some(attachment => attachment.kind === 'image')
        && !modelCatalogStore.supportsImageInput
      )
      || busy.value
      || !projectId.value
      || conversationNumber.value == null
      || !isLive.value
    ) {
      restoreRejectedDraft();
      return;
    }

    // 自己发消息就改由这条 SSE 来画。补历史如果还在飞，不能再写进同一条消息。
    stopCatchUp();
    liveRunGeneration += 1;
    deliveryHint.value = null;
    const previousPending = [...pendingQuestions.value];
    pendingQuestions.value = [];

    const userMessage: ChatMessage = {
      id: createId(),
      role: 'user',
      blocks: [
        ...(content ? [{ type: 'text' as const, text: content }] : []),
        ...readyAttachments.map(attachment => toAttachmentBlock({
          kind: attachment.kind === 'image' ? 'image' : 'file',
          filename: attachment.name,
          size: attachment.size,
          url: attachment.url,
          preview: attachment.preview,
        })),
      ],
    };
    const assistantMessage: ChatMessage = {
      id: createId(),
      role: 'assistant',
      blocks: [{ type: 'text', text: '' }],
    };

    messages.value.push(userMessage, assistantMessage);
    // 经响应式代理改 progress / blocks：直接改原始对象，界面不会跟着变。
    const liveAssistant = messages.value[messages.value.length - 1];

    await executeRun({
      payload: createStartRunRequest(content, modelId, attachmentIds),
      liveAssistant,
      onError: async (error, refused) => {
        if (refused) {
          restoreRejectedDraft();
          pendingQuestions.value = previousPending;
        }
        const modelUnavailable = isApiError(error, ApiErrorCode.MODEL_NOT_AVAILABLE);
        const imageInputUnsupported = isApiError(error, ApiErrorCode.MODEL_IMAGE_INPUT_UNSUPPORTED);
        const attachmentNotFound = isApiError(error, ApiErrorCode.ATTACHMENT_NOT_FOUND);
        const attachmentAlreadyUsed = isApiError(error, ApiErrorCode.ATTACHMENT_ALREADY_USED);
        if (imageInputUnsupported) {
          try {
            lifecycle?.onImageInputUnsupported?.();
          } catch (lifecycleError) {
            console.error('[project] 更新图片模型能力失败', lifecycleError);
          }
          removeMessagesById([userMessage.id, assistantMessage.id]);
          resetApplyCtx();
          Message({ theme: 'warning', message: '当前模型不支持图片输入' });
          return true;
        }
        const textBlock = liveAssistant.blocks.find(block => block.type === 'text');
        let detail = error instanceof Error ? error.message : '发起对话失败';
        if (modelUnavailable) detail = '该模型已不可用，请重新选择后重试。';
        else if (attachmentNotFound) detail = '附件已不可用，请重新添加后重试。';
        else if (attachmentAlreadyUsed) detail = '附件已经随另一轮发出，请重新添加后重试。';
        liveAssistant.tone = 'error';
        if (textBlock && !textBlock.text) {
          textBlock.text = detail;
        } else {
          liveAssistant.blocks.push({ type: 'text', text: detail });
        }
        if (modelUnavailable) {
          Message({ theme: 'warning', message: '该模型已不可用' });
          await modelCatalogStore.recoverFromUnavailableModel();
        }
        if (attachmentNotFound || attachmentAlreadyUsed) {
          try {
            lifecycle?.onAttachmentsInvalid?.(attachmentIds);
          } catch (lifecycleError) {
            console.error('[project] 清理失效附件草稿失败', lifecycleError);
          }
          Message({ theme: 'warning', message: detail });
        }
        return true;
      },
    });
  };

  /**
   * 提交待确认问题的回答（或跳过）以继续被暂停的对话。
   *
   * 不会新增用户气泡（与后端不写 `ConversationUserMessage` 对齐，确保历史回放一致）；
   * 续跑回复接到这一轮已有的助手消息上，和提问卡片同一张气泡。没有助手消息时才新开一条。
   * 拒绝时若那条仍是空占位则撤回，提问卡片本身不会被清掉。
   */
  const answerQuestions = async (
    responses: AskUserResponseInput[],
    modelId?: string,
  ): Promise<boolean> => {
    if (
      !responses.length
      || busy.value
      || !projectId.value
      || conversationNumber.value == null
      || !isLive.value
    ) {
      return false;
    }

    stopCatchUp();
    liveRunGeneration += 1;
    const previousPending = [...pendingQuestions.value];
    // 一轮极少数情况下可能挂起多个 ask_user_question 调用，后端要求一次提交覆盖全部 tool_call_id。
    const coveredIds = new Set(responses.map(item => item.tool_call_id));
    const normalizedResponses: AskUserResponseInput[] = [
      ...responses,
      ...previousPending
        .filter(item => !coveredIds.has(item.tool_call_id))
        .map(item => ({ tool_call_id: item.tool_call_id, answers: [], cancelled: true })),
    ];
    pendingQuestions.value = [];

    let liveAssistant = currentTurnAssistant(messages.value);
    if (!liveAssistant) {
      messages.value.push({
        id: createId(),
        role: 'assistant',
        blocks: [{ type: 'text', text: '' }],
      });
      liveAssistant = messages.value[messages.value.length - 1];
    }

    return executeRun({
      payload: createAnswerRunRequest(normalizedResponses, modelId),
      liveAssistant,
      onError: async (error, refused) => {
        // 续跑请求在服务端被拒：只撤回仍是空占位的助手气泡，提问卡片有内容不会走到这里。
        if (refused && !messageHasContent(liveAssistant)) {
          removeMessagesById([liveAssistant.id]);
        }
        if (isApiError(error, ApiErrorCode.ASK_USER_CONFLICT)) {
          try {
            await syncConversationOnce();
            Message({ theme: 'warning', message: '待确认问题状态已变化，已同步最新对话' });
          } catch {
            pendingQuestions.value = previousPending;
            Message({
              theme: 'error',
              message: '待确认问题状态同步失败，已保留原问题，请刷新后重试',
            });
          }
          return true;
        }
        if (refused) {
          pendingQuestions.value = previousPending;
        }
        if (isApiError(error, ApiErrorCode.ASK_USER_RESPONSE_INVALID)) {
          Message({
            theme: 'warning',
            message: error instanceof Error ? error.message : '回答内容不符合要求，请检查后重试',
          });
          return true;
        }
        if (isApiError(error, ApiErrorCode.MODEL_NOT_AVAILABLE)) {
          Message({ theme: 'warning', message: '该模型已不可用' });
          await modelCatalogStore.recoverFromUnavailableModel();
          return true;
        }
        if (refused) {
          Message({
            theme: 'error',
            message: error instanceof Error ? error.message : '提交回答失败',
          });
          return true;
        }
        return false;
      },
    });
  };

  /**
   * 手动重新查询会话状态并重新绑定，用于 `delivery_hint="unconfirmed"` 的手动复查。
   */
  const recheckConversation = async (): Promise<RuntimeStateResponse | null> => {
    const targetProjectId = projectId.value;
    const targetNumber = conversationNumber.value;
    if (!targetProjectId || targetNumber == null || busy.value) return null;
    enterToken += 1;
    const token = enterToken;
    entering.value = true;
    try {
      const state = await getConversation(targetProjectId, targetNumber);
      if (
        token !== enterToken
        || projectId.value !== targetProjectId
        || conversationNumber.value !== targetNumber
      ) {
        return null;
      }
      await bindConversation(state);
      return state;
    } finally {
      if (token === enterToken) entering.value = false;
    }
  };

  return {
    projectId,
    projectName,
    intRenamingStatus,
    conversationNumber,
    conversationId,
    isLive,
    liveNumber,
    uiEventSeq,
    running,
    runId,
    canPrompt,
    changingPrompt,
    draft,
    restoredDraftAttachments,
    consumeRestoredDraftAttachments,
    queuedPrompts,
    changePrompt,
    pendingQuestions,
    hasPendingQuestions,
    stopping,
    canStop,
    replicationPending,
    entering,
    deliveryHint,
    previewStarting,
    previewStartSeq,
    runEndedWithError,
    failedRunMayHaveChangedWorkspace,
    failedRunPreviewSyncSeq,
    messages,
    status,
    busy,
    loadingEarlier,
    hasEarlierHistory,
    viewingArchive,
    canReturnToLive,
    reset,
    enterProject,
    loadEarlierHistory,
    openConversation,
    recheckConversation,
    startFreshConversation,
    returnToLiveConversation,
    fetchLiveConversation,
    fetchArchivedConversations,
    markCreatedProject,
    consumeCreatedProject,
    setProjectName,
    pollProjectIntRenaming,
    sendMessage,
    answerQuestions,
    stopRun,
  };
});
