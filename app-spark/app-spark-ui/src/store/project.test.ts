import assert from 'node:assert/strict';
import { afterEach, beforeEach, test } from 'node:test';

import { createPinia, setActivePinia } from 'pinia';
import { watch } from 'vue';
import RequestError from '../http/fetch/request-error.ts';
import type { RuntimeStateResponse } from '../http/types.ts';
import { callsOf, handlers, resetApi } from '../test-support/http-api.ts';
import { shownMessages } from '../test-support/message.ts';
import { useProjectStore } from './project.ts';

const PROJECT = 'p1';
const NUMBER = 1;
const RUN = 'run-1';

const conversationState = (overrides: Partial<RuntimeStateResponse> = {}): RuntimeStateResponse => ({
  number: NUMBER,
  conversation_id: 'c1',
  is_live: true,
  closed_at: null,
  model: null,
  context_version: 0,
  log_seq: 0,
  ui_event_seq: 0,
  running: false,
  dev_server_status: null,
  replication_pending: false,
  runtime_ready: true,
  run_id: null,
  ...overrides,
});

/** 一条由测试逐条喂事件的 SSE 响应。 */
const controlledSse = () => {
  let controller!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({
    start(value) {
      controller = value;
    },
  });
  const encoder = new TextEncoder();
  return {
    response: new Response(body),
    send: (event: Record<string, unknown>) => {
      controller.enqueue(encoder.encode(`data: ${JSON.stringify(event)}\n\n`));
    },
    close: () => controller.close(),
    /** 连接在半路断了：本服务重启、网络中断都是这样。 */
    drop: () => controller.error(new TypeError('network error')),
  };
};

/** 等排着的 Promise 回调和 SSE 读取都跑完。 */
const settle = () => new Promise(resolve => setTimeout(resolve, 0));

let store: ReturnType<typeof useProjectStore>;
let serverState: RuntimeStateResponse;

beforeEach(async () => {
  resetApi();
  shownMessages.length = 0;
  setActivePinia(createPinia());
  serverState = conversationState();
  handlers.getConversation = async () => serverState;
  handlers.listHistory = async () => ({ records: [], next_cursor: null, last_seq: 0 });
  handlers.stopConversationRun = async (_project, _number, runId) => ({ run_id: runId, stopping: true });
  store = useProjectStore();
  await store.enterProject(PROJECT, NUMBER);
});

afterEach(() => {
  // 停掉还在等的补历史轮询。
  store.reset();
});

test('RUN_STARTED 之前按下的停止，等 RUN_STARTED 到了补发一次', async () => {
  const sse = controlledSse();
  handlers.startConversationRun = async () => sse.response;
  const sending = store.sendMessage('做个番茄钟');
  await settle();

  assert.equal(store.canStop, true);
  await store.stopRun();
  assert.equal(store.stopping, true);
  assert.deepEqual(callsOf('stopConversationRun'), []);

  sse.send({ type: 'RUN_STARTED', runId: RUN });
  await settle();
  assert.deepEqual(callsOf('stopConversationRun'), [[PROJECT, NUMBER, RUN]]);

  sse.send({ type: 'RUN_FINISHED', outcome: { type: 'cancelled' } });
  sse.close();
  await sending;

  assert.equal(store.status, 'idle');
  assert.equal(store.stopping, false);
  assert.deepEqual(callsOf('stopConversationRun'), [[PROJECT, NUMBER, RUN]]);
  const reply = store.messages[store.messages.length - 1];
  assert.equal(reply.stopped, true);
  // 被停下的一轮标「已停止」，不再补「本轮对话已结束。」。
  assert.equal(reply.blocks.some(block => block.text), false);
});

test('RUN_STARTED 之前按下停止、SSE 又在 RUN_STARTED 之前断开，恢复时补发停止', async () => {
  const sse = controlledSse();
  const reattachedSse = controlledSse();
  handlers.startConversationRun = async () => sse.response;
  handlers.streamConversationRun = async () => reattachedSse.response;
  const sending = store.sendMessage('做个番茄钟');
  await settle();
  await store.stopRun();

  // 断开时 Runtime 已经接下这一轮，会话状态里有它的 run ID。
  serverState = conversationState({ running: true, run_id: RUN, ui_event_seq: 3 });
  sse.drop();
  await sending;

  assert.deepEqual(callsOf('stopConversationRun'), [[PROJECT, NUMBER, RUN]]);
  assert.equal(store.stopping, true);
  assert.equal(store.status, 'thinking');
  reattachedSse.close();
});

test('SSE 断开时这一轮已经结束，不再补发停止', async () => {
  const sse = controlledSse();
  handlers.startConversationRun = async () => sse.response;
  const sending = store.sendMessage('做个番茄钟');
  await settle();
  await store.stopRun();

  serverState = conversationState({ ui_event_seq: 3 });
  sse.drop();
  await sending;

  assert.deepEqual(callsOf('stopConversationRun'), []);
  assert.equal(store.status, 'idle');
  assert.equal(store.stopping, false);
});

test('/runs/ 直接拒绝时通知输入框恢复草稿', async () => {
  handlers.startConversationRun = async () => {
    throw new RequestError('VALIDATION_ERROR', '请求未通过校验');
  };
  let rejected = 0;

  await store.sendMessage('做个番茄钟', [], undefined, {
    onRejected: () => {
      rejected += 1;
    },
  });

  assert.equal(rejected, 1);
});

test('SSE 已建立后的 RUN_ERROR 不恢复已发送草稿', async () => {
  const sse = controlledSse();
  handlers.startConversationRun = async () => sse.response;
  let replicationReads = 0;
  handlers.getConversation = async () => {
    if (!serverState.replication_pending) return serverState;
    replicationReads += 1;
    return replicationReads === 1
      ? serverState
      : conversationState({ ui_event_seq: 4 });
  };
  const historyCallsBeforeRun = callsOf('listHistory').length;
  let rejected = 0;
  const sending = store.sendMessage('做个番茄钟', [], undefined, {
    onRejected: () => {
      rejected += 1;
    },
  });
  await settle();

  sse.send({ type: 'RUN_STARTED', runId: RUN });
  sse.send({
    type: 'RUN_ERROR',
    message: 'status_code: 400, model_name: deepseek-v4-flash, body: model request failed',
  });
  serverState = conversationState({ ui_event_seq: 3, replication_pending: true });
  sse.close();
  await sending;

  assert.equal(rejected, 0);
  assert.equal(store.runEndedWithError, true);
  assert.equal(store.failedRunMayHaveChangedWorkspace, false);
  assert.equal(store.failedRunPreviewSyncSeq, 1);
  assert.equal(store.uiEventSeq, 4);
  assert.equal(store.busy, false);
  assert.equal(callsOf('listHistory').length, historyCallsBeforeRun);
});

test('修改工作区后才 RUN_ERROR 会要求最终预览重载', async () => {
  const sse = controlledSse();
  handlers.startConversationRun = async () => sse.response;
  const sending = store.sendMessage('改一下首页');
  await settle();

  sse.send({ type: 'RUN_STARTED', runId: RUN });
  sse.send({ type: 'TOOL_CALL_START', toolCallId: 'tool-1', toolCallName: 'write_file' });
  sse.send({ type: 'TOOL_CALL_RESULT', toolCallId: 'tool-1', content: 'ok' });
  sse.send({
    type: 'RUN_ERROR',
    message: 'status_code: 400, model_name: deepseek-v4-flash, body: later model request failed',
  });
  serverState = conversationState({ ui_event_seq: 4 });
  sse.close();
  await sending;

  assert.equal(store.runEndedWithError, true);
  assert.equal(store.failedRunMayHaveChangedWorkspace, true);
  assert.equal(store.failedRunPreviewSyncSeq, 1);
});

test('API 补出的 Runtime 断流错误仍按历史恢复', async () => {
  const sse = controlledSse();
  handlers.startConversationRun = async () => sse.response;
  const historyCallsBeforeRun = callsOf('listHistory').length;
  const sending = store.sendMessage('做个番茄钟');
  await settle();

  sse.send({ type: 'RUN_STARTED', runId: RUN });
  sse.send({
    type: 'RUN_ERROR',
    message: 'The Agent Runtime stopped responding: connection reset',
  });
  serverState = conversationState({ ui_event_seq: 3 });
  sse.close();
  await sending;

  assert.equal(store.runEndedWithError, false);
  assert.equal(store.failedRunPreviewSyncSeq, 0);
  assert.equal(callsOf('listHistory').length, historyCallsBeforeRun + 1);
});

test('无法识别的 RUN_ERROR 保守地按历史恢复', async () => {
  const sse = controlledSse();
  handlers.startConversationRun = async () => sse.response;
  const historyCallsBeforeRun = callsOf('listHistory').length;
  const sending = store.sendMessage('做个番茄钟');
  await settle();

  sse.send({ type: 'RUN_STARTED', runId: RUN });
  sse.send({ type: 'RUN_ERROR', message: 'unknown runtime error' });
  serverState = conversationState({ ui_event_seq: 3 });
  sse.close();
  await sending;

  assert.equal(store.runEndedWithError, false);
  assert.equal(store.failedRunPreviewSyncSeq, 0);
  assert.equal(callsOf('listHistory').length, historyCallsBeforeRun + 1);
});

/** 进入一个正在跑的会话：run ID 来自会话状态。 */
const enterRunningConversation = async () => {
  const sse = controlledSse();
  handlers.streamConversationRun = async () => sse.response;
  serverState = conversationState({ running: true, run_id: RUN });
  await store.enterProject(PROJECT, NUMBER);
  assert.equal(store.canStop, true);
  return sse;
};

const prompt = { id: 'p-1', content: '增加帮助入口', priority: 'when_idle' } as const;

test('刷新从运行状态恢复队列，提优和撤回后用返回的队列替换', async () => {
  serverState = conversationState({ running: true, run_id: RUN, queued_prompts: [prompt] });
  handlers.streamConversationRun = () => controlledSse().response;
  await store.enterProject(PROJECT, NUMBER);
  assert.deepEqual(store.queuedPrompts, [prompt]);
  let resolvePromote!: (items: typeof prompt[]) => void;
  handlers.changeConversationPrompt = () => new Promise((resolve) => { resolvePromote = resolve; });
  const promoting = store.changePrompt({ id: prompt.id, action: 'promote' });
  // 接口未返回时先乐观切换为 asap，让消息立刻进入对话区。
  assert.equal(store.queuedPrompts[0].priority, 'asap');
  resolvePromote([{ ...prompt, priority: 'asap' }]);
  await promoting;
  assert.equal(store.queuedPrompts[0].priority, 'asap');
  handlers.changeConversationPrompt = () => [];
  assert.equal(await store.changePrompt({ id: prompt.id, action: 'remove' }), true);
  assert.deepEqual(store.queuedPrompts, []);
  assert.equal(callsOf('startConversationRun').length, 0);

  // 另一端已经投递时不可把原文再取回输入框。
  handlers.changeConversationPrompt = () => { throw new RequestError('PROMPT_NOT_PENDING', '已投递'); };
  serverState = { ...serverState, queued_prompts: [] };
  assert.ok(!await store.changePrompt({ id: prompt.id, action: 'remove' }));
});

test('投递先于入队响应到达时不重复排队，回放时也只有一条用户消息', async () => {
  const stream = await enterRunningConversation();
  let accept!: (items: typeof prompt[]) => void;
  handlers.changeConversationPrompt = () => new Promise((resolve) => { accept = resolve; });
  const pending = store.changePrompt({ content: prompt.content, priority: 'when_idle' });
  // 请求发出后立即乐观进入队列，不出现空白闪烁。
  assert.equal(store.queuedPrompts.length, 1);
  assert.equal(store.queuedPrompts[0].content, prompt.content);
  const delivery = {
    type: 'ACTIVITY_SNAPSHOT',
    activityType: 'pydantic_ai_enqueued_messages',
    messageId: prompt.id,
    content: { messages: [{ role: 'user', content: prompt.content }] },
  };
  stream.send(delivery);
  await settle();
  accept([prompt]);
  await pending;
  assert.deepEqual(store.queuedPrompts, []);
  assert.equal(store.messages.filter(item => item.id === prompt.id).length, 1);

  serverState = conversationState();
  handlers.listHistory = () => ({ records: [delivery, delivery].map(event => ({ ui_event: { event } })) });
  await store.enterProject(PROJECT, NUMBER);
  assert.deepEqual(store.messages.map(item => item.blocks[0].text), [prompt.content]);
});

test('打断重发等旧轮收尾，只发新指令，未投递项留在草稿', async () => {
  const stream = await enterRunningConversation();
  handlers.changeConversationPrompt = () => [prompt];
  await store.changePrompt({ content: prompt.content, priority: 'when_idle' });
  const next = controlledSse();
  handlers.startConversationRun = () => next.response;
  const replacement = store.changePrompt({ content: '改做首页', priority: 'replace' });
  await settle();
  assert.deepEqual(callsOf('stopConversationRun'), [[PROJECT, NUMBER, RUN]]);
  assert.deepEqual(callsOf('startConversationRun'), []);
  serverState = conversationState();
  stream.send({ type: 'RUN_FINISHED', outcome: { type: 'cancelled' } });
  stream.close();
  await replacement;
  assert.equal(store.draft, prompt.content);
  assert.deepEqual(callsOf('startConversationRun').map(args => args[2]), [{ content: '改做首页' }]);
});

test('队列被拒不盖掉新草稿，切会话不带走草稿', async () => {
  await enterRunningConversation();
  handlers.changeConversationPrompt = () => { throw new RequestError('RUN_NOT_RUNNING', '本轮已结束'); };
  const pending = store.changePrompt({ content: '补充', priority: 'asap' });
  store.draft = '新草稿';
  await pending;
  assert.equal(store.draft, '新草稿\n补充');
  store.reset();
  assert.equal(store.draft, '');
});

test('准备运行环境期间支持本地排队、提优和撤回，拿到 RUN_STARTED 后按序补发', async () => {
  const sse = controlledSse();
  handlers.startConversationRun = async () => sse.response;
  const sending = store.sendMessage('做个番茄钟');
  await settle();

  assert.equal(store.runId, null);
  assert.equal(store.canPrompt, true);

  store.draft = '第一条补充';
  assert.equal(await store.changePrompt({ content: '第一条补充', priority: 'when_idle' }), true);
  assert.equal(store.draft, '');
  assert.equal(await store.changePrompt({ content: '第二条补充', priority: 'when_idle' }), true);
  assert.equal(store.queuedPrompts.length, 2);
  assert.equal(callsOf('changeConversationPrompt').length, 0);

  const [first, second] = store.queuedPrompts;
  assert.equal(await store.changePrompt({ id: first.id, action: 'promote' }), true);
  assert.equal(await store.changePrompt({ id: second.id, action: 'remove' }), true);
  assert.deepEqual(
    store.queuedPrompts.map(({ content, priority }) => ({ content, priority })),
    [{ content: '第一条补充', priority: 'asap' }],
  );

  handlers.changeConversationPrompt = () => [{ id: 'srv-1', content: '第一条补充', priority: 'asap' }];
  sse.send({ type: 'RUN_STARTED', runId: RUN });
  await settle();

  assert.deepEqual(callsOf('changeConversationPrompt'), [
    [PROJECT, NUMBER, RUN, { content: '第一条补充', priority: 'asap' }],
  ]);
  assert.deepEqual(store.queuedPrompts, [{ id: 'srv-1', content: '第一条补充', priority: 'asap' }]);

  sse.send({ type: 'RUN_FINISHED' });
  sse.close();
  await sending;
});

test('运行中追加带图片附件的消息会提交 attachment_ids，失败或停轮时退回草稿与附件', async () => {
  const stream = await enterRunningConversation();
  const imgAttachment = {
    localId: 'loc-1',
    file: null,
    attachmentId: 'att-img-1',
    mimeType: 'image/png',
    kind: 'image' as const,
    preview: '/api/projects/demo/conversations/1/attachments/att-img-1/content/',
    url: '/api/projects/demo/conversations/1/attachments/att-img-1/content/',
    name: 'shot.png',
    size: 512,
    status: 'ready' as const,
  };

  let resolveAdd!: (items: typeof prompt[]) => void;
  handlers.changeConversationPrompt = () => new Promise((resolve) => { resolveAdd = resolve; });
  const adding = store.changePrompt({
    content: '',
    priority: 'asap',
    attachments: [imgAttachment],
  });
  // 0ms 乐观展示附件，不等待接口返回。
  assert.equal(store.queuedPrompts.length, 1);
  assert.equal(store.queuedPrompts[0].attachments?.[0].id, 'att-img-1');
  assert.deepEqual(callsOf('changeConversationPrompt'), [
    [PROJECT, NUMBER, RUN, { content: '', priority: 'asap', attachment_ids: ['att-img-1'] }],
  ]);

  resolveAdd([
    {
      id: 'srv-img',
      content: '',
      priority: 'asap',
      attachments: [
        {
          id: 'att-img-1',
          filename: 'shot.png',
          mime_type: 'image/png',
          size: 512,
          url: imgAttachment.url,
        },
      ],
    },
  ]);
  await adding;

  // 未投递就被停轮时，附件与草稿一同退回给输入框恢复。
  stream.send({ type: 'RUN_FINISHED', outcome: { type: 'cancelled' } });
  stream.close();
  await settle();
  assert.deepEqual(store.queuedPrompts, []);
  const restored = store.consumeRestoredDraftAttachments();
  assert.equal(restored.length, 1);
  assert.equal(restored[0].id, 'att-img-1');
  assert.deepEqual(store.consumeRestoredDraftAttachments(), []);
});

test('准备运行环境期间停止退回草稿，打断重发等 RUN_STARTED 后停旧轮并发送新指令', async () => {
  const firstSse = controlledSse();
  handlers.startConversationRun = async () => firstSse.response;
  const firstSending = store.sendMessage('初始指令');
  await settle();

  await store.changePrompt({ content: '排队中', priority: 'when_idle' });
  await store.stopRun();
  assert.equal(store.draft, '排队中');
  assert.deepEqual(store.queuedPrompts, []);
  firstSse.send({ type: 'RUN_STARTED', runId: RUN });
  await settle();
  assert.deepEqual(callsOf('stopConversationRun'), [[PROJECT, NUMBER, RUN]]);
  assert.deepEqual(callsOf('changeConversationPrompt'), []);
  firstSse.send({ type: 'RUN_FINISHED', outcome: { type: 'cancelled' } });
  firstSse.close();
  await firstSending;

  store.draft = '';
  const secondSse = controlledSse();
  const thirdSse = controlledSse();
  let starts = 0;
  handlers.startConversationRun = async () => {
    starts += 1;
    return starts === 1 ? secondSse.response : thirdSse.response;
  };
  const secondSending = store.sendMessage('旧指令');
  await settle();

  await store.changePrompt({ content: '未发出补充', priority: 'when_idle' });
  await store.changePrompt({ content: '改做首页', priority: 'replace' });
  assert.equal(store.draft, '未发出补充');
  assert.equal(store.stopping, true);

  serverState = conversationState();
  secondSse.send({ type: 'RUN_STARTED', runId: 'run-2' });
  secondSse.send({ type: 'RUN_FINISHED', outcome: { type: 'cancelled' } });
  secondSse.close();
  await secondSending;
  await settle();

  assert.deepEqual(callsOf('stopConversationRun').at(-1), [PROJECT, NUMBER, 'run-2']);
  assert.deepEqual(callsOf('startConversationRun').map(args => args[2]).slice(-2), [
    { content: '旧指令' },
    { content: '改做首页' },
  ]);
  assert.equal(store.draft, '未发出补充');
  thirdSse.send({ type: 'RUN_FINISHED' });
  thirdSse.close();
  await settle();
});

test('要停的那一轮已经结束，不算失败', async () => {
  await enterRunningConversation();
  handlers.stopConversationRun = async () => {
    throw new RequestError('RUN_NOT_RUNNING', 'run is not running');
  };
  await store.stopRun();

  assert.equal(store.stopping, true);
  assert.deepEqual(shownMessages, []);
});

test('停止请求失败时提示，并放开按钮好再试', async () => {
  await enterRunningConversation();
  handlers.stopConversationRun = async () => {
    throw new RequestError('INTERNAL_ERROR', '停不下来');
  };
  await store.stopRun();

  assert.equal(store.stopping, false);
  assert.equal(store.canStop, true);
  assert.equal(shownMessages.length, 1);
});

const samplePendingQuestion = {
  tool_call_id: 'call-ask-1',
  questions: [
    {
      header: 'Style',
      question: 'Choose a visual style',
      options: [{ label: 'Minimal' }, { label: 'Bold' }],
      multi_select: false,
    },
  ],
};

test('冷 Runtime 由预览恢复后重新同步 pendingQuestions', async () => {
  const coldState = conversationState({
    runtime_ready: false,
    pending_questions: [],
  });
  const restoredState = conversationState({
    runtime_ready: true,
    pending_questions: [samplePendingQuestion],
  });
  let stateReads = 0;
  handlers.listConversations = async () => ({
    count: 1,
    items: [{
      number: NUMBER,
      conversation_id: 'c1',
      is_live: true,
      created_at: '2026-12-01T00:00:00Z',
      closed_at: null,
    }],
  });
  handlers.getConversation = async () => {
    stateReads += 1;
    return stateReads === 1 ? coldState : restoredState;
  };
  handlers.startConversationPreview = async () => ({ outcome: 'starting' });

  await store.enterProject(PROJECT);
  await settle();

  assert.equal(stateReads, 2);
  assert.deepEqual(store.pendingQuestions, [samplePendingQuestion]);
});

test('ask_user_question 暂停后暴露 pendingQuestions 且不补「本轮对话已结束。」，回答后原地更新卡片并续跑', async () => {
  const pauseSse = controlledSse();
  handlers.startConversationRun = async () => pauseSse.response;
  const firstTurn = store.sendMessage('帮我做个记账应用');
  await settle();

  pauseSse.send({ type: 'RUN_STARTED', runId: 'run-pause' });
  pauseSse.send({
    type: 'TOOL_CALL_START',
    toolCallId: 'call-ask-1',
    toolCallName: 'ask_user_question',
  });
  pauseSse.send({
    type: 'TOOL_CALL_ARGS',
    toolCallId: 'call-ask-1',
    delta: JSON.stringify({ questions: samplePendingQuestion.questions }),
  });
  pauseSse.send({ type: 'TOOL_CALL_END', toolCallId: 'call-ask-1' });
  serverState = conversationState({
    ui_event_seq: 4,
    pending_questions: [samplePendingQuestion],
  });
  pauseSse.send({ type: 'RUN_FINISHED' });
  pauseSse.close();
  await firstTurn;

  assert.equal(store.status, 'idle');
  assert.equal(store.hasPendingQuestions, true);
  assert.deepEqual(store.pendingQuestions, [samplePendingQuestion]);
  const pausedReply = store.messages[store.messages.length - 1];
  // 卡片本身是可见内容，不应在上方多补一句「本轮对话已结束。」。
  assert.equal(pausedReply.blocks.some(block => block.type === 'text' && Boolean(block.text)), false);
  const askBlock = pausedReply.blocks.find(block => block.type === 'ask-user');
  assert.equal(askBlock?.askUser?.state, 'pending');

  const resumeSse = controlledSse();
  handlers.startConversationRun = async () => resumeSse.response;
  const userMessageCountBefore = store.messages.filter(item => item.role === 'user').length;
  const answering = store.answerQuestions([
    {
      tool_call_id: 'call-ask-1',
      answers: [{ header: 'Style', selected: ['Bold'] }],
      cancelled: false,
    },
  ], 'model-x');
  await settle();

  // 回答不新增用户气泡，只发 ask_user_responses。
  assert.equal(store.messages.filter(item => item.role === 'user').length, userMessageCountBefore);
  const lastRunCall = callsOf('startConversationRun')[callsOf('startConversationRun').length - 1];
  assert.deepEqual(lastRunCall[2], {
    ask_user_responses: [
      {
        tool_call_id: 'call-ask-1',
        answers: [{ header: 'Style', selected: ['Bold'] }],
        cancelled: false,
      },
    ],
    model_id: 'model-x',
  });

  resumeSse.send({ type: 'RUN_STARTED', runId: 'run-resume' });
  resumeSse.send({
    type: 'TOOL_CALL_RESULT',
    toolCallId: 'call-ask-1',
    content: JSON.stringify({ Style: ['Bold'] }),
  });
  resumeSse.send({ type: 'TEXT_MESSAGE_START', messageId: 'm2', role: 'assistant' });
  resumeSse.send({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'm2', delta: '好的，使用 Bold 风格。' });
  resumeSse.send({ type: 'TEXT_MESSAGE_END', messageId: 'm2' });
  serverState = conversationState({ ui_event_seq: 8, pending_questions: [] });
  resumeSse.send({ type: 'RUN_FINISHED' });
  resumeSse.close();
  const ok = await answering;

  assert.equal(ok, true);
  assert.equal(store.hasPendingQuestions, false);
  assert.equal(askBlock?.askUser?.state, 'answered');
  assert.deepEqual(askBlock?.askUser?.answers, { Style: ['Bold'] });
  const resumedReply = store.messages[store.messages.length - 1];
  assert.equal(resumedReply.blocks.some(block => block.text === '好的，使用 Bold 风格。'), true);
});

test('提交回答被 422 拒绝时保留挂起卡片并撤回空占位消息；409 冲突时同步服务端状态', async () => {
  serverState = conversationState({ pending_questions: [samplePendingQuestion] });
  await store.enterProject(PROJECT, NUMBER);
  assert.equal(store.hasPendingQuestions, true);
  const messageCountBefore = store.messages.length;

  handlers.startConversationRun = async () => {
    throw new RequestError('ASK_USER_RESPONSE_INVALID', 'Invalid option selected');
  };
  const invalidResult = await store.answerQuestions([
    {
      tool_call_id: 'call-ask-1',
      answers: [{ header: 'Style', selected: ['Unknown'] }],
      cancelled: false,
    },
  ]);

  assert.equal(invalidResult, false);
  assert.equal(store.messages.length, messageCountBefore);
  assert.deepEqual(store.pendingQuestions, [samplePendingQuestion]);
  assert.equal(shownMessages[shownMessages.length - 1].theme, 'warning');

  serverState = conversationState({ pending_questions: [] });
  handlers.startConversationRun = async () => {
    throw new RequestError('ASK_USER_CONFLICT', 'No pending questions');
  };
  const conflictResult = await store.answerQuestions([
    { tool_call_id: 'call-ask-1', answers: [], cancelled: true },
  ]);

  assert.equal(conflictResult, false);
  assert.equal(store.messages.length, messageCountBefore);
  assert.deepEqual(store.pendingQuestions, []);
  assert.equal(shownMessages[shownMessages.length - 1].theme, 'warning');
});

test('提交回答发生 409 且状态同步失败时恢复原答题入口', async () => {
  serverState = conversationState({ pending_questions: [samplePendingQuestion] });
  await store.enterProject(PROJECT, NUMBER);
  handlers.startConversationRun = async () => {
    throw new RequestError('ASK_USER_CONFLICT', 'No pending questions');
  };
  handlers.getConversation = async () => {
    throw new Error('state unavailable');
  };

  const result = await store.answerQuestions([
    { tool_call_id: 'call-ask-1', answers: [], cancelled: true },
  ]);

  assert.equal(result, false);
  assert.deepEqual(store.pendingQuestions, [samplePendingQuestion]);
  assert.equal(shownMessages[shownMessages.length - 1].theme, 'error');
});

test('loadEarlierHistory 在网络完成后、写入消息列表前触发 onBeforePrepend，并正确复位 loadingEarlier', async () => {
  let pageCall = 0;
  handlers.listHistory = async (_project, _number, query) => {
    pageCall += 1;
    if (!query?.cursor) {
      return {
        records: [
          {
            ui_event: null,
            user_message: { id: 2, content: '第二轮', created_at: '2026-01-01T00:01:00Z' },
          },
        ],
        next_cursor: 'cursor-1',
        last_seq: 2,
      };
    }
    return {
      records: [
        {
          ui_event: null,
          user_message: { id: 1, content: '第一轮', created_at: '2026-01-01T00:00:00Z' },
        },
      ],
      next_cursor: null,
      last_seq: 2,
    };
  };

  await store.enterProject(PROJECT, NUMBER);
  assert.equal(store.hasEarlierHistory, true);
  assert.deepEqual(store.messages.map(m => m.id), ['user-2']);

  let idsAtHook: string[] = [];
  let loadingAtHook = false;
  const prepended = await store.loadEarlierHistory(() => {
    idsAtHook = store.messages.map(m => m.id);
    loadingAtHook = store.loadingEarlier;
  });

  assert.equal(pageCall, 2);
  assert.equal(prepended, true);
  assert.deepEqual(idsAtHook, ['user-2']);
  assert.equal(loadingAtHook, true);
  assert.equal(store.loadingEarlier, false);
  assert.equal(store.hasEarlierHistory, false);
  assert.deepEqual(store.messages.map(m => m.id), ['user-1', 'user-2']);
});

test('切换会话后旧会话的 loadEarlierHistory 失败不会抛出或污染新会话状态', async () => {
  let rejectStale!: (reason?: unknown) => void;
  let resolveNext!: (value: { records: []; next_cursor: null; last_seq: number }) => void;

  handlers.getConversation = async (_project, number) => (
    conversationState({
      number: number ?? NUMBER,
      conversation_id: `c${number ?? NUMBER}`,
      is_live: (number ?? NUMBER) === 1,
    })
  );
  handlers.listHistory = async (_project, number, query) => {
    if (!query?.cursor) {
      return { records: [], next_cursor: `cursor-${number}`, last_seq: 1 };
    }
    if (number === 1) {
      return new Promise((_resolve, reject) => {
        rejectStale = reject;
      });
    }
    return new Promise((resolve) => {
      resolveNext = resolve;
    });
  };

  await store.enterProject(PROJECT, 1);
  let staleHookCalled = false;
  const staleLoad = store.loadEarlierHistory(() => {
    staleHookCalled = true;
  });
  await settle();
  assert.equal(store.loadingEarlier, true);

  // 切到会话 2：立即复位 loadingEarlier，随后在会话 2 发起新的历史加载
  await store.openConversation(2);
  assert.equal(store.loadingEarlier, false);

  const nextLoad = store.loadEarlierHistory();
  await settle();
  assert.equal(store.loadingEarlier, true);

  // 会话 1 的旧请求随后失败：不应抛异常，也不能把会话 2 仍在途的 loadingEarlier 清掉
  rejectStale(new Error('network down'));
  assert.equal(await staleLoad, false);
  assert.equal(staleHookCalled, false);
  assert.equal(store.loadingEarlier, true);

  resolveNext({ records: [], next_cursor: null, last_seq: 1 });
  assert.equal(await nextLoad, false);
  assert.equal(store.loadingEarlier, false);
});

test('历史加载失败留有 history-error 占位时提交回答，新开助手气泡不污染报错卡片', async () => {
  serverState = conversationState({ pending_questions: [samplePendingQuestion] });
  handlers.listHistory = async () => {
    throw new Error('history timeout');
  };

  await assert.rejects(() => store.enterProject(PROJECT, NUMBER));
  assert.equal(store.messages.length, 1);
  assert.equal(store.messages[0].id, 'history-error');
  assert.equal(store.hasPendingQuestions, true);

  const resumeSse = controlledSse();
  handlers.startConversationRun = async () => resumeSse.response;

  const answering = store.answerQuestions([
    {
      tool_call_id: 'call-ask-1',
      answers: [{ header: 'Style', selected: ['Bold'] }],
      cancelled: false,
    },
  ]);
  await settle();

  // 续跑期间新开了一条助手气泡，history-error 占位卡片没有被写入 progress
  assert.equal(store.messages.length, 2);
  assert.equal(store.messages[0].id, 'history-error');
  assert.equal(store.messages[0].progress ?? '', '');
  assert.equal(store.messages[1].role, 'assistant');
  assert.notEqual(store.messages[1].id, 'history-error');

  resumeSse.send({ type: 'RUN_STARTED', runId: 'run-2' });
  resumeSse.send({ type: 'TEXT_MESSAGE_START', messageId: 'm-resume', role: 'assistant' });
  resumeSse.send({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'm-resume', delta: '收到，继续执行。' });
  resumeSse.send({ type: 'TEXT_MESSAGE_END', messageId: 'm-resume' });
  serverState = conversationState({ ui_event_seq: 9, pending_questions: [] });
  resumeSse.send({ type: 'RUN_FINISHED' });
  resumeSse.close();

  const ok = await answering;
  assert.equal(ok, true);
  // 续跑正文与进度始终落在同一条新气泡上，而不是另开第三条
  assert.equal(store.messages.length, 2);
  assert.equal(store.messages[0].id, 'history-error');
  assert.equal(store.messages[1].blocks.some(block => block.text === '收到，继续执行。'), true);
});

test('进入正在运行的会话时优先附着实时 SSE 流，跳过本轮已入库事件不重复渲染', async () => {
  const sse = controlledSse();
  serverState = conversationState({ running: true, run_id: 'run-2', ui_event_seq: 4 });
  handlers.listHistory = async () => ({
    records: [
      {
        ui_event: null,
        user_message: { id: 1, run_id: 'run-1', after_seq: 0, created_at: '2026-01-01T00:00:00Z', content: '第一轮', attachments: [] },
      },
      {
        ui_event: { seq: 1, run_id: 'run-1', event: { type: 'TEXT_MESSAGE_START', messageId: 'm1', role: 'assistant' } },
        user_message: null,
      },
      {
        ui_event: { seq: 2, run_id: 'run-1', event: { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm1', delta: '第一轮回复' } },
        user_message: null,
      },
      {
        ui_event: null,
        user_message: { id: 2, run_id: 'run-2', after_seq: 2, created_at: '2026-01-01T00:01:00Z', content: '第二轮', attachments: [] },
      },
      // 库里已经回写了一截 run-2 的事件；附着流会从头回放 run-2，这里不能重复渲染。
      {
        ui_event: { seq: 3, run_id: 'run-2', event: { type: 'TEXT_MESSAGE_START', messageId: 'm2', role: 'assistant' } },
        user_message: null,
      },
      {
        ui_event: { seq: 4, run_id: 'run-2', event: { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm2', delta: '前半段' } },
        user_message: null,
      },
    ],
    next_cursor: null,
    last_seq: 4,
  });
  handlers.streamConversationRun = async () => sse.response;

  await store.enterProject(PROJECT, NUMBER);

  // enterProject 不会阻塞在流结束上，且不会触发 ui-events 轮询。
  assert.equal(store.entering, false);
  assert.equal(store.status, 'thinking');
  assert.equal(callsOf('streamConversationRun').length, 1);
  assert.deepEqual(callsOf('streamConversationRun')[0].slice(0, 3), [PROJECT, NUMBER, 'run-2']);
  assert.equal(callsOf('listUiEvents').length, 0);
  // 本地水位停在 run-2 开始前的 seq=2，历史里只保留第一轮 + 第二轮用户消息。
  assert.equal(store.uiEventSeq, 2);
  assert.deepEqual(store.messages.map(m => m.role), ['user', 'assistant', 'user']);

  sse.send({ type: 'RUN_STARTED', runId: 'run-2' });
  sse.send({ type: 'TEXT_MESSAGE_START', messageId: 'm2', role: 'assistant' });
  sse.send({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'm2', delta: '前半段' });
  sse.send({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'm2', delta: '后半段' });
  sse.send({ type: 'TEXT_MESSAGE_END', messageId: 'm2' });
  await settle();

  assert.equal(store.status, 'streaming');
  const reply = store.messages[store.messages.length - 1];
  assert.equal(reply.role, 'assistant');
  assert.equal(reply.blocks.find(b => b.type === 'text')?.text, '前半段后半段');

  serverState = conversationState({ running: false, run_id: null, ui_event_seq: 6 });
  sse.send({ type: 'RUN_FINISHED' });
  sse.close();
  await settle();

  assert.equal(store.status, 'idle');
  assert.equal(store.uiEventSeq, 6);
  assert.equal(callsOf('listUiEvents').length, 0);
});

test('附着到 ask_user_responses 续跑流时原地更新既有提问卡片且不重复', async () => {
  const sse = controlledSse();
  serverState = conversationState({ running: true, run_id: 'run-resume', ui_event_seq: 5 });
  handlers.listHistory = async () => ({
    records: [
      {
        ui_event: null,
        user_message: { id: 1, run_id: 'run-pause', after_seq: 0, created_at: '2026-01-01T00:00:00Z', content: '做个应用', attachments: [] },
      },
      {
        ui_event: {
          seq: 1,
          run_id: 'run-pause',
          event: { type: 'TOOL_CALL_START', toolCallId: 'call-ask-1', toolCallName: 'ask_user_question' },
        },
        user_message: null,
      },
      {
        ui_event: {
          seq: 2,
          run_id: 'run-pause',
          event: {
            type: 'TOOL_CALL_ARGS',
            toolCallId: 'call-ask-1',
            delta: JSON.stringify({ questions: samplePendingQuestion.questions }),
          },
        },
        user_message: null,
      },
      {
        ui_event: { seq: 3, run_id: 'run-pause', event: { type: 'TOOL_CALL_END', toolCallId: 'call-ask-1' } },
        user_message: null,
      },
      {
        ui_event: {
          seq: 4,
          run_id: 'run-resume',
          event: { type: 'TOOL_CALL_RESULT', toolCallId: 'call-ask-1', content: JSON.stringify({ Style: ['Bold'] }) },
        },
        user_message: null,
      },
    ],
    next_cursor: null,
    last_seq: 4,
  });
  handlers.streamConversationRun = async () => sse.response;

  await store.enterProject(PROJECT, NUMBER);
  sse.send({ type: 'RUN_STARTED', runId: 'run-resume' });
  sse.send({ type: 'TOOL_CALL_RESULT', toolCallId: 'call-ask-1', content: JSON.stringify({ Style: ['Bold'] }) });
  sse.send({ type: 'TEXT_MESSAGE_START', messageId: 'm-res', role: 'assistant' });
  sse.send({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'm-res', delta: '继续实现中' });
  sse.send({ type: 'TEXT_MESSAGE_END', messageId: 'm-res' });
  serverState = conversationState({ running: false, run_id: null, ui_event_seq: 8 });
  sse.send({ type: 'RUN_FINISHED' });
  sse.close();
  await settle();

  assert.equal(store.status, 'idle');
  assert.equal(store.messages.length, 2);
  const assistant = store.messages[1];
  const askBlocks = assistant.blocks.filter(b => b.type === 'ask-user');
  assert.equal(askBlocks.length, 1);
  assert.equal(askBlocks[0].askUser?.state, 'answered');
  assert.deepEqual(askBlocks[0].askUser?.answers, { Style: ['Bold'] });
  assert.equal(assistant.blocks.some(b => b.text === '继续实现中'), true);
});

test('附着实时流返回 409 RUN_NOT_RUNNING 时回退完整历史并立即追平到空闲', async () => {
  let stateReads = 0;
  handlers.getConversation = async () => {
    stateReads += 1;
    return stateReads === 1
      ? conversationState({ running: true, run_id: RUN, ui_event_seq: 1 })
      : conversationState({ running: false, run_id: null, ui_event_seq: 2 });
  };
  handlers.listHistory = async () => ({
    records: [
      {
        ui_event: null,
        user_message: { id: 1, run_id: RUN, after_seq: 0, created_at: '2026-01-01T00:00:00Z', content: '你好', attachments: [] },
      },
      {
        ui_event: { seq: 1, run_id: RUN, event: { type: 'TEXT_MESSAGE_START', messageId: 'm1', role: 'assistant' } },
        user_message: null,
      },
    ],
    next_cursor: null,
    last_seq: 1,
  });
  handlers.streamConversationRun = async () => {
    throw new RequestError('RUN_NOT_RUNNING', 'This run is not in progress.');
  };
  handlers.listUiEvents = async () => ({
    since: 1,
    last_seq: 2,
    exhausted: true,
    records: [
      { seq: 2, run_id: RUN, event: { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm1', delta: '已完成' } },
    ],
  });

  await store.enterProject(PROJECT, NUMBER);
  await settle();

  assert.equal(store.status, 'idle');
  assert.equal(store.uiEventSeq, 2);
  const reply = store.messages[store.messages.length - 1];
  assert.equal(reply.blocks.find(b => b.type === 'text')?.text, '已完成');
});

test('附着实时流期间点击停止与切换会话均行为正确', async () => {
  const sse = await enterRunningConversation();

  await store.stopRun();
  assert.deepEqual(callsOf('stopConversationRun'), [[PROJECT, NUMBER, RUN]]);
  serverState = conversationState({ running: false, run_id: null, ui_event_seq: 2 });
  sse.send({ type: 'RUN_FINISHED', outcome: { type: 'cancelled' } });
  sse.close();
  await settle();

  assert.equal(store.status, 'idle');
  assert.equal(store.messages[store.messages.length - 1].stopped, true);

  // 重新附着到会话 1 的运行中流，然后立即切到会话 2：旧流被 abort，后续事件不再污染会话 2。
  let aborted = false;
  const sse2 = controlledSse();
  handlers.getConversation = async (_project, number) => (
    number === 1
      ? conversationState({ number: 1, conversation_id: 'c1', running: true, run_id: 'run-live' })
      : conversationState({ number: 2, conversation_id: 'c2', running: false, run_id: null })
  );
  handlers.streamConversationRun = async (_p, _n, _r, signal) => {
    signal?.addEventListener('abort', () => { aborted = true; });
    return sse2.response;
  };
  handlers.startConversationPreview = async () => ({ outcome: 'starting' });

  await store.enterProject(PROJECT, 1);
  assert.equal(store.status, 'thinking');

  await store.openConversation(2);
  assert.equal(aborted, true);
  assert.equal(store.conversationNumber, 2);
  assert.equal(store.status, 'idle');

  sse2.send({ type: 'TEXT_MESSAGE_START', messageId: 'stale', role: 'assistant' });
  sse2.send({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'stale', delta: '不应出现' });
  await settle();
  assert.equal(store.messages.some(m => m.blocks.some(b => b.text === '不应出现')), false);
});

test('附着实时流连续半路断开达到上限后降级为轮询，不会无限重连', async () => {
  serverState = conversationState({ running: true, run_id: RUN, ui_event_seq: 1 });
  handlers.listUiEvents = async () => ({ since: 1, last_seq: 1, exhausted: true, records: [] });
  handlers.streamConversationRun = async () => {
    const broken = controlledSse();
    queueMicrotask(() => broken.drop());
    return broken.response;
  };

  await store.enterProject(PROJECT, NUMBER);
  // 等待 3 次断流重试跑完并降级到轮询。
  for (let i = 0; i < 10; i++) await settle();

  assert.equal(callsOf('streamConversationRun').length, 3);
  assert.equal(store.status, 'thinking');
});

test('附着长运行时向历史接口传 exclude_run_id，且翻看被切页的更早历史时跳过本轮不重复', async () => {
  const sse = controlledSse();
  serverState = conversationState({ running: true, run_id: 'run-2', ui_event_seq: 300 });
  const queries: Array<Record<string, unknown> | undefined> = [];
  // 模拟一个未按 exclude_run_id 切页的旧响应：当前 run-2 超过单页硬上限被切成三页。
  handlers.listHistory = async (_project, _number, query) => {
    queries.push(query as Record<string, unknown> | undefined);
    if (!query?.cursor) {
      return {
        records: [
          {
            ui_event: { seq: 201, run_id: 'run-2', event: { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm2', delta: '尾巴' } },
            user_message: null,
          },
        ],
        next_cursor: 'cursor-p2',
        last_seq: 300,
      };
    }
    if (query.cursor === 'cursor-p2') {
      return {
        records: [
          {
            ui_event: { seq: 101, run_id: 'run-2', event: { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm2', delta: '中段' } },
            user_message: null,
          },
        ],
        next_cursor: 'cursor-p3',
        last_seq: 300,
      };
    }
    return {
      records: [
        {
          ui_event: null,
          user_message: { id: 1, run_id: 'run-1', after_seq: 0, created_at: '2026-01-01T00:00:00Z', content: '第一轮问题', attachments: [] },
        },
        {
          ui_event: { seq: 1, run_id: 'run-1', event: { type: 'TEXT_MESSAGE_START', messageId: 'm1', role: 'assistant' } },
          user_message: null,
        },
        {
          ui_event: { seq: 2, run_id: 'run-1', event: { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm1', delta: '第一轮回复' } },
          user_message: null,
        },
        {
          ui_event: null,
          user_message: { id: 2, run_id: 'run-2', after_seq: 2, created_at: '2026-01-01T00:01:00Z', content: '第二轮问题', attachments: [] },
        },
        {
          ui_event: { seq: 3, run_id: 'run-2', event: { type: 'TEXT_MESSAGE_START', messageId: 'm2', role: 'assistant' } },
          user_message: null,
        },
        {
          ui_event: { seq: 4, run_id: 'run-2', event: { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm2', delta: '开头' } },
          user_message: null,
        },
      ],
      next_cursor: null,
      last_seq: 300,
    };
  };
  handlers.streamConversationRun = async () => sse.response;

  await store.enterProject(PROJECT, NUMBER);
  assert.deepEqual(queries[0], { exclude_run_id: 'run-2' });

  sse.send({ type: 'RUN_STARTED', runId: 'run-2' });
  sse.send({ type: 'TEXT_MESSAGE_START', messageId: 'm2', role: 'assistant' });
  sse.send({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'm2', delta: '完整实时回放' });
  sse.send({ type: 'TEXT_MESSAGE_END', messageId: 'm2' });
  await settle();

  const loaded = await store.loadEarlierHistory();
  assert.equal(loaded, true);
  assert.equal(store.hasEarlierHistory, false);
  // 自动越过全为 run-2 的 cursor-p2，补回第一轮 + 第二轮用户消息，不重复出现 run-2 的历史切片。
  assert.deepEqual(
    store.messages.map(m => [m.role, m.blocks.find(b => b.type === 'text')?.text]),
    [
      ['user', '第一轮问题'],
      ['assistant', '第一轮回复'],
      ['user', '第二轮问题'],
      ['assistant', '完整实时回放'],
    ],
  );
  sse.close();
});

test('终态 RUN_ERROR 后响应体异常断开，仍保留终态错误收尾并触发预览同步', async () => {
  const sse = controlledSse();
  handlers.startConversationRun = async () => sse.response;
  const historyCallsBeforeRun = callsOf('listHistory').length;
  const sending = store.sendMessage('改一下首页');
  await settle();

  sse.send({ type: 'RUN_STARTED', runId: RUN });
  sse.send({ type: 'TOOL_CALL_START', toolCallId: 'tool-1', toolCallName: 'write_file' });
  sse.send({ type: 'TOOL_CALL_RESULT', toolCallId: 'tool-1', content: 'ok' });
  sse.send({
    type: 'RUN_ERROR',
    message: 'status_code: 400, model_name: deepseek-v4-flash, body: model request failed',
  });
  await settle();
  serverState = conversationState({ ui_event_seq: 5 });
  // 终态事件已经收到，但在响应体正常 EOF 前底层连接异常断开。
  sse.drop();
  await sending;

  assert.equal(store.runEndedWithError, true);
  assert.equal(store.failedRunMayHaveChangedWorkspace, true);
  assert.equal(store.failedRunPreviewSyncSeq, 1);
  assert.equal(store.uiEventSeq, 5);
  assert.equal(store.status, 'idle');
  assert.equal(callsOf('listHistory').length, historyCallsBeforeRun);
  const reply = store.messages[store.messages.length - 1];
  assert.equal(reply.blocks.some(b => b.text?.includes('network error')), false);
});

test('RUN_FINISHED 后响应体异常断开，仍按已完成收尾并同步水位', async () => {
  const sse = controlledSse();
  handlers.startConversationRun = async () => sse.response;
  const historyCallsBeforeRun = callsOf('listHistory').length;
  const sending = store.sendMessage('你好');
  await settle();

  sse.send({ type: 'RUN_STARTED', runId: RUN });
  sse.send({ type: 'TEXT_MESSAGE_START', messageId: 'm1', role: 'assistant' });
  sse.send({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'm1', delta: '完成回复' });
  sse.send({ type: 'TEXT_MESSAGE_END', messageId: 'm1' });
  serverState = conversationState({ ui_event_seq: 7 });
  sse.send({ type: 'RUN_FINISHED' });
  await settle();
  sse.drop();
  await sending;

  assert.equal(store.status, 'idle');
  assert.equal(store.uiEventSeq, 7);
  assert.equal(callsOf('listHistory').length, historyCallsBeforeRun);
  const reply = store.messages[store.messages.length - 1];
  assert.equal(reply.blocks.find(b => b.type === 'text')?.text, '完成回复');
  assert.equal(reply.blocks.some(b => b.text?.includes('network error')), false);
});

test('附着实时流期间后台预览恢复同步状态时，不按回退游标重复拉取本轮事件', async () => {
  const sse = controlledSse();
  let resolvePreview!: (value: { outcome: 'starting' }) => void;
  serverState = conversationState({
    running: true,
    run_id: 'run-2',
    runtime_ready: false,
    ui_event_seq: 4,
  });
  handlers.listConversations = async () => ({
    items: [{
      number: NUMBER,
      conversation_id: 'c1',
      is_live: true,
      created_at: '2026-01-01T00:00:00Z',
      closed_at: null,
    }],
    count: 1,
  });
  handlers.startConversationPreview = () => new Promise((resolve) => {
    resolvePreview = resolve;
  });
  handlers.listHistory = async () => ({
    records: [
      {
        ui_event: null,
        user_message: { id: 1, run_id: 'run-1', after_seq: 0, created_at: '2026-01-01T00:00:00Z', content: '第一轮', attachments: [] },
      },
      {
        ui_event: { seq: 1, run_id: 'run-1', event: { type: 'TEXT_MESSAGE_START', messageId: 'm1', role: 'assistant' } },
        user_message: null,
      },
      {
        ui_event: { seq: 2, run_id: 'run-1', event: { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm1', delta: '第一轮回复' } },
        user_message: null,
      },
      {
        ui_event: null,
        user_message: { id: 2, run_id: 'run-2', after_seq: 2, created_at: '2026-01-01T00:01:00Z', content: '第二轮', attachments: [] },
      },
    ],
    next_cursor: null,
    last_seq: 2,
  });
  handlers.listUiEvents = async () => ({
    since: 2,
    last_seq: 4,
    exhausted: true,
    records: [
      { seq: 3, run_id: 'run-2', event: { type: 'TEXT_MESSAGE_START', messageId: 'm2', role: 'assistant' } },
      { seq: 4, run_id: 'run-2', event: { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm2', delta: '重复内容' } },
    ],
  });
  handlers.streamConversationRun = async () => sse.response;

  // 不传 preferredNumber，让 enterProject 同时触发 startPreviewInBackground。
  await store.enterProject(PROJECT);
  assert.equal(store.uiEventSeq, 2);

  // 预览启动完成并在后台触发 syncConversationOnce()，但附着流仍在进行中。
  resolvePreview({ outcome: 'starting' });
  await settle();
  await settle();

  assert.equal(callsOf('listUiEvents').length, 0);
  assert.equal(store.uiEventSeq, 2);

  sse.send({ type: 'RUN_STARTED', runId: 'run-2' });
  sse.send({ type: 'TEXT_MESSAGE_START', messageId: 'm2', role: 'assistant' });
  sse.send({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'm2', delta: '唯一实时内容' });
  sse.send({ type: 'TEXT_MESSAGE_END', messageId: 'm2' });
  serverState = conversationState({ running: false, run_id: null, runtime_ready: true, ui_event_seq: 5 });
  sse.send({ type: 'RUN_FINISHED' });
  sse.close();
  await settle();

  const reply = store.messages[store.messages.length - 1];
  assert.equal(reply.blocks.find(b => b.type === 'text')?.text, '唯一实时内容');
  assert.equal(callsOf('listUiEvents').length, 0);
});

test('附着历史混入本轮期间的 app.launched 异构事件时，回退水位仍停在本轮首条事件之前', async () => {
  const sse = controlledSse();
  serverState = conversationState({ running: true, run_id: 'run-2', ui_event_seq: 5 });
  handlers.listHistory = async () => ({
    records: [
      {
        ui_event: { seq: 1, run_id: 'run-1', event: { type: 'TEXT_MESSAGE_START', messageId: 'm1', role: 'assistant' } },
        user_message: null,
      },
      {
        ui_event: { seq: 2, run_id: 'run-1', event: { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm1', delta: '上一轮' } },
        user_message: null,
      },
      {
        ui_event: { seq: 3, run_id: 'run-2', event: { type: 'RUN_STARTED', runId: 'run-2' } },
        user_message: null,
      },
      {
        ui_event: { seq: 4, run_id: 'app.launched', event: { type: 'CUSTOM', name: 'app.launched' } },
        user_message: null,
      },
      {
        ui_event: { seq: 5, run_id: 'run-2', event: { type: 'TEXT_MESSAGE_START', messageId: 'm2', role: 'assistant' } },
        user_message: null,
      },
    ],
    next_cursor: null,
    last_seq: 5,
  });
  handlers.streamConversationRun = async () => sse.response;

  await store.enterProject(PROJECT, NUMBER);

  assert.equal(store.uiEventSeq, 2);
  sse.close();
});

test('附着握手成功后若拉取历史失败，立即中止已打开的实时流', async () => {
  let aborted = false;
  const sse = controlledSse();
  serverState = conversationState({ running: true, run_id: 'run-2', ui_event_seq: 3 });
  handlers.streamConversationRun = async (_p, _n, _r, signal) => {
    signal?.addEventListener('abort', () => { aborted = true; });
    return sse.response;
  };
  handlers.listHistory = async () => {
    throw new Error('history boom');
  };

  await assert.rejects(() => store.enterProject(PROJECT, NUMBER));

  assert.equal(aborted, true);
  assert.equal(store.messages[0].id, 'history-error');
});

test('切换会话时立即移除旧消息，空会话不插入示例消息', async () => {
  store.messages.push({ id: 'old', role: 'user', blocks: [{ type: 'text', text: '上一段对话' }] });
  serverState = conversationState({ number: 2, conversation_id: 'c2', is_live: false });
  handlers.listHistory = async () => {
    assert.deepEqual(store.messages, []);
    return { records: [], next_cursor: null, last_seq: 0 };
  };
  await store.openConversation(2);
  assert.deepEqual(store.messages, []);
});

test('后台消息 delivery_hint=sending 时展示落库的用户输入、不拉预览，并在转为 running 后自动附着实时流', async (t) => {
  const scheduledTimers: Array<() => void> = [];
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  t.after(() => {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
  });

  let stateReads = 0;
  const sse = controlledSse();
  handlers.listConversations = async () => ({
    items: [{ number: NUMBER, conversation_id: 'c1', is_live: true, created_at: '', closed_at: null }],
    count: 1,
  });
  handlers.getConversation = async () => {
    stateReads += 1;
    if (stateReads === 1) {
      return conversationState({
        running: false,
        run_id: null,
        runtime_ready: false,
        delivery_hint: 'sending',
      });
    }
    if (stateReads === 2) {
      return conversationState({
        running: true,
        run_id: RUN,
        runtime_ready: true,
        delivery_hint: null,
      });
    }
    return conversationState({
      running: false,
      run_id: null,
      ui_event_seq: 3,
      runtime_ready: true,
      delivery_hint: null,
    });
  };
  handlers.listHistory = async () => ({
    records: [
      {
        ui_event: null,
        user_message: { id: 1, run_id: RUN, after_seq: 0, created_at: '2026-01-01T00:00:00Z', content: '做个番茄钟', attachments: [], delivery_error: '' },
      },
    ],
    next_cursor: null,
    last_seq: 0,
  });
  handlers.streamConversationRun = async () => sse.response;
  handlers.startConversationPreview = async () => ({ outcome: 'starting' });

  // 仅拦截 2s 的追赶轮询定时器，保留 0ms 的 settle 定时器。
  globalThis.setTimeout = ((fn: (...args: unknown[]) => void, delay?: number, ...args: unknown[]) => {
    if (delay && delay >= 1000) {
      scheduledTimers.push(() => fn(...args));
      return scheduledTimers.length as unknown as ReturnType<typeof setTimeout>;
    }
    return origSetTimeout(fn, delay, ...args);
  }) as typeof setTimeout;
  globalThis.clearTimeout = ((id: ReturnType<typeof setTimeout>) => {
    if (typeof id === 'number' && id > 0 && id <= scheduledTimers.length) return;
    origClearTimeout(id);
  }) as typeof clearTimeout;

  await store.enterProject(PROJECT);

  assert.equal(store.status, 'thinking');
  assert.equal(store.busy, true);
  assert.equal(store.deliveryHint, 'sending');
  assert.equal(callsOf('startConversationPreview').length, 0);
  assert.equal(store.messages.length, 1);
  assert.equal(store.messages[0].id, 'user-1');
  assert.equal(store.messages[0].role, 'user');
  assert.equal(store.messages[0].blocks[0].text, '做个番茄钟');

  // 接流和拉历史之间也要保留首句，不能短暂清空或出现重复输入。
  const prompts: string[][] = [];
  const stopWatching = watch(
    () => store.messages.filter(item => item.role === 'user').map(item => item.blocks[0].text ?? ''),
    value => prompts.push(value),
    { flush: 'sync', immediate: true },
  );
  t.after(stopWatching);

  // 触发下一拍轮询：后端转为 running=true，前端自动重绑并附着到实时流。
  assert.equal(scheduledTimers.length, 1);
  scheduledTimers.shift()!();
  await settle();
  await settle();

  assert.deepEqual(
    callsOf('streamConversationRun').map(args => args.slice(0, 3)),
    [[PROJECT, NUMBER, RUN]],
  );
  sse.send({ type: 'RUN_STARTED', runId: RUN });
  sse.send({ type: 'TEXT_MESSAGE_START', messageId: 'm1', role: 'assistant' });
  sse.send({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'm1', delta: '已开始制作番茄钟' });
  sse.send({ type: 'TEXT_MESSAGE_END', messageId: 'm1' });
  sse.send({ type: 'RUN_FINISHED' });
  sse.close();
  await settle();

  assert.equal(store.status, 'idle');
  assert.equal(store.deliveryHint, null);
  assert.equal(store.messages[0].id, 'user-1');
  for (const inputs of prompts) assert.deepEqual(inputs, ['做个番茄钟']);
  assert.equal(store.messages[1].blocks.find(b => b.type === 'text')?.text, '已开始制作番茄钟');
});

test('后台消息在两拍轮询之间直接跑完时，自动重绑并渲染落库历史', async (t) => {
  const scheduledTimers: Array<() => void> = [];
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  t.after(() => {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
  });

  let stateReads = 0;
  handlers.getConversation = async () => {
    stateReads += 1;
    return stateReads === 1
      ? conversationState({
        running: false,
        run_id: null,
        delivery_hint: 'sending',
      })
      : conversationState({
        running: false,
        run_id: null,
        ui_event_seq: 2,
        delivery_hint: null,
      });
  };
  let historyReads = 0;
  handlers.listHistory = async () => {
    historyReads += 1;
    if (historyReads === 1) {
      return {
        records: [
          {
            ui_event: null,
            user_message: { id: 1, run_id: RUN, after_seq: 0, created_at: '2026-01-01T00:00:00Z', content: '快速任务', attachments: [], delivery_error: '' },
          },
        ],
        next_cursor: null,
        last_seq: 0,
      };
    }
    return {
      records: [
        {
          ui_event: null,
          user_message: { id: 1, run_id: RUN, after_seq: 0, created_at: '2026-01-01T00:00:00Z', content: '快速任务', attachments: [], delivery_error: '' },
        },
        {
          ui_event: { seq: 1, run_id: RUN, event: { type: 'TEXT_MESSAGE_START', messageId: 'm1', role: 'assistant' } },
          user_message: null,
        },
        {
          ui_event: { seq: 2, run_id: RUN, event: { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm1', delta: '已完成' } },
          user_message: null,
        },
      ],
      next_cursor: null,
      last_seq: 2,
    };
  };

  globalThis.setTimeout = ((fn: (...args: unknown[]) => void, delay?: number, ...args: unknown[]) => {
    if (delay && delay >= 1000) {
      scheduledTimers.push(() => fn(...args));
      return scheduledTimers.length as unknown as ReturnType<typeof setTimeout>;
    }
    return origSetTimeout(fn, delay, ...args);
  }) as typeof setTimeout;
  globalThis.clearTimeout = ((id: ReturnType<typeof setTimeout>) => {
    if (typeof id === 'number' && id > 0 && id <= scheduledTimers.length) return;
    origClearTimeout(id);
  }) as typeof clearTimeout;

  await store.enterProject(PROJECT, NUMBER);
  assert.equal(store.status, 'thinking');
  assert.equal(scheduledTimers.length, 1);

  scheduledTimers.shift()!();
  await settle();
  await settle();

  assert.equal(store.status, 'idle');
  assert.equal(store.uiEventSeq, 2);
  assert.equal(store.messages[0].blocks[0].text, '快速任务');
  assert.equal(store.messages[1].blocks.find(b => b.type === 'text')?.text, '已完成');
});

test('后台消息发送失败（轮询发现或刷新直接进入）时重读历史展示 deliveryError 并放开输入框', async (t) => {
  const scheduledTimers: Array<() => void> = [];
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  t.after(() => {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
  });

  let stateReads = 0;
  handlers.getConversation = async () => {
    stateReads += 1;
    return stateReads === 1
      ? conversationState({ running: false, delivery_hint: 'sending' })
      : conversationState({ running: false, delivery_hint: null });
  };
  let historyReads = 0;
  handlers.listHistory = async () => {
    historyReads += 1;
    return {
      records: [
        {
          ui_event: null,
          user_message: {
            id: 42,
            run_id: RUN,
            after_seq: 0,
            created_at: '2026-01-01T00:00:00Z',
            content: '做一个抽奖工具',
            attachments: [],
            delivery_error: historyReads === 1 ? '' : 'The agent runtime is unavailable.',
          },
        },
      ],
      next_cursor: null,
      last_seq: 0,
    };
  };

  globalThis.setTimeout = ((fn: (...args: unknown[]) => void, delay?: number, ...args: unknown[]) => {
    if (delay && delay >= 1000) {
      scheduledTimers.push(() => fn(...args));
      return scheduledTimers.length as unknown as ReturnType<typeof setTimeout>;
    }
    return origSetTimeout(fn, delay, ...args);
  }) as typeof setTimeout;
  globalThis.clearTimeout = ((id: ReturnType<typeof setTimeout>) => {
    if (typeof id === 'number' && id > 0 && id <= scheduledTimers.length) return;
    origClearTimeout(id);
  }) as typeof clearTimeout;

  await store.enterProject(PROJECT, NUMBER);
  assert.equal(store.status, 'thinking');

  scheduledTimers.shift()!();
  await settle();
  await settle();

  assert.equal(store.status, 'idle');
  assert.equal(store.busy, false);
  assert.equal(store.messages.length, 1);
  assert.equal(store.messages[0].id, 'user-42');
  assert.equal(store.messages[0].blocks[0].text, '做一个抽奖工具');
  assert.equal(store.messages[0].deliveryError, 'The agent runtime is unavailable.');

  // 刷新直接进入已失败的会话时，同样保留原输入和失败原因。
  await store.enterProject(PROJECT, NUMBER);
  assert.equal(store.status, 'idle');
  assert.equal(store.messages[0].id, 'user-42');
  assert.equal(store.messages[0].deliveryError, 'The agent runtime is unavailable.');
});

test('delivery_hint=unconfirmed 时不自动轮询，手动重新检查可在实际已运行时转为附着实时流', async () => {
  const sse = controlledSse();
  handlers.streamConversationRun = async () => sse.response;
  handlers.listHistory = async () => ({
    records: [{
      user_message: { id: 42, run_id: RUN, after_seq: 0, created_at: '2026-01-01T00:00:00Z', content: '原输入', attachments: [], delivery_error: '' },
      ui_event: null,
    }],
    next_cursor: null,
    last_seq: 0,
  });
  serverState = conversationState({ delivery_hint: 'unconfirmed' });

  await store.enterProject(PROJECT, NUMBER);
  assert.equal(store.status, 'idle');
  assert.equal(store.busy, false);
  assert.equal(store.deliveryHint, 'unconfirmed');

  // 仍然 unconfirmed 时手动复查保持空闲与轻提示。
  const stillUnconfirmed = await store.recheckConversation();
  assert.equal(stillUnconfirmed?.delivery_hint, 'unconfirmed');
  assert.equal(store.busy, false);

  // 若服务端其实已经开始跑这一轮，复查直接附着实时流。
  serverState = conversationState({ running: true, run_id: RUN, delivery_hint: null });
  await store.recheckConversation();
  assert.equal(callsOf('streamConversationRun').length, 1);
  assert.equal(store.busy, true);

  serverState = conversationState({ running: false, delivery_hint: null });
  sse.send({ type: 'RUN_FINISHED', runId: RUN });
  sse.close();
  await settle();
  assert.equal(store.busy, false);
});

test('附着流结束时若服务端已并发启动新 run，不跳水位而是重绑并附着新流', async () => {
  const sse1 = controlledSse();
  const sse2 = controlledSse();
  serverState = conversationState({ running: true, run_id: 'run-1', ui_event_seq: 2 });

  const historyQueries: Array<Record<string, unknown> | undefined> = [];
  handlers.listHistory = async (_p, _n, query) => {
    historyQueries.push(query);
    if (query?.exclude_run_id === 'run-1') {
      return {
        records: [
          {
            ui_event: null,
            user_message: { id: 1, run_id: 'run-1', after_seq: 0, created_at: '2026-01-01T00:00:00Z', content: '第一轮', attachments: [] },
          },
        ],
        next_cursor: null,
        last_seq: 0,
      };
    }
    return {
      records: [
        {
          ui_event: null,
          user_message: { id: 1, run_id: 'run-1', after_seq: 0, created_at: '2026-01-01T00:00:00Z', content: '第一轮', attachments: [] },
        },
        {
          ui_event: { seq: 1, run_id: 'run-1', event: { type: 'TEXT_MESSAGE_START', messageId: 'm1', role: 'assistant' } },
          user_message: null,
        },
        {
          ui_event: { seq: 2, run_id: 'run-1', event: { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm1', delta: '第一轮回复' } },
          user_message: null,
        },
        {
          ui_event: null,
          user_message: { id: 2, run_id: 'run-2', after_seq: 2, created_at: '2026-01-01T00:01:00Z', content: '并发第二轮', attachments: [] },
        },
      ],
      next_cursor: null,
      last_seq: 2,
    };
  };
  handlers.streamConversationRun = async (_p, _n, runId) => (
    runId === 'run-1' ? sse1.response : sse2.response
  );

  await store.enterProject(PROJECT, NUMBER);
  sse1.send({ type: 'RUN_STARTED', runId: 'run-1' });
  sse1.send({ type: 'TEXT_MESSAGE_START', messageId: 'm1', role: 'assistant' });
  sse1.send({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'm1', delta: '第一轮回复' });
  sse1.send({ type: 'TEXT_MESSAGE_END', messageId: 'm1' });

  // run-1 释放锁后另一个标签页立刻启动了 run-2，服务端水位已推进到 run-2。
  serverState = conversationState({ running: true, run_id: 'run-2', ui_event_seq: 5 });
  sse1.send({ type: 'RUN_FINISHED' });
  sse1.close();
  await settle();
  await settle();

  // 应重新绑定并附着到 run-2，而不是把水位直接跳到 5 并停在 idle。
  assert.deepEqual(
    callsOf('streamConversationRun').map(args => args.slice(0, 3)),
    [
      [PROJECT, NUMBER, 'run-1'],
      [PROJECT, NUMBER, 'run-2'],
    ],
  );
  assert.deepEqual(historyQueries, [
    { exclude_run_id: 'run-1' },
    { exclude_run_id: 'run-2' },
  ]);
  assert.equal(store.uiEventSeq, 2);
  assert.equal(store.status, 'thinking');

  sse2.send({ type: 'RUN_STARTED', runId: 'run-2' });
  sse2.send({ type: 'TEXT_MESSAGE_START', messageId: 'm2', role: 'assistant' });
  sse2.send({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'm2', delta: '并发第二轮回复' });
  sse2.send({ type: 'TEXT_MESSAGE_END', messageId: 'm2' });
  serverState = conversationState({ running: false, run_id: null, ui_event_seq: 6 });
  sse2.send({ type: 'RUN_FINISHED' });
  sse2.close();
  await settle();

  assert.equal(store.status, 'idle');
  assert.equal(store.uiEventSeq, 6);
  assert.deepEqual(store.messages.map(m => m.role), ['user', 'assistant', 'user', 'assistant']);
  assert.equal(store.messages[3].blocks.find(b => b.type === 'text')?.text, '并发第二轮回复');
});

test('附着流结束时若服务端仍短暂报同一 run_id 运行中，不重复重绑', async () => {
  const sse = controlledSse();
  serverState = conversationState({ running: true, run_id: 'run-1', ui_event_seq: 2 });
  handlers.listHistory = async () => ({
    records: [
      {
        ui_event: null,
        user_message: { id: 1, run_id: 'run-1', after_seq: 0, created_at: '2026-01-01T00:00:00Z', content: '第一轮', attachments: [] },
      },
    ],
    next_cursor: null,
    last_seq: 0,
  });
  handlers.streamConversationRun = async () => sse.response;

  await store.enterProject(PROJECT, NUMBER);
  sse.send({ type: 'RUN_STARTED', runId: 'run-1' });
  sse.send({ type: 'TEXT_MESSAGE_START', messageId: 'm1', role: 'assistant' });
  sse.send({ type: 'TEXT_MESSAGE_CONTENT', messageId: 'm1', delta: '第一轮回复' });
  sse.send({ type: 'TEXT_MESSAGE_END', messageId: 'm1' });

  // 仍是同一轮 run-1 在做收尾，不应触发二次附着或重拉历史。
  const historyCallsBeforeFinish = callsOf('listHistory').length;
  serverState = conversationState({ running: true, run_id: 'run-1', ui_event_seq: 4 });
  sse.send({ type: 'RUN_FINISHED' });
  sse.close();
  await settle();

  assert.equal(callsOf('streamConversationRun').length, 1);
  assert.equal(callsOf('listHistory').length, historyCallsBeforeFinish);
  assert.equal(store.status, 'idle');
  assert.equal(store.uiEventSeq, 4);
});

test('delivery_hint=sending 期间拉取历史失败时仍继续追赶轮询，不会永久卡在 thinking', async (t) => {
  const scheduledTimers: Array<() => void> = [];
  const origSetTimeout = globalThis.setTimeout;
  const origClearTimeout = globalThis.clearTimeout;
  t.after(() => {
    globalThis.setTimeout = origSetTimeout;
    globalThis.clearTimeout = origClearTimeout;
  });

  let stateReads = 0;
  handlers.getConversation = async () => {
    stateReads += 1;
    if (stateReads === 1) {
      return conversationState({ running: false, delivery_hint: 'sending' });
    }
    return conversationState({ running: false, ui_event_seq: 1, delivery_hint: null });
  };
  let historyReads = 0;
  handlers.listHistory = async () => {
    historyReads += 1;
    if (historyReads === 1) throw new Error('temporary history failure');
    return {
      records: [
        {
          ui_event: null,
          user_message: { id: 1, run_id: RUN, after_seq: 0, created_at: '2026-01-01T00:00:00Z', content: '做个待办清单', attachments: [] },
        },
        {
          ui_event: { seq: 1, run_id: RUN, event: { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm1', delta: '已完成' } },
          user_message: null,
        },
      ],
      next_cursor: null,
      last_seq: 1,
    };
  };

  globalThis.setTimeout = ((fn: (...args: unknown[]) => void, delay?: number, ...args: unknown[]) => {
    if (delay && delay >= 1000) {
      scheduledTimers.push(() => fn(...args));
      return scheduledTimers.length as unknown as ReturnType<typeof setTimeout>;
    }
    return origSetTimeout(fn, delay, ...args);
  }) as typeof setTimeout;
  globalThis.clearTimeout = ((id: ReturnType<typeof setTimeout>) => {
    if (typeof id === 'number' && id > 0 && id <= scheduledTimers.length) return;
    origClearTimeout(id);
  }) as typeof clearTimeout;

  await assert.rejects(() => store.enterProject(PROJECT, NUMBER));
  assert.equal(store.status, 'thinking');
  assert.equal(scheduledTimers.length, 1);

  // 下一拍轮询发现后台发送已完成并触发重绑，历史加载恢复后界面回到 idle。
  scheduledTimers.shift()!();
  await settle();
  await settle();

  assert.equal(store.status, 'idle');
  assert.equal(store.uiEventSeq, 1);
  assert.equal(store.messages[0].blocks[0].text, '做个待办清单');
});

test('recheckConversation 在请求期间置 entering/busy，阻止双击与并发发消息覆盖实时流', async () => {
  let resolveRecheck!: (state: RuntimeStateResponse) => void;
  let stateReads = 0;
  handlers.getConversation = async () => {
    stateReads += 1;
    if (stateReads === 1) {
      return conversationState({ delivery_hint: 'unconfirmed' });
    }
    return new Promise<RuntimeStateResponse>((resolve) => {
      resolveRecheck = resolve;
    });
  };
  handlers.listHistory = async () => ({
    records: [{
      user_message: { id: 42, run_id: RUN, after_seq: 0, created_at: '2026-01-01T00:00:00Z', content: '原输入', attachments: [], delivery_error: '' },
      ui_event: null,
    }],
    next_cursor: null,
    last_seq: 0,
  });

  await store.enterProject(PROJECT, NUMBER);
  assert.equal(store.busy, false);

  const first = store.recheckConversation();
  assert.equal(store.entering, true);
  assert.equal(store.busy, true);

  // 复查进行中再次点击重查或尝试发消息均应被忽略，不会发起并发请求。
  const duplicate = await store.recheckConversation();
  assert.equal(duplicate, null);
  await store.sendMessage('并发新消息');
  assert.equal(callsOf('startConversationRun').length, 0);
  assert.equal(stateReads, 2);

  resolveRecheck(conversationState({ delivery_hint: 'unconfirmed' }));
  const result = await first;
  assert.equal(result?.delivery_hint, 'unconfirmed');
  assert.equal(store.entering, false);
  assert.equal(store.busy, false);
});
