import assert from 'node:assert/strict';
import { test } from 'node:test';

import type { AskUserQuestion } from '../../http/types.ts';
import {
  ASK_USER_BYPASSED_RESULT,
  ASK_USER_DECLINED_RESULT,
  arePendingAskUserDraftsComplete,
  buildDeclinedAskUserResponses,
  buildPendingAskUserResponses,
  buildAskUserResponse,
  createPendingAskUserDrafts,
  createEmptyAskUserDraft,
  flattenPendingAskUserQuestions,
  isAskUserDraftComplete,
  parseAskUserQuestions,
  parseAskUserResult,
  shouldAutoAdvanceAskUserQuestion,
  shouldHandleAskUserEnter,
  shouldShowUnresolvedAskUserDetails,
  toggleAskUserCustomDraft,
} from './ask-user.ts';

const sampleQuestions: AskUserQuestion[] = [
  {
    header: 'Style',
    question: 'Choose a visual style',
    options: [
      { label: 'Minimal', description: 'Clean layout' },
      { label: 'Bold' },
    ],
    multi_select: false,
  },
  {
    header: 'Features',
    question: 'Pick features to include',
    options: [
      { label: 'Dark mode' },
      { label: 'Export CSV' },
    ],
    multi_select: true,
  },
];

test('parseAskUserQuestions 解析完整 JSON 并忽略半截内容', () => {
  assert.equal(parseAskUserQuestions('{"questions":['), null);
  assert.equal(parseAskUserQuestions('{}'), null);

  const parsed = parseAskUserQuestions(JSON.stringify({
    questions: [
      {
        header: 'Style',
        question: 'Choose style',
        options: [{ label: 'Minimal', description: 'Clean' }, { label: 'Bold' }],
        multi_select: false,
      },
      {
        header: 'Features',
        question: 'Pick features',
        options: [{ label: 'Export' }],
        multiSelect: true,
      },
    ],
  }));

  assert.deepEqual(parsed, [
    {
      header: 'Style',
      question: 'Choose style',
      options: [{ label: 'Minimal', description: 'Clean' }, { label: 'Bold' }],
      multi_select: false,
    },
    {
      header: 'Features',
      question: 'Pick features',
      options: [{ label: 'Export' }],
      multi_select: true,
    },
  ]);
});

test('parseAskUserResult 区分回答、跳过与直接发新消息旁路', () => {
  assert.deepEqual(parseAskUserResult(ASK_USER_DECLINED_RESULT), { state: 'declined' });
  assert.deepEqual(parseAskUserResult(ASK_USER_BYPASSED_RESULT), { state: 'bypassed' });
  assert.deepEqual(
    parseAskUserResult(JSON.stringify({ Style: ['Bold'], Features: ['Dark mode', 'Export CSV'] })),
    {
      state: 'answered',
      answers: { Style: ['Bold'], Features: ['Dark mode', 'Export CSV'] },
    },
  );
  assert.deepEqual(parseAskUserResult('unexpected plain text'), {
    state: 'answered',
    answers: {},
  });
});

test('草稿校验与构建请求体遵守预设选项和自定义输入互斥约束', () => {
  const draft = createEmptyAskUserDraft(sampleQuestions);
  assert.equal(isAskUserDraftComplete(sampleQuestions, draft), false);

  draft.Style.selected = ['Minimal'];
  assert.equal(isAskUserDraftComplete(sampleQuestions, draft), false);

  draft.Features.useCustom = true;
  draft.Features.customAnswer = '   ';
  assert.equal(isAskUserDraftComplete(sampleQuestions, draft), false);

  draft.Features.customAnswer = '  Keyboard shortcuts  ';
  assert.equal(isAskUserDraftComplete(sampleQuestions, draft), true);

  assert.deepEqual(buildAskUserResponse('call-ask-1', sampleQuestions, draft), {
    tool_call_id: 'call-ask-1',
    answers: [
      { header: 'Style', selected: ['Minimal'] },
      { header: 'Features', selected: [], custom_answer: 'Keyboard shortcuts' },
    ],
    cancelled: false,
  });
});

test('单选题仅在首次选择预设项且不是末题时自动前进', () => {
  const single = sampleQuestions[0];
  const multiple = sampleQuestions[1];

  assert.equal(shouldAutoAdvanceAskUserQuestion(single, false, false), true);
  assert.equal(shouldAutoAdvanceAskUserQuestion(single, true, false), false);
  assert.equal(shouldAutoAdvanceAskUserQuestion(single, false, true), false);
  assert.equal(shouldAutoAdvanceAskUserQuestion(multiple, false, false), false);
  assert.equal(shouldAutoAdvanceAskUserQuestion(single, false, false, false), false);
});

test('输入法组合输入不会触发自定义回答继续操作', () => {
  assert.equal(shouldHandleAskUserEnter({ isComposing: true }), false);
  assert.equal(shouldHandleAskUserEnter({ isComposing: false, keyCode: 229 }), false);
  assert.equal(shouldHandleAskUserEnter({ isComposing: false, keyCode: 13 }), true);
});

test('仅为失去活动入口的未完成问题展示只读上下文', () => {
  assert.equal(shouldShowUnresolvedAskUserDetails(false, false, false, 2), true);
  assert.equal(shouldShowUnresolvedAskUserDetails(true, false, false, 2), false);
  assert.equal(shouldShowUnresolvedAskUserDetails(false, true, false, 2), false);
  assert.equal(shouldShowUnresolvedAskUserDetails(false, false, true, 2), false);
  assert.equal(shouldShowUnresolvedAskUserDetails(false, false, false, 0), false);
});

test('自定义回答与预设项互斥，且多选题的自定义项可以再次点击取消', () => {
  const multiDraft = {
    selected: ['Dark mode', 'Export CSV'],
    useCustom: false,
    customAnswer: 'Keyboard shortcuts',
  };
  assert.equal(toggleAskUserCustomDraft(sampleQuestions[1], multiDraft), true);
  assert.deepEqual(multiDraft, {
    selected: [],
    useCustom: true,
    customAnswer: 'Keyboard shortcuts',
  });
  assert.equal(toggleAskUserCustomDraft(sampleQuestions[1], multiDraft), false);
  assert.equal(multiDraft.useCustom, false);
  assert.equal(multiDraft.customAnswer, 'Keyboard shortcuts');

  const singleDraft = { selected: [], useCustom: true, customAnswer: 'Retro' };
  assert.equal(toggleAskUserCustomDraft(sampleQuestions[0], singleDraft), true);
  assert.equal(singleDraft.useCustom, true);
});

test('悬浮答题卡按问题分页，并一次提交全部挂起调用', () => {
  const pending = [
    { tool_call_id: 'call-1', questions: sampleQuestions },
    {
      tool_call_id: 'call-2',
      questions: [{
        header: 'Audience',
        question: 'Choose audience',
        options: [{ label: 'Internal' }, { label: 'Public' }],
        multi_select: false,
      }],
    },
  ];
  const drafts = createPendingAskUserDrafts(pending);

  assert.deepEqual(
    flattenPendingAskUserQuestions(pending).map(item => [
      item.toolCallId,
      item.question.header,
    ]),
    [
      ['call-1', 'Style'],
      ['call-1', 'Features'],
      ['call-2', 'Audience'],
    ],
  );
  assert.equal(arePendingAskUserDraftsComplete(pending, drafts), false);

  drafts['call-1'].Style.selected = ['Bold'];
  drafts['call-1'].Features.selected = ['Export CSV'];
  drafts['call-2'].Audience.selected = ['Internal'];
  assert.equal(arePendingAskUserDraftsComplete(pending, drafts), true);
  assert.deepEqual(buildPendingAskUserResponses(pending, drafts), [
    {
      tool_call_id: 'call-1',
      answers: [
        { header: 'Style', selected: ['Bold'] },
        { header: 'Features', selected: ['Export CSV'] },
      ],
      cancelled: false,
    },
    {
      tool_call_id: 'call-2',
      answers: [{ header: 'Audience', selected: ['Internal'] }],
      cancelled: false,
    },
  ]);
  assert.deepEqual(buildDeclinedAskUserResponses(pending), [
    { tool_call_id: 'call-1', answers: [], cancelled: true },
    { tool_call_id: 'call-2', answers: [], cancelled: true },
  ]);
});
