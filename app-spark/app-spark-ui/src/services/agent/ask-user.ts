import type {
  AskUserAnswerInput,
  AskUserOption,
  AskUserQuestion,
  AskUserResponseInput,
  PendingQuestion,
} from '@/http/types';

/** Agent 发起澄清提问时使用的工具名，与 pydantic-ai-harness 的 AskUser 保持一致。 */
export const ASK_USER_TOOL_NAME = 'ask_user_question';

/** 与后端单轮文本长度限制保持一致。 */
export const ASK_USER_CUSTOM_ANSWER_MAX_LENGTH = 32 * 1024;

/** 用户点击跳过后 Agent 写进 TOOL_CALL_RESULT 的固定文案。 */
export const ASK_USER_DECLINED_RESULT = (
  'The user declined to answer. Continue without the answer, or ask differently if it is essential.'
);

/** 用户未操作卡片而是直接发了新消息时，Agent 关闭旧提问写进 TOOL_CALL_RESULT 的固定文案。 */
export const ASK_USER_BYPASSED_RESULT = (
  "The user did not answer the question directly and sent a new message instead. Follow the user's new message."
);

export interface AskUserDraftEntry {
  selected: string[];
  useCustom: boolean;
  customAnswer: string;
}

/** AIDev 交互：单选题首次选择预设项时自动前进；改选、多选和末题都停留在当前页。 */
export const shouldAutoAdvanceAskUserQuestion = (
  question: AskUserQuestion,
  wasComplete: boolean,
  isLastPage: boolean,
  explicitSelection = true,
): boolean => (
  explicitSelection && !question.multi_select && !wasComplete && !isLastPage
);

/** 输入法确认候选词的 Enter 不属于用户提交自定义回答。 */
export const shouldHandleAskUserEnter = (
  event: { isComposing: boolean; keyCode?: number },
): boolean => !event.isComposing && event.keyCode !== 229;

/** 只有失去活动入口且不在处理中时，历史块才需要补回只读问题上下文。 */
export const shouldShowUnresolvedAskUserDetails = (
  active: boolean,
  live: boolean,
  processing: boolean,
  questionCount: number,
): boolean => !active && !live && !processing && questionCount > 0;

/** 自定义回答与预设项互斥；多选题再次点击自定义项时可取消，单选题保持选中。 */
export const toggleAskUserCustomDraft = (
  question: AskUserQuestion,
  draft: AskUserDraftEntry,
): boolean => {
  if (question.multi_select && draft.useCustom) {
    draft.useCustom = false;
    return false;
  }
  draft.useCustom = true;
  draft.selected = [];
  return true;
};

export interface ParsedAskUserResult {
  state: 'answered' | 'declined' | 'bypassed';
  answers?: Record<string, string[]>;
}

const isRecord = (value: unknown): value is Record<string, unknown> => (
  Boolean(value) && typeof value === 'object' && !Array.isArray(value)
);

const parseOption = (raw: unknown): AskUserOption | null => {
  if (!isRecord(raw) || typeof raw.label !== 'string' || !raw.label.trim()) return null;
  const description = typeof raw.description === 'string' && raw.description.trim()
    ? raw.description
    : undefined;
  return description ? { label: raw.label, description } : { label: raw.label };
};

const parseQuestion = (raw: unknown): AskUserQuestion | null => {
  if (!isRecord(raw)) return null;
  if (typeof raw.question !== 'string' || !raw.question.trim()) return null;
  if (typeof raw.header !== 'string' || !raw.header.trim()) return null;
  if (!Array.isArray(raw.options)) return null;
  const options = raw.options
    .map(parseOption)
    .filter((option): option is AskUserOption => option !== null);
  if (!options.length) return null;
  return {
    question: raw.question,
    header: raw.header,
    options,
    multi_select: Boolean(raw.multi_select ?? raw.multiSelect),
  };
};

/**
 * 解析 `ask_user_question` 工具参数 JSON 中的问题列表。
 *
 * 参数在流式阶段可能不完整，解析失败返回 null，等 `TOOL_CALL_END` 再解析完整文本。
 */
export const parseAskUserQuestions = (argsText: string): AskUserQuestion[] | null => {
  const trimmed = argsText.trim();
  if (!trimmed.startsWith('{')) return null;
  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    return null;
  }
  if (!isRecord(parsed) || !Array.isArray(parsed.questions)) return null;
  const questions = parsed.questions
    .map(parseQuestion)
    .filter((item): item is AskUserQuestion => item !== null);
  return questions.length ? questions : null;
};

const normalizeAnswersMap = (raw: Record<string, unknown>): Record<string, string[]> => {
  const result: Record<string, string[]> = {};
  for (const [header, value] of Object.entries(raw)) {
    if (Array.isArray(value)) {
      const items = value
        .map(item => (typeof item === 'string' ? item.trim() : ''))
        .filter(Boolean);
      if (items.length) result[header] = items;
    } else if (typeof value === 'string' && value.trim()) {
      result[header] = [value.trim()];
    }
  }
  return result;
};

/**
 * 解析 `ask_user_question` 的 `TOOL_CALL_RESULT.content`。
 *
 * Agent 会写入三种载荷之一：跳过固定文案、旁路固定文案，或 `Record<header, string[]>` JSON。
 */
export const parseAskUserResult = (content: unknown): ParsedAskUserResult => {
  if (typeof content === 'string') {
    const trimmed = content.trim();
    if (trimmed === ASK_USER_DECLINED_RESULT) return { state: 'declined' };
    if (trimmed === ASK_USER_BYPASSED_RESULT) return { state: 'bypassed' };
    if (trimmed.startsWith('{')) {
      try {
        const parsed = JSON.parse(trimmed);
        if (isRecord(parsed)) {
          return { state: 'answered', answers: normalizeAnswersMap(parsed) };
        }
      } catch {
        // 非 JSON 结果兜底为已回答，避免卡片永久停留在可交互态。
      }
    }
    return { state: 'answered', answers: {} };
  }
  if (isRecord(content)) {
    return { state: 'answered', answers: normalizeAnswersMap(content) };
  }
  return { state: 'answered', answers: {} };
};

export const createEmptyAskUserDraft = (
  questions: AskUserQuestion[],
): Record<string, AskUserDraftEntry> => {
  const draft: Record<string, AskUserDraftEntry> = {};
  for (const question of questions) {
    draft[question.header] = {
      selected: [],
      useCustom: false,
      customAnswer: '',
    };
  }
  return draft;
};

/**
 * 判断每道题是否都已填写合法回答。
 *
 * 与后端 `check_response` 约束对齐：预设选项和自定义输入互斥；未走自定义时至少选一项，
 * 单选题最多选一项；走自定义时输入去空后非空。
 */
export const isAskUserDraftComplete = (
  questions: AskUserQuestion[],
  draft: Record<string, AskUserDraftEntry>,
): boolean => {
  if (!questions.length) return false;
  return questions.every((question) => {
    const entry = draft[question.header];
    if (!entry) return false;
    if (entry.useCustom) {
      return Boolean(entry.customAnswer.trim());
    }
    if (!entry.selected.length) return false;
    return question.multi_select || entry.selected.length === 1;
  });
};

export const buildAskUserResponse = (
  toolCallId: string,
  questions: AskUserQuestion[],
  draft: Record<string, AskUserDraftEntry>,
): AskUserResponseInput => {
  const answers: AskUserAnswerInput[] = questions.map((question) => {
    const entry = draft[question.header];
    if (entry?.useCustom) {
      return {
        header: question.header,
        selected: [],
        custom_answer: entry.customAnswer.trim(),
      };
    }
    return {
      header: question.header,
      selected: [...(entry?.selected || [])],
    };
  });
  return {
    tool_call_id: toolCallId,
    answers,
    cancelled: false,
  };
};

export interface PendingAskUserPage {
  toolCallId: string;
  question: AskUserQuestion;
}

export type PendingAskUserDrafts = Record<
string,
Record<string, AskUserDraftEntry>
>;

/** 将多个并行提问调用展平成一个连续分页序列，仍保留各自的 tool_call_id。 */
export const flattenPendingAskUserQuestions = (
  pending: PendingQuestion[],
): PendingAskUserPage[] => pending.flatMap(item => (
  item.questions.map(question => ({ toolCallId: item.tool_call_id, question }))
));

export const createPendingAskUserDrafts = (
  pending: PendingQuestion[],
): PendingAskUserDrafts => {
  const drafts: PendingAskUserDrafts = {};
  for (const item of pending) {
    drafts[item.tool_call_id] = createEmptyAskUserDraft(item.questions);
  }
  return drafts;
};

export const arePendingAskUserDraftsComplete = (
  pending: PendingQuestion[],
  drafts: PendingAskUserDrafts,
): boolean => (
  Boolean(pending.length)
  && pending.every(item => (
    isAskUserDraftComplete(item.questions, drafts[item.tool_call_id] || {})
  ))
);

/** 后端要求一次恢复覆盖全部挂起调用，因此最终提交时按 tool_call_id 分组构造响应。 */
export const buildPendingAskUserResponses = (
  pending: PendingQuestion[],
  drafts: PendingAskUserDrafts,
): AskUserResponseInput[] => pending.map(item => (
  buildAskUserResponse(
    item.tool_call_id,
    item.questions,
    drafts[item.tool_call_id] || {},
  )
));

export const buildDeclinedAskUserResponses = (
  pending: PendingQuestion[],
): AskUserResponseInput[] => pending.map(item => ({
  tool_call_id: item.tool_call_id,
  answers: [],
  cancelled: true,
}));
