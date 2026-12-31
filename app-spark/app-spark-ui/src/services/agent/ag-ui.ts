import type {
  ChatAskUser,
  ChatBlock,
  ChatMessage,
  ChatReasoning,
  ChatToolCall,
} from '@/components/project/interaction/types';
import { isImageAttachmentMimeType } from '@/components/project/interaction/attachment';
import { toAttachmentBlock } from '@/components/project/interaction/message-attachment';
import type { AgUiEvent, PendingQuestion, QueuedPromptAttachment, UserMessageRecord } from '@/http/types';
import {
  ASK_USER_TOOL_NAME,
  parseAskUserQuestions,
  parseAskUserResult,
} from '@/services/agent/ask-user';
import { describeToolCall } from '@/services/agent/tool-call';

export type AgUiRunStatus = 'idle' | 'thinking' | 'streaming';

/** 一次还没收完的工具调用：界面上那一行，加上攒到一半的参数。 */
interface PendingToolCall {
  tool: ChatToolCall;
  /**
   * 累积的参数 JSON。只留开头一段：这里唯一的用途是抽出一行摘要，而写文件的参数带着整个文件，
   * 全存下来就是把一份文件副本挂在对话上。
   */
  args: string;
}

interface PendingAskUser {
  askUser: ChatAskUser;
  /** 完整参数 JSON（含问题与选项描述），上限单独放宽到 64KB 避免截断。 */
  args: string;
}

export interface AgUiApplyContext {
  messages: ChatMessage[];
  byId: Map<string, ChatMessage>;
  /** toolCallId -> 那次调用，后续的参数与结果事件靠它找回自己那一行 */
  toolCalls: Map<string, PendingToolCall>;
  /** toolCallId -> 澄清提问卡片，跨续跑 run 仍保留索引以便 TOOL_CALL_RESULT 原地更新 */
  askUsers: Map<string, PendingAskUser>;
  /** 思考事件的 messageId -> 还没说完的那段思考 */
  reasonings: Map<string, ChatReasoning>;
}

export interface AgUiApplyResult {
  status?: AgUiRunStatus;
  progress?: string;
  errorText?: string;
  deliveredPromptId?: string;
  done?: boolean;
  /** 这一轮是被停下的，不是自己跑完的 */
  stopped?: boolean;
}

export const createApplyContext = (messages: ChatMessage[]): AgUiApplyContext => ({
  messages,
  byId: new Map(),
  toolCalls: new Map(),
  askUsers: new Map(),
  reasonings: new Map(),
});

const createLocalId = () => `msg-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;

export const unwrapUiRecord = (record: AgUiEvent): AgUiEvent => {
  if (typeof record.type === 'string') return record;
  const nested = [record.event, record.payload, record.data]
    .find(item => item && typeof item === 'object' && typeof (item as AgUiEvent).type === 'string');
  return (nested as AgUiEvent) || record;
};

export const getRecordSeq = (record: AgUiEvent): number | null => {
  const raw = record.seq ?? record.ui_event_seq ?? unwrapUiRecord(record).seq;
  const seq = Number(raw);
  return Number.isFinite(seq) ? seq : null;
};

/**
 * 把块接到消息末尾，并把「接进去之后」的那一份还回来。
 *
 * 不能接着用传进来的那个对象：消息列表是 Vue 的响应式数组，push 进去的是原始对象，之后只有改
 * 从数组里读回来的那个代理才会触发重渲染。工具调用那一行的摘要和状态是后面几个事件慢慢补齐
 * 的，拿错了这一份，界面会一直停在「正在执行」。
 */
const appendBlock = (message: ChatMessage, block: ChatBlock): ChatBlock => {
  message.blocks.push(block);
  return message.blocks[message.blocks.length - 1];
};

/**
 * 取这条消息末尾那个文本块，用来接住下一段文本增量。
 *
 * 认「最后一个块」而不是「第一个文本块」：工具调用和文本在同一条消息里按发生顺序排着，一次调
 * 用之后模型接着说的话得落在那次调用下面，而不是回头续进它上面的段落。
 */
const getTextBlock = (message: ChatMessage) => {
  const last = message.blocks[message.blocks.length - 1];
  return last?.type === 'text' ? last : appendBlock(message, { type: 'text', text: '' });
};

/**
 * 这一轮正在往下写的那条助手消息：列表末尾、且不是历史失败占位。
 *
 * 一轮用户消息只对应一条助手气泡。模型工具返回后再开口会换新的 AG-UI `messageId`，不能据此再
 * 开一张白卡片，否则一次回答会被切成许多小气泡。历史失败提示也是助手角色，但不能把真正的回复
 * 写进去。
 */
const isReusableTurnAssistant = (message: ChatMessage | undefined): message is ChatMessage => (
  Boolean(message)
  && message.role === 'assistant'
  && message.id !== 'history-error'
);

const lastBlock = (message: ChatMessage) => message.blocks[message.blocks.length - 1];

const upsertMessage = (
  ctx: AgUiApplyContext,
  messageId: string,
  role: ChatMessage['role'],
) => {
  // 用户插话后，后续增量即便沿用旧 messageId，也不能续写到插话之前的助手气泡。
  const existing = messageId && ctx.byId.get(messageId);
  if (existing && (role === 'user' || existing === ctx.messages[ctx.messages.length - 1])) return existing;

  if (role === 'assistant') {
    const last = ctx.messages[ctx.messages.length - 1];
    if (isReusableTurnAssistant(last)) {
      if (messageId) ctx.byId.set(messageId, last);
      // 新的一段话不要续到上一段正文末尾，否则两段会黏成一段。上一块已是空文本（占位）就接着用；
      // 上一块是工具 / 思考时等 CONTENT，由 getTextBlock 在后面另开文本块。
      const tail = lastBlock(last);
      if (tail?.type === 'text' && tail.text) {
        appendBlock(last, { type: 'text', text: '' });
      }
      return last;
    }
  }

  const message: ChatMessage = {
    id: messageId && !existing ? messageId : createLocalId(),
    role,
    blocks: [{ type: 'text', text: '' }],
  };
  ctx.messages.push(message);
  // 同 `appendBlock`：往下要改的是接进列表之后的那一份，不是手里这个原始对象。
  const stored = ctx.messages[ctx.messages.length - 1];
  if (messageId) ctx.byId.set(messageId, stored);
  return stored;
};

/**
 * 工具调用挂到哪条消息上：末尾那条这一轮的助手消息，没有就新起一条。
 *
 * 事件里的 `parentMessageId` 是可选的，而且指向的本来就是刚说完话的那条助手消息，也就是末尾
 * 这条，所以不必绕一圈去查——真按 id 挂反而会把一次调用插回更早的位置，读起来是乱的。
 */
const currentAssistant = (ctx: AgUiApplyContext): ChatMessage => {
  const last = ctx.messages[ctx.messages.length - 1];
  if (isReusableTurnAssistant(last)) return last;
  ctx.messages.push({ id: createLocalId(), role: 'assistant', blocks: [] });
  return ctx.messages[ctx.messages.length - 1];
};

/** 参数只用来抽一行摘要，留个开头就够，其余的直接丢掉。 */
const MAX_TOOL_ARGS = 4096;
/** `ask_user_question` 参数需要完整解析所有问题与选项描述，不能按普通工具 4KB 截断。 */
const MAX_ASK_USER_ARGS = 65536;

const refreshToolCall = (pending: PendingToolCall) => {
  const display = describeToolCall(pending.tool.name, pending.args);
  pending.tool.label = display.label;
  pending.tool.detail = display.detail;
};

const getToolCallId = (event: AgUiEvent) => String(event.toolCallId ?? '');

const startAskUserCall = (ctx: AgUiApplyContext, toolCallId: string) => {
  const block = appendBlock(currentAssistant(ctx), {
    type: 'ask-user',
    askUser: { id: toolCallId, questions: [], state: 'streaming' },
  });
  if (block.type !== 'ask-user' || !block.askUser) return;
  if (toolCallId) {
    ctx.askUsers.set(toolCallId, { askUser: block.askUser, args: '' });
  }
};

const startToolCall = (ctx: AgUiApplyContext, event: AgUiEvent) => {
  const toolCallId = getToolCallId(event);
  const name = String(event.toolCallName ?? '');
  if (name === ASK_USER_TOOL_NAME) {
    startAskUserCall(ctx, toolCallId);
    return;
  }
  const block = appendBlock(currentAssistant(ctx), {
    type: 'tool',
    tool: { id: toolCallId, name, label: '', detail: '', state: 'running' },
  });
  // `ChatBlock.tool` 是可选字段，靠 narrow 而不是断言拿它：断言等于替编译器打包票说上面那个
  // 字面量一定原样传了回来，而 `appendBlock` 还回来的是响应式代理，真有一天不是了也没人会提醒。
  if (block.type !== 'tool' || !block.tool) return;
  const pending: PendingToolCall = { tool: block.tool, args: '' };
  refreshToolCall(pending);
  if (toolCallId) ctx.toolCalls.set(toolCallId, pending);
};

const growToolCallArgs = (ctx: AgUiApplyContext, event: AgUiEvent, delta: string) => {
  const toolCallId = getToolCallId(event);
  if (!delta) return;
  const pendingAsk = ctx.askUsers.get(toolCallId);
  if (pendingAsk) {
    const room = MAX_ASK_USER_ARGS - pendingAsk.args.length;
    if (room > 0) {
      pendingAsk.args += delta.slice(0, room);
    }
    return;
  }
  const pending = ctx.toolCalls.get(toolCallId);
  if (!pending) return;
  // 按剩下的额度裁掉再接，而不是「没超就整片接上」：一片本身就可能是整份文件——write_file 完全
  // 可以把 content 一次送完——那样第一片就把上限冲过去了，上限也就白设了。
  const room = MAX_TOOL_ARGS - pending.args.length;
  if (room > 0) {
    pending.args += delta.slice(0, room);
  }
  // 摘要一旦抽出来就不再逐片重算：参数可以有几万片，而要找的那个字段在开头就传完了。
  if (!pending.tool.detail) refreshToolCall(pending);
};

const finishToolCallArgs = (ctx: AgUiApplyContext, event: AgUiEvent) => {
  const toolCallId = getToolCallId(event);
  const pendingAsk = ctx.askUsers.get(toolCallId);
  if (pendingAsk) {
    const questions = parseAskUserQuestions(pendingAsk.args);
    if (questions) pendingAsk.askUser.questions = questions;
    if (pendingAsk.askUser.state === 'streaming') {
      pendingAsk.askUser.state = 'pending';
    }
    return;
  }
  // 参数齐了，用完整的 JSON 再算一次，盖掉流式期间那份可能不准的摘要。
  const pending = ctx.toolCalls.get(toolCallId);
  if (pending) refreshToolCall(pending);
};

const finishToolCallResult = (ctx: AgUiApplyContext, event: AgUiEvent) => {
  const toolCallId = getToolCallId(event);
  const pendingAsk = ctx.askUsers.get(toolCallId);
  if (pendingAsk) {
    const parsed = parseAskUserResult(event.content);
    pendingAsk.askUser.state = parsed.state;
    pendingAsk.askUser.answers = parsed.answers;
    return;
  }
  // 只记「跑完了」，不展示返回值：read_file 之类的返回值就是整个文件。
  const pending = ctx.toolCalls.get(toolCallId);
  if (pending) pending.tool.state = 'done';
};

/**
 * 取这段思考在界面上的那一块，还没有就在末尾那条助手消息上接一块。
 *
 * 和工具调用一样挂在末尾那条助手消息上：思考事件的 messageId 是 Agent 单独给这段思考起的，
 * 不是正文那条消息的 id，按它 upsert 会把每段思考都拆成一条独立的消息。块等到真有思考文字
 * 要来（MESSAGE_START / CONTENT）才建：只带加密内容、没有正文的思考，界面上什么都不该多。
 */
const ensureReasoning = (
  ctx: AgUiApplyContext,
  key: string,
  startedAt?: number,
): ChatReasoning | undefined => {
  const existing = ctx.reasonings.get(key);
  if (existing) return existing;
  const block = appendBlock(currentAssistant(ctx), {
    type: 'reasoning',
    reasoning: { text: '', state: 'running', startedAt },
  });
  // 同 `startToolCall`：靠 narrow 拿响应式代理里的那一份。
  if (block.type !== 'reasoning' || !block.reasoning) return undefined;
  ctx.reasonings.set(key, block.reasoning);
  return block.reasoning;
};

/**
 * 这段思考说完了。
 *
 * MESSAGE_END 和外层的 END 都认：Agent 正常结束时两个都会发，而一轮在思考途中被打断时，落库
 * 的那份只补得上 MESSAGE_END。认过一次就从索引里拿掉，后到的那个就什么都不用做。
 */
const endReasoning = (ctx: AgUiApplyContext, key: string, endedAt?: number) => {
  const reasoning = ctx.reasonings.get(key);
  if (!reasoning) return;
  reasoning.state = 'done';
  reasoning.endedAt = endedAt;
  ctx.reasonings.delete(key);
};

const ATTACHMENT_URI_PREFIX = 'app-spark-attachment://';

const extractEnqueuedSnapshot = (
  content: unknown,
  resolveAttachmentUrl?: (attachmentId: string) => string,
): { text: string; attachments: QueuedPromptAttachment[] } => {
  const payload = content as {
    messages?: { role: string; content: unknown }[];
    attachments?: QueuedPromptAttachment[];
  } | undefined;
  const input = payload?.messages?.[0];
  if (input?.role !== 'user') return { text: '', attachments: [] };

  let text = '';
  const fallbackAttachments: QueuedPromptAttachment[] = [];
  if (typeof input.content === 'string') {
    text = input.content;
  } else if (Array.isArray(input.content)) {
    const textParts: string[] = [];
    for (const part of input.content) {
      if (!part || typeof part !== 'object') continue;
      const item = part as {
        type?: unknown;
        text?: unknown;
        source?: { value?: unknown; mimeType?: unknown };
      };
      if (item.type === 'text' && typeof item.text === 'string') {
        textParts.push(item.text);
        continue;
      }
      const rawUrl = typeof item.source?.value === 'string' ? item.source.value : '';
      if (!rawUrl.startsWith(ATTACHMENT_URI_PREFIX)) continue;
      const id = rawUrl.slice(ATTACHMENT_URI_PREFIX.length);
      if (!id) continue;
      const mimeType = typeof item.source?.mimeType === 'string'
        ? item.source.mimeType
        : (item.type === 'image' ? 'image/png' : 'application/octet-stream');
      fallbackAttachments.push({
        id,
        filename: item.type === 'image' ? '图片附件' : '附件',
        mime_type: mimeType,
        size: 0,
      });
    }
    text = textParts.join('\n');
  }

  const rawAttachments = Array.isArray(payload?.attachments) && payload.attachments.length
    ? payload.attachments
    : fallbackAttachments;
  const attachments = rawAttachments.map(att => ({
    ...att,
    url: att.url || (resolveAttachmentUrl ? resolveAttachmentUrl(att.id) : undefined),
  }));
  return { text, attachments };
};

export const applyAgUiEvent = (
  ctx: AgUiApplyContext,
  rawEvent: AgUiEvent,
  options: {
    ignoreUser?: boolean;
    resolveAttachmentUrl?: (attachmentId: string) => string;
  } = {},
): AgUiApplyResult => {
  const event = unwrapUiRecord(rawEvent);
  const type = String(event.type ?? '');
  const messageId = String(event.messageId ?? '');
  const delta = String(event.delta ?? '');
  const timestamp = typeof event.timestamp === 'number' ? event.timestamp : undefined;
  const chatRole: ChatMessage['role'] = event.role === 'user' ? 'user' : 'assistant';

  if (options.ignoreUser && chatRole === 'user') {
    return {};
  }

  switch (type) {
    case 'ACTIVITY_SNAPSHOT': {
      // 投递快照的 messageId 就是入队 ID，直播和历史回放共用同一个去重键。
      if (event.activityType !== 'pydantic_ai_enqueued_messages' || !messageId || ctx.byId.has(messageId)) return {};
      const { text, attachments } = extractEnqueuedSnapshot(event.content, options.resolveAttachmentUrl);
      if (!text && !attachments.length) return {};

      // 首次输出前插话时，空的助手占位不能留在两条用户消息之间。
      const assistant = currentTurnAssistant(ctx.messages);
      if (assistant && !messageHasContent(assistant)) ctx.messages.pop();
      const message = upsertMessage(ctx, messageId, 'user');
      if (text) {
        getTextBlock(message).text = text;
      } else {
        message.blocks = [];
      }
      for (const attachment of attachments) {
        appendBlock(message, toAttachmentBlock({
          kind: isImageAttachmentMimeType(attachment.mime_type) ? 'image' : 'file',
          filename: attachment.filename,
          size: attachment.size,
          url: attachment.url,
        }));
      }
      return { deliveredPromptId: messageId };
    }
    case 'TEXT_MESSAGE_START': {
      upsertMessage(ctx, messageId, chatRole);
      return chatRole === 'assistant' ? { status: 'thinking' } : {};
    }
    case 'TEXT_MESSAGE_CONTENT':
    case 'TEXT_MESSAGE_CHUNK': {
      if (!delta && type === 'TEXT_MESSAGE_CHUNK' && !messageId) return {};
      const message = upsertMessage(ctx, messageId, chatRole);
      if (delta) {
        const block = getTextBlock(message);
        block.text = `${block.text || ''}${delta}`;
      }
      return message.role === 'assistant' && delta ? { status: 'streaming' } : {};
    }
    case 'TEXT_MESSAGE_END':
      return {};
    case 'RUN_STARTED':
      return { status: 'thinking' };
    case 'RUN_FINISHED': {
      // 被停下的一轮同样以 RUN_FINISHED 收尾，只有 outcome 说得出区别。
      const outcome = event.outcome as { type?: unknown } | null | undefined;
      return { status: 'idle', done: true, stopped: outcome?.type === 'cancelled' };
    }
    case 'RUN_ERROR':
      return {
        status: 'idle',
        done: true,
        errorText: String(event.message || '对话失败'),
      };
    case 'STEP_STARTED':
      return {
        status: 'thinking',
        progress: String(event.stepName || '正在处理…'),
      };
    // 一次工具调用摊成四个事件：START 报名字，ARGS 一片片送参数，END 表示参数说完了，
    // RESULT 才是工具真的返回。界面上它们合成一行，状态跟着这条线走。
    case 'TOOL_CALL_START':
      startToolCall(ctx, event);
      // 调用本身已经在时间线上占了一行，进度条再重复一遍工具名就是噪音。
      return { status: 'thinking', progress: '' };
    case 'TOOL_CALL_ARGS':
      growToolCallArgs(ctx, event, delta);
      return {};
    case 'TOOL_CALL_END':
      finishToolCallArgs(ctx, event);
      return {};
    case 'TOOL_CALL_RESULT':
      finishToolCallResult(ctx, event);
      return {};
    // 思考：REASONING_START → MESSAGE_START → CONTENT… → MESSAGE_END → REASONING_END。落库回放
    // 的那份把 CONTENT 合成了一条，走的是同一条路。
    case 'REASONING_MESSAGE_START':
      ensureReasoning(ctx, messageId, timestamp);
      // 思考那一块已经在说「思考中」，进度条再说一遍就是噪音。
      return { status: 'thinking', progress: '' };
    case 'REASONING_MESSAGE_CONTENT':
    case 'REASONING_MESSAGE_CHUNK': {
      if (!delta) return {};
      const reasoning = ensureReasoning(ctx, messageId, timestamp);
      if (reasoning) reasoning.text += delta;
      return {};
    }
    case 'REASONING_MESSAGE_END':
    case 'REASONING_END':
      endReasoning(ctx, messageId, timestamp);
      return {};
    default:
      return {};
  }
};

/**
 * 把历史里的一条用户输入接到消息列表末尾。
 *
 * 不走 `upsertMessage`：那条路是给 AG-UI 事件用的，靠事件自带的 messageId 认人，而用户输入是
 * 后端另一张表里的记录，没有那个 id。消息 id 用后端主键拼出来，回放同一段历史两次也不会出现两
 * 个不同 id 的同一条输入。
 */
export const appendUserMessage = (
  ctx: AgUiApplyContext,
  record: UserMessageRecord,
): ChatMessage | null => {
  const text = String(record.content ?? '');
  const attachments = record.attachments || [];
  if (!text && !attachments.length) return null;

  const message: ChatMessage = {
    id: `user-${record.id}`,
    role: 'user',
    blocks: [
      ...(text ? [{ type: 'text' as const, text }] : []),
      ...attachments.map(attachment => toAttachmentBlock({
        kind: isImageAttachmentMimeType(attachment.mime_type) ? 'image' : 'file',
        filename: attachment.filename,
        size: attachment.size,
        url: attachment.url,
      })),
    ],
    ...(record.delivery_error ? { deliveryError: record.delivery_error } : {}),
  };
  ctx.messages.push(message);
  return message;
};

/**
 * 这条消息在界面上有没有看得见的东西。
 *
 * 思考块一建出来就算，哪怕正文一个字都还没有：它的标题「思考中」「已思考」本身就看得见。
 * 图片和文件块只要在就看得见：没有地址时界面会显示不可用占位。
 */
export const messageHasContent = (message: ChatMessage) => (
  Boolean(message.stopped)
  || message.blocks.some(block => (
    (block.type === 'text' && Boolean(block.text))
    || block.type === 'image'
    || block.type === 'file'
    || (block.type === 'summary' && Boolean(block.items?.length))
    || (block.type === 'tool' && Boolean(block.tool))
    || (block.type === 'reasoning' && Boolean(block.reasoning))
    || (block.type === 'ask-user' && Boolean(block.askUser))
  ))
);

/**
 * 用服务端 `pending_questions` 补全历史回放中缺问题体或仍停在 streaming 的提问卡片。
 */
export const hydratePendingAskUsers = (
  messages: ChatMessage[],
  pendingQuestions: PendingQuestion[],
) => {
  if (!pendingQuestions.length) return;
  const byId = new Map(pendingQuestions.map(item => [item.tool_call_id, item]));
  for (const message of messages) {
    for (const block of message.blocks) {
      if (block.type !== 'ask-user' || !block.askUser) continue;
      const pending = byId.get(block.askUser.id);
      if (!pending) continue;
      if (!block.askUser.questions.length && pending.questions.length) {
        block.askUser.questions = pending.questions;
      }
      if (block.askUser.state === 'streaming') {
        block.askUser.state = 'pending';
      }
    }
  }
};

/** 从指定助手消息里提取当前处于 `pending` 态的提问，用作同步状态返回前的兜底列表。 */
export const collectPendingAskUsers = (message: ChatMessage | undefined): PendingQuestion[] => {
  if (!message) return [];
  const items: PendingQuestion[] = [];
  for (const block of message.blocks) {
    if (
      block.type === 'ask-user'
      && block.askUser
      && block.askUser.state === 'pending'
      && block.askUser.questions.length
    ) {
      items.push({
        tool_call_id: block.askUser.id,
        questions: block.askUser.questions,
      });
    }
  }
  return items;
};

/**
 * 这一轮的可复用助手消息：最后一条用户消息之后、且不是历史失败占位的那条，没有就是 undefined。
 *
 * 不能越过用户消息往前找：一轮在模型开口之前就失败了，历史里只有 RUN_STARTED / RUN_ERROR，
 * 没有任何助手文本事件，回放时这一轮根本没有自己的助手消息。往前找会找到上一轮的回复，把这一
 * 轮的报错接到它末尾。
 *
 * 同样要排除 `history-error` 占位，和 `upsertMessage` / `currentAssistant` 保持同一套
 * 口径，避免历史失败后作答待确认问题时把续跑进度写到报错占位卡片上。
 */
export const currentTurnAssistant = (messages: ChatMessage[]) => {
  for (let index = messages.length - 1; index >= 0; index--) {
    const item = messages[index];
    if (item.role === 'user') return undefined;
    if (isReusableTurnAssistant(item)) return item;
  }
  return undefined;
};

/** 同 `currentTurnAssistant`，这一轮还没有助手消息时新起一条。 */
const ensureCurrentTurnAssistant = (ctx: AgUiApplyContext): ChatMessage => {
  const existing = currentTurnAssistant(ctx.messages);
  if (existing) return existing;
  ctx.messages.push({ id: createLocalId(), role: 'assistant', blocks: [] });
  // 改接进列表之后的那一份，见 `appendBlock`。
  return ctx.messages[ctx.messages.length - 1];
};

/**
 * 把一轮的报错接到这一轮的助手消息上，没有就新起一条。
 *
 * 只有这条消息里除了报错什么都没有时才整条标红：模型已经说过的话、调过的工具都是真实发生过
 * 的，标红会让它们看起来也出了错。
 */
export const appendRunError = (ctx: AgUiApplyContext, errorText: string) => {
  const assistant = ensureCurrentTurnAssistant(ctx);
  if (!messageHasContent(assistant)) {
    assistant.tone = 'error';
    assistant.blocks = [{ type: 'text', text: errorText }];
  } else if (!assistant.blocks.some(block => block.type === 'text' && block.text === errorText)) {
    assistant.blocks.push({ type: 'text', text: errorText });
  }
  assistant.progress = '';
};

/** 这一轮被停下了：记在它的助手消息上，模型还没开口就被停下的话新起一条。 */
export const markRunStopped = (ctx: AgUiApplyContext) => {
  const assistant = ensureCurrentTurnAssistant(ctx);
  assistant.stopped = true;
  assistant.progress = '';
};

export async function* readSseEvents(response: Response): AsyncGenerator<AgUiEvent> {
  if (!response.body) return;

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  const consume = (chunk: string): AgUiEvent[] => {
    const events: AgUiEvent[] = [];
    for (const block of chunk.split('\n\n')) {
      const raw = block
        .split('\n')
        .filter(line => line.startsWith('data:'))
        .map(line => line.slice(5).trimStart())
        .join('\n');
      if (!raw) continue;
      try {
        events.push(JSON.parse(raw));
      } catch {
        // 忽略非 JSON 心跳
      }
    }
    return events;
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split('\n\n');
    buffer = parts.pop() || '';
    for (const event of consume(`${parts.join('\n\n')}${parts.length ? '\n\n' : ''}`)) {
      yield event;
    }
  }

  if (buffer.trim()) {
    for (const event of consume(`${buffer}\n\n`)) {
      yield event;
    }
  }
}
