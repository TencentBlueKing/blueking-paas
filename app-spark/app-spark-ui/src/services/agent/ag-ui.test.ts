import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { ChatMessage } from '../../components/project/interaction/types.ts';
import {
  appendUserMessage,
  appendRunError,
  applyAgUiEvent,
  collectPendingAskUsers,
  createApplyContext,
  currentTurnAssistant,
  hydratePendingAskUsers,
  markRunStopped,
  messageHasContent,
} from './ag-ui.ts';
import {
  ASK_USER_BYPASSED_RESULT,
  ASK_USER_DECLINED_RESULT,
  ASK_USER_TOOL_NAME,
} from './ask-user.ts';

const user = (id: string): ChatMessage => ({ id, role: 'user', blocks: [{ type: 'text', text: id }] });
const assistant = (id: string, text = id): ChatMessage => ({
  id,
  role: 'assistant',
  blocks: [{ type: 'text', text }],
});

test('一段思考从开始到结束落成一块，耗时取自事件的 timestamp', () => {
  const ctx = createApplyContext([user('u1')]);
  for (const event of [
    { type: 'REASONING_START', messageId: 'r1' },
    { type: 'REASONING_MESSAGE_START', messageId: 'r1', timestamp: 1000 },
    { type: 'REASONING_MESSAGE_CONTENT', messageId: 'r1', delta: '先看' },
    { type: 'REASONING_MESSAGE_CONTENT', messageId: 'r1', delta: '目录' },
    { type: 'REASONING_MESSAGE_END', messageId: 'r1', timestamp: 4000 },
    // 正常结束时外层的 END 紧跟着到，不能把已经收好的那段再改一遍。
    { type: 'REASONING_END', messageId: 'r1', timestamp: 9000 },
  ]) applyAgUiEvent(ctx, event);

  const reply = ctx.messages[1];
  assert.equal(reply.role, 'assistant');
  assert.deepEqual(reply.blocks, [{
    type: 'reasoning',
    reasoning: { text: '先看目录', state: 'done', startedAt: 1000, endedAt: 4000 },
  }]);
});

test('等不到结束事件的思考停在 running 上', () => {
  const ctx = createApplyContext([user('u1')]);
  applyAgUiEvent(ctx, { type: 'REASONING_MESSAGE_START', messageId: 'r1' });
  applyAgUiEvent(ctx, { type: 'REASONING_MESSAGE_CONTENT', messageId: 'r1', delta: '想' });
  assert.equal(ctx.messages[1].blocks[0].reasoning?.state, 'running');
});

test('RUN_FINISHED 的 outcome 为 cancelled 时说明这一轮是被停下的', () => {
  const ctx = createApplyContext([]);
  assert.equal(applyAgUiEvent(ctx, { type: 'RUN_FINISHED', outcome: { type: 'cancelled' } }).stopped, true);
  assert.equal(applyAgUiEvent(ctx, { type: 'RUN_FINISHED', outcome: { type: 'success' } }).stopped, false);
  assert.equal(applyAgUiEvent(ctx, { type: 'RUN_FINISHED' }).stopped, false);
});

test('同一轮里换新的正文 messageId 仍收在一条助手消息里，不新开气泡', () => {
  const ctx = createApplyContext([user('u1')]);
  applyAgUiEvent(ctx, { type: 'TEXT_MESSAGE_START', messageId: 'a', role: 'assistant' });
  applyAgUiEvent(ctx, { type: 'TEXT_MESSAGE_CONTENT', messageId: 'a', delta: '先改路由。' });
  applyAgUiEvent(ctx, {
    type: 'TOOL_CALL_START',
    toolCallId: 't1',
    toolCallName: 'write_file',
  });
  applyAgUiEvent(ctx, { type: 'TOOL_CALL_ARGS', toolCallId: 't1', delta: '{"path":"api.py"}' });
  applyAgUiEvent(ctx, { type: 'TOOL_CALL_END', toolCallId: 't1' });
  applyAgUiEvent(ctx, { type: 'TOOL_CALL_RESULT', toolCallId: 't1', content: 'ok' });
  applyAgUiEvent(ctx, { type: 'TEXT_MESSAGE_START', messageId: 'b', role: 'assistant' });
  applyAgUiEvent(ctx, { type: 'TEXT_MESSAGE_CONTENT', messageId: 'b', delta: '再改页面。' });
  applyAgUiEvent(ctx, {
    type: 'TOOL_CALL_START',
    toolCallId: 't2',
    toolCallName: 'write_file',
  });
  applyAgUiEvent(ctx, { type: 'TOOL_CALL_ARGS', toolCallId: 't2', delta: '{"path":"pages.py"}' });
  applyAgUiEvent(ctx, { type: 'TOOL_CALL_END', toolCallId: 't2' });
  applyAgUiEvent(ctx, { type: 'TOOL_CALL_RESULT', toolCallId: 't2', content: 'ok' });

  const assistants = ctx.messages.filter(item => item.role === 'assistant');
  assert.equal(assistants.length, 1);
  assert.deepEqual(assistants[0].blocks.map(block => block.type), ['text', 'tool', 'text', 'tool']);
  assert.equal(assistants[0].blocks[0].text, '先改路由。');
  assert.equal(assistants[0].blocks[1].tool?.detail, 'api.py');
  assert.equal(assistants[0].blocks[2].text, '再改页面。');
  assert.equal(assistants[0].blocks[3].tool?.detail, 'pages.py');
});

test('连续两段正文不会黏成一段，下一条用户消息之后才新开助手气泡', () => {
  const ctx = createApplyContext([user('u1')]);
  applyAgUiEvent(ctx, { type: 'TEXT_MESSAGE_START', messageId: 'a', role: 'assistant' });
  applyAgUiEvent(ctx, { type: 'TEXT_MESSAGE_CONTENT', messageId: 'a', delta: '第一段' });
  applyAgUiEvent(ctx, { type: 'TEXT_MESSAGE_START', messageId: 'b', role: 'assistant' });
  applyAgUiEvent(ctx, { type: 'TEXT_MESSAGE_CONTENT', messageId: 'b', delta: '第二段' });

  assert.equal(ctx.messages.filter(item => item.role === 'assistant').length, 1);
  assert.deepEqual(ctx.messages[1].blocks.map(block => block.text), ['第一段', '第二段']);

  applyAgUiEvent(ctx, {
    type: 'TEXT_MESSAGE_START',
    messageId: 'u2',
    role: 'user',
  });
  applyAgUiEvent(ctx, { type: 'TEXT_MESSAGE_CONTENT', messageId: 'u2', role: 'user', delta: '继续' });
  applyAgUiEvent(ctx, { type: 'TEXT_MESSAGE_START', messageId: 'c', role: 'assistant' });
  applyAgUiEvent(ctx, { type: 'TEXT_MESSAGE_CONTENT', messageId: 'c', delta: '下一轮' });

  assert.equal(ctx.messages.map(item => item.role).join(','), 'user,assistant,user,assistant');
  assert.equal(ctx.messages[1].blocks.map(block => block.text).join(','), '第一段,第二段');
  assert.equal(ctx.messages[3].blocks[0].text, '下一轮');
});

test('历史加载失败的提示不接收助手回复', () => {
  const ctx = createApplyContext([assistant('history-error', '会话历史加载失败')]);
  applyAgUiEvent(ctx, { type: 'TEXT_MESSAGE_START', messageId: 'a', role: 'assistant' });
  applyAgUiEvent(ctx, { type: 'TEXT_MESSAGE_CONTENT', messageId: 'a', delta: '你好' });

  assert.equal(ctx.messages[0].blocks[0].text, '会话历史加载失败');
  assert.equal(ctx.messages[1].role, 'assistant');
  assert.equal(ctx.messages[1].blocks[0].text, '你好');
});

test('这一轮的助手消息不越过用户消息往前找，且跳过历史失败占位', () => {
  assert.equal(currentTurnAssistant([assistant('a1'), user('u2')]), undefined);
  assert.equal(currentTurnAssistant([user('u1'), assistant('a1')])?.id, 'a1');
  assert.equal(
    currentTurnAssistant([{
      id: 'history-error',
      role: 'assistant',
      tone: 'error',
      blocks: [{ type: 'text', text: '会话历史加载失败' }],
    }]),
    undefined,
  );
});

test('模型开口之前失败的一轮，报错另起一条，不接到上一轮的回复上', () => {
  const ctx = createApplyContext([user('u1'), assistant('a1'), user('u2')]);
  appendRunError(ctx, '对话失败');

  assert.deepEqual(ctx.messages[1], assistant('a1'));
  const reply = ctx.messages[3];
  assert.equal(reply.tone, 'error');
  assert.deepEqual(reply.blocks, [{ type: 'text', text: '对话失败' }]);
});

test('已经说过话的一轮出错，报错接在末尾，整条不标红', () => {
  const ctx = createApplyContext([user('u1'), assistant('a1')]);
  appendRunError(ctx, '对话失败');
  // 同一句报错不重复接：本服务补的 RUN_ERROR 和 Runtime 自己的可能同时到。
  appendRunError(ctx, '对话失败');

  const reply = ctx.messages[1];
  assert.equal(reply.tone, undefined);
  assert.deepEqual(reply.blocks.map(block => block.text), ['a1', '对话失败']);
});

test('被停下的一轮记在它自己的助手消息上，模型还没开口就新起一条', () => {
  const spoken = createApplyContext([user('u1'), assistant('a1')]);
  markRunStopped(spoken);
  assert.equal(spoken.messages.length, 2);
  assert.equal(spoken.messages[1].stopped, true);

  const silent = createApplyContext([user('u1'), assistant('a1'), user('u2')]);
  markRunStopped(silent);
  assert.equal(silent.messages[1].stopped, undefined);
  assert.equal(silent.messages[3].stopped, true);
});

test('消息有没有看得见的东西', () => {
  const message = (blocks: ChatMessage['blocks'], extra: Partial<ChatMessage> = {}): ChatMessage => ({
    id: 'm',
    role: 'assistant',
    blocks,
    ...extra,
  });
  assert.equal(messageHasContent(message([{ type: 'text', text: '' }])), false);
  assert.equal(messageHasContent(message([{ type: 'text', text: 'hi' }])), true);
  // 没有地址时界面仍会显示「图片已不可用」。
  assert.equal(messageHasContent(message([{ type: 'image' }])), true);
  assert.equal(messageHasContent(message([{ type: 'file' }])), true);
  // 思考还没有正文，标题也已经在界面上了。
  assert.equal(messageHasContent(message([{ type: 'reasoning', reasoning: { text: '', state: 'running' } }])), true);
  assert.equal(messageHasContent(message([], { stopped: true })), true);
});

test('历史附件按后端 MIME 区分图片和下载文件，纯附件消息也保留', () => {
  Object.defineProperty(globalThis, 'window', {
    value: { SITE_URL: '' },
    configurable: true,
  });
  Object.defineProperty(globalThis, 'location', {
    value: { origin: 'https://spark.example.com' },
    configurable: true,
  });
  const ctx = createApplyContext([]);
  const message = appendUserMessage(ctx, {
    id: 12,
    run_id: 'run-1',
    after_seq: 0,
    created_at: '2026-11-18T10:00:00+08:00',
    content: '',
    attachments: [
      {
        id: 'image',
        filename: 'shot.gif',
        mime_type: 'image/gif',
        size: 128,
        url: '/api-svc/image',
        created_at: '2026-11-18T10:00:00+08:00',
      },
      {
        id: 'svg',
        filename: 'icon.svg',
        mime_type: 'image/svg+xml',
        size: 256,
        url: '/api-svc/svg',
        created_at: '2026-11-18T10:00:00+08:00',
      },
      {
        id: 'missing',
        filename: 'notes.txt',
        mime_type: 'text/plain',
        size: 512,
        url: null,
        created_at: '2026-11-18T10:00:00+08:00',
      },
    ],
  });

  assert.equal(message?.id, 'user-12');
  assert.deepEqual(message?.blocks, [
    {
      type: 'image',
      src: 'https://spark.example.com/api-svc/image',
      filename: 'shot.gif',
    },
    {
      type: 'file',
      href: 'https://spark.example.com/api-svc/svg',
      filename: 'icon.svg',
      size: 256,
    },
    {
      type: 'file',
      href: undefined,
      filename: 'notes.txt',
      size: 512,
    },
  ]);
});

test('ask_user_question 生成结构化提问块，超过 4KB 参数不截断，收到结果原地收敛', () => {
  const ctx = createApplyContext([user('u1')]);
  const longDescription = '说明'.repeat(2500);
  const rawArgs = JSON.stringify({
    questions: [
      {
        header: 'Style',
        question: '请选择风格',
        options: [
          { label: 'Minimal', description: longDescription },
          { label: 'Bold', description: '高对比配色' },
        ],
        multi_select: false,
      },
    ],
  });
  assert.ok(rawArgs.length > 4096);

  applyAgUiEvent(ctx, {
    type: 'TOOL_CALL_START',
    toolCallId: 'call-ask-1',
    toolCallName: ASK_USER_TOOL_NAME,
  });
  const reply = ctx.messages[1];
  assert.equal(messageHasContent(reply), true);
  assert.equal(reply.blocks[0].type, 'ask-user');
  assert.equal(reply.blocks[0].askUser?.state, 'streaming');

  applyAgUiEvent(ctx, { type: 'TOOL_CALL_ARGS', toolCallId: 'call-ask-1', delta: rawArgs.slice(0, 2000) });
  applyAgUiEvent(ctx, { type: 'TOOL_CALL_ARGS', toolCallId: 'call-ask-1', delta: rawArgs.slice(2000) });
  applyAgUiEvent(ctx, { type: 'TOOL_CALL_END', toolCallId: 'call-ask-1' });

  assert.equal(reply.blocks[0].askUser?.state, 'pending');
  assert.equal(reply.blocks[0].askUser?.questions.length, 1);
  assert.equal(reply.blocks[0].askUser?.questions[0].options[0].description, longDescription);
  assert.equal(collectPendingAskUsers(reply).length, 1);

  applyAgUiEvent(ctx, {
    type: 'TOOL_CALL_RESULT',
    toolCallId: 'call-ask-1',
    content: JSON.stringify({ Style: ['Bold'] }),
  });
  assert.equal(reply.blocks[0].askUser?.state, 'answered');
  assert.deepEqual(reply.blocks[0].askUser?.answers, { Style: ['Bold'] });
  assert.deepEqual(collectPendingAskUsers(reply), []);
});

test('ask_user_question 的跳过与旁路结果都能更新原卡片，且支持用 pending_questions 补全', () => {
  const ctx = createApplyContext([user('u1')]);
  applyAgUiEvent(ctx, {
    type: 'TOOL_CALL_START',
    toolCallId: 'call-skip',
    toolCallName: ASK_USER_TOOL_NAME,
  });
  hydratePendingAskUsers(ctx.messages, [
    {
      tool_call_id: 'call-skip',
      questions: [
        {
          header: 'Scope',
          question: 'Need auth?',
          options: [{ label: 'Yes' }, { label: 'No' }],
          multi_select: false,
        },
      ],
    },
  ]);
  assert.equal(ctx.messages[1].blocks[0].askUser?.state, 'pending');
  assert.equal(ctx.messages[1].blocks[0].askUser?.questions[0].header, 'Scope');

  applyAgUiEvent(ctx, {
    type: 'TOOL_CALL_RESULT',
    toolCallId: 'call-skip',
    content: ASK_USER_DECLINED_RESULT,
  });
  assert.equal(ctx.messages[1].blocks[0].askUser?.state, 'declined');

  applyAgUiEvent(ctx, {
    type: 'TOOL_CALL_START',
    toolCallId: 'call-bypass',
    toolCallName: ASK_USER_TOOL_NAME,
  });
  applyAgUiEvent(ctx, {
    type: 'TOOL_CALL_RESULT',
    toolCallId: 'call-bypass',
    content: ASK_USER_BYPASSED_RESULT,
  });
  assert.equal(ctx.messages[1].blocks[1].askUser?.state, 'bypassed');
});

test('pydantic_ai_enqueued_messages 支持多模态图片与文件附件，纯附件消息也保留', () => {
  const ctx = createApplyContext([user('u1'), assistant('a1')]);
  const res = applyAgUiEvent(ctx, {
    type: 'ACTIVITY_SNAPSHOT',
    activityType: 'pydantic_ai_enqueued_messages',
    messageId: 'enq-img',
    content: {
      messages: [
        {
          role: 'user',
          content: [
            { type: 'image', source: { type: 'url', value: 'app-spark-attachment://att-1', mimeType: 'image/png' } },
            { type: 'document', source: { type: 'url', value: 'app-spark-attachment://att-2', mimeType: 'text/css' } },
          ],
        },
      ],
      attachments: [
        { id: 'att-1', filename: 'mock.png', mime_type: 'image/png', size: 120 },
        { id: 'att-2', filename: 'theme.css', mime_type: 'text/css', size: 64 },
      ],
    },
  }, {
    ignoreUser: true,
    resolveAttachmentUrl: id => `/api/attachments/${id}/content/`,
  });

  assert.equal(res.deliveredPromptId, 'enq-img');
  const delivered = ctx.messages[ctx.messages.length - 1];
  assert.equal(delivered.id, 'enq-img');
  assert.equal(delivered.role, 'user');
  assert.deepEqual(delivered.blocks, [
    { type: 'image', src: 'https://spark.example.com/api/attachments/att-1/content/', filename: 'mock.png' },
    { type: 'file', href: 'https://spark.example.com/api/attachments/att-2/content/', filename: 'theme.css', size: 64 },
  ]);
});
