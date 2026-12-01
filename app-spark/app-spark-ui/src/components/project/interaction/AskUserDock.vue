<template>
  <Transition name="ask-user-dock">
    <section
      v-if="currentPage"
      class="ask-user-dock"
      aria-labelledby="ask-user-dock-title"
    >
      <header class="ask-user-dock__header">
        <div>
          <strong id="ask-user-dock-title">需要确认以下细节</strong>
          <span>完成选择后，Agent 将继续处理</span>
        </div>
        <span class="ask-user-dock__progress" aria-live="polite">
          {{ currentIndex + 1 }} / {{ pages.length }}
        </span>
      </header>

      <div ref="bodyRef" class="ask-user-dock__body">
        <div class="ask-user-dock__question-head">
          <span class="ask-user-dock__chip">{{ currentPage.question.header }}</span>
          <span v-if="currentPage.question.multi_select" class="ask-user-dock__mode">
            可多选
          </span>
        </div>
        <p id="ask-user-current-question" class="ask-user-dock__question">
          {{ currentPage.question.question }}
        </p>

        <div
          class="ask-user-dock__options"
          :role="currentPage.question.multi_select ? 'group' : 'radiogroup'"
          aria-labelledby="ask-user-current-question"
        >
          <button
            v-for="option in currentPage.question.options"
            :key="option.label"
            type="button"
            class="ask-user-dock__option"
            :class="{ 'is-selected': isOptionSelected(option.label) }"
            :role="currentPage.question.multi_select ? 'checkbox' : 'radio'"
            :aria-checked="isOptionSelected(option.label)"
            :tabindex="getOptionTabIndex(option.label)"
            :data-option-label="option.label"
            :disabled="busy"
            @click="toggleOption(option.label)"
            @keydown="handleOptionKeydown"
          >
            <span
              class="ask-user-dock__indicator"
              :class="{ 'is-multi': currentPage.question.multi_select }"
              aria-hidden="true"
            />
            <span class="ask-user-dock__option-body">
              <span class="ask-user-dock__option-label">{{ option.label }}</span>
              <span v-if="option.description" class="ask-user-dock__option-desc">
                {{ option.description }}
              </span>
            </span>
          </button>

          <div
            class="ask-user-dock__custom"
            :class="{ 'is-selected': isCustomSelected }"
          >
            <button
              type="button"
              class="ask-user-dock__option ask-user-dock__option--custom"
              :class="{ 'is-selected': isCustomSelected }"
              :role="currentPage.question.multi_select ? 'checkbox' : 'radio'"
              :aria-checked="isCustomSelected"
              :tabindex="getCustomOptionTabIndex()"
              data-custom-option
              :disabled="busy"
              @click="selectCustom()"
              @keydown="handleOptionKeydown"
            >
              <span
                class="ask-user-dock__indicator"
                :class="{ 'is-multi': currentPage.question.multi_select }"
                aria-hidden="true"
              />
              <span class="ask-user-dock__option-label">其他（自定义说明）</span>
            </button>
            <input
              v-if="isCustomSelected"
              ref="customInputRef"
              v-model="currentDraft.customAnswer"
              type="text"
              class="ask-user-dock__custom-input"
              placeholder="输入你的想法…"
              :aria-label="`${currentPage.question.question}的自定义回答`"
              :maxlength="ASK_USER_CUSTOM_ANSWER_MAX_LENGTH"
              :disabled="busy"
              @keydown.enter="handleCustomEnter"
            >
          </div>
        </div>
      </div>

      <footer class="ask-user-dock__footer">
        <button
          type="button"
          class="ask-user-dock__skip"
          :disabled="busy"
          @click="handleSkip"
        >
          跳过，按推荐继续
        </button>
        <div class="ask-user-dock__navigation">
          <button
            v-if="currentIndex > 0"
            type="button"
            class="ask-user-dock__button is-secondary"
            :disabled="busy"
            @click="goPrevious"
          >
            <AppIcon name="chevron-left" />
            上一题
          </button>
          <button
            type="button"
            class="ask-user-dock__button is-primary"
            :disabled="busy || !canContinue"
            @click="handleContinue"
          >
            {{ isLastPage ? '提交回答' : '下一题' }}
            <AppIcon v-if="!isLastPage" name="chevron-right" />
          </button>
        </div>
      </footer>
    </section>
  </Transition>
</template>

<script setup lang="ts">
import {
  computed,
  nextTick,
  ref,
  watch,
} from 'vue';
import AppIcon from '@/components/AppIcon.vue';
import type { PendingQuestion } from '@/http/types';
import {
  ASK_USER_CUSTOM_ANSWER_MAX_LENGTH,
  arePendingAskUserDraftsComplete,
  buildDeclinedAskUserResponses,
  buildPendingAskUserResponses,
  createPendingAskUserDrafts,
  flattenPendingAskUserQuestions,
  isAskUserDraftComplete,
  shouldAutoAdvanceAskUserQuestion,
  shouldHandleAskUserEnter,
  toggleAskUserCustomDraft,
} from '@/services/agent/ask-user';
import type {
  AskUserDraftEntry,
  PendingAskUserDrafts,
} from '@/services/agent/ask-user';

const props = defineProps<{
  pendingQuestions: PendingQuestion[];
  contextKey: string;
  busy?: boolean;
}>();

const emit = defineEmits<{
  (e: 'submit', responses: ReturnType<typeof buildPendingAskUserResponses>): void;
}>();

const drafts = ref<PendingAskUserDrafts>({});
const currentIndex = ref(0);
const bodyRef = ref<HTMLElement>();
const customInputRef = ref<HTMLInputElement>();
let lastPendingSignature = '';

const pages = computed(() => flattenPendingAskUserQuestions(props.pendingQuestions));
const currentPage = computed(() => pages.value[currentIndex.value] ?? null);
const isLastPage = computed(() => currentIndex.value === pages.value.length - 1);

const currentDraft = computed<AskUserDraftEntry | null>(() => {
  const page = currentPage.value;
  if (!page) return null;
  return drafts.value[page.toolCallId]?.[page.question.header] ?? null;
});
const isCustomSelected = computed(() => Boolean(currentDraft.value?.useCustom));
const currentComplete = computed(() => {
  const page = currentPage.value;
  if (!page) return false;
  return isAskUserDraftComplete(
    [page.question],
    drafts.value[page.toolCallId] || {},
  );
});
const allComplete = computed(() => (
  arePendingAskUserDraftsComplete(props.pendingQuestions, drafts.value)
));
const canContinue = computed(() => (
  !isLastPage.value || allComplete.value
));

const pendingSignature = computed(() => JSON.stringify(
  props.pendingQuestions.map(item => ({
    id: item.tool_call_id,
    questions: item.questions,
  })),
));

watch(() => props.contextKey, () => {
  drafts.value = createPendingAskUserDrafts(props.pendingQuestions);
  currentIndex.value = 0;
  lastPendingSignature = pendingSignature.value === '[]' ? '' : pendingSignature.value;
}, { immediate: true });

watch(pendingSignature, (signature) => {
  // 提交时 store 会短暂清空 pendingQuestions；不在空态清草稿，失败恢复后用户无需重选。
  if (!signature || signature === '[]') return;
  if (signature !== lastPendingSignature) {
    drafts.value = createPendingAskUserDrafts(props.pendingQuestions);
    currentIndex.value = 0;
    lastPendingSignature = signature;
  }
}, { immediate: true });

watch(pages, (nextPages) => {
  if (nextPages.length && currentIndex.value >= nextPages.length) {
    currentIndex.value = nextPages.length - 1;
  }
});

watch(currentIndex, () => {
  void nextTick(() => {
    if (!bodyRef.value) return;
    bodyRef.value.scrollTop = 0;
    bodyRef.value
      .querySelector<HTMLButtonElement>('.ask-user-dock__option[tabindex="0"]')
      ?.focus();
  });
});

const isOptionSelected = (label: string) => (
  !currentDraft.value?.useCustom && Boolean(currentDraft.value?.selected.includes(label))
);

const getOptionTabIndex = (label: string) => {
  const page = currentPage.value;
  if (!page || page.question.multi_select) return 0;
  if (currentDraft.value?.useCustom) return -1;
  const selected = currentDraft.value?.selected[0];
  if (selected) return selected === label ? 0 : -1;
  return page.question.options[0]?.label === label ? 0 : -1;
};

const getCustomOptionTabIndex = () => {
  const page = currentPage.value;
  if (!page || page.question.multi_select) return 0;
  return currentDraft.value?.useCustom ? 0 : -1;
};

const toggleOption = (label: string, allowAutoAdvance = true) => {
  if (props.busy || !currentPage.value || !currentDraft.value) return;
  const page = currentPage.value;
  const wasComplete = currentComplete.value;
  const entry = currentDraft.value;
  entry.useCustom = false;
  if (page.question.multi_select) {
    const index = entry.selected.indexOf(label);
    if (index >= 0) entry.selected.splice(index, 1);
    else entry.selected.push(label);
  } else {
    entry.selected = [label];
  }
  if (shouldAutoAdvanceAskUserQuestion(
    page.question,
    wasComplete,
    isLastPage.value,
    allowAutoAdvance,
  )) {
    currentIndex.value += 1;
  }
};

const selectCustom = (focusInput = true) => {
  if (props.busy || !currentPage.value || !currentDraft.value) return;
  const entry = currentDraft.value;
  const selected = toggleAskUserCustomDraft(currentPage.value.question, entry);
  if (selected && focusInput) void nextTick(() => customInputRef.value?.focus());
};

const handleOptionKeydown = (event: KeyboardEvent) => {
  if (props.busy || currentPage.value?.question.multi_select) return;
  const keys = ['ArrowDown', 'ArrowRight', 'ArrowUp', 'ArrowLeft', 'Home', 'End'];
  if (!keys.includes(event.key)) return;
  const buttons = Array.from(
    bodyRef.value?.querySelectorAll<HTMLButtonElement>('[role="radio"]') || [],
  );
  if (!buttons.length) return;
  const current = buttons.indexOf(event.currentTarget as HTMLButtonElement);
  if (current < 0) return;
  event.preventDefault();
  let next = current;
  if (event.key === 'Home') next = 0;
  else if (event.key === 'End') next = buttons.length - 1;
  else if (event.key === 'ArrowDown' || event.key === 'ArrowRight') {
    next = (current + 1) % buttons.length;
  } else {
    next = (current - 1 + buttons.length) % buttons.length;
  }
  buttons[next].focus();
  if (buttons[next].hasAttribute('data-custom-option')) {
    selectCustom(false);
    return;
  }
  const label = buttons[next].dataset.optionLabel;
  if (label) toggleOption(label, false);
};

const goPrevious = () => {
  if (props.busy || currentIndex.value === 0) return;
  currentIndex.value -= 1;
};

const handleContinue = () => {
  if (props.busy || !canContinue.value) return;
  if (!isLastPage.value) {
    currentIndex.value += 1;
    return;
  }
  emit('submit', buildPendingAskUserResponses(props.pendingQuestions, drafts.value));
};

const handleCustomEnter = (event: KeyboardEvent) => {
  if (!shouldHandleAskUserEnter(event)) return;
  event.preventDefault();
  if (!currentComplete.value) return;
  handleContinue();
};

const handleSkip = () => {
  if (props.busy) return;
  emit('submit', buildDeclinedAskUserResponses(props.pendingQuestions));
};
</script>

<style lang="postcss" scoped>
.ask-user-dock {
  position: relative;
  z-index: 3;
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  flex-shrink: 0;
  max-height: min(550px, 62vh);
  margin: 0 16px -4px;
  overflow: hidden;
  color: #12141a;
  background: #fff;
  border: 1px solid #d9e2f2;
  border-radius: 14px;
  box-shadow: 0 10px 30px rgba(35, 48, 74, 0.14);
}

.ask-user-dock__header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 16px 10px;
  border-bottom: 1px solid #edf0f5;
}

.ask-user-dock__header > div {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.ask-user-dock__header strong {
  color: #12141a;
  font-size: 14px;
  font-weight: 600;
  line-height: 20px;
}

.ask-user-dock__header > div > span {
  margin-top: 2px;
  color: #7a8494;
  font-size: 12px;
  line-height: 18px;
}

.ask-user-dock__progress {
  flex-shrink: 0;
  padding: 2px 8px;
  color: #5c6573;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  line-height: 20px;
  background: #f5f7fa;
  border-radius: 999px;
}

.ask-user-dock__body {
  flex: 0 1 auto;
  min-height: 0;
  padding: 12px 16px;
  overflow-y: auto;
  scrollbar-color: #c4cad4 transparent;
  scrollbar-width: thin;
}

.ask-user-dock__body::-webkit-scrollbar {
  width: 6px;
}

.ask-user-dock__body::-webkit-scrollbar-thumb {
  background: #c4cad4;
  border-radius: 3px;
}

.ask-user-dock__question-head {
  display: flex;
  align-items: center;
  gap: 8px;
}

.ask-user-dock__chip {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  min-height: 22px;
  padding: 0 8px;
  overflow: hidden;
  color: #3d6dff;
  font-size: 12px;
  font-weight: 600;
  line-height: 22px;
  text-overflow: ellipsis;
  white-space: nowrap;
  background: #eef2ff;
  border-radius: 6px;
}

.ask-user-dock__mode {
  color: #88919e;
  font-size: 12px;
}

.ask-user-dock__question {
  margin: 8px 0 10px;
  color: #252a33;
  font-size: 13px;
  font-weight: 500;
  line-height: 20px;
}

.ask-user-dock__options {
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.ask-user-dock__option {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  width: 100%;
  min-height: 36px;
  padding: 8px 10px;
  color: #424a57;
  text-align: left;
  cursor: pointer;
  background: #fff;
  border: 1px solid #e4e9f1;
  border-radius: 8px;
  transition: background-color 0.16s ease, border-color 0.16s ease;
}

.ask-user-dock__option:hover:not(:disabled) {
  background: #f7f9ff;
  border-color: #b9c8ff;
}

.ask-user-dock__option.is-selected {
  color: #244fc4;
  background: #f2f5ff;
  border-color: #8ea2ff;
}

.ask-user-dock__option:focus-visible,
.ask-user-dock__button:focus-visible,
.ask-user-dock__skip:focus-visible {
  outline: 2px solid #3d6dff;
  outline-offset: 2px;
}

.ask-user-dock__option.is-selected:focus-visible {
  outline: 0;
}

.ask-user-dock__option:disabled,
.ask-user-dock__button:disabled,
.ask-user-dock__skip:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

.ask-user-dock__indicator {
  position: relative;
  box-sizing: border-box;
  flex-shrink: 0;
  width: 15px;
  height: 15px;
  margin-top: 2px;
  background: #fff;
  border: 1.5px solid #aab2bf;
  border-radius: 50%;
}

.ask-user-dock__indicator.is-multi {
  border-radius: 4px;
}

.ask-user-dock__option.is-selected .ask-user-dock__indicator {
  background: #3d6dff;
  border-color: #3d6dff;
}

.ask-user-dock__option.is-selected .ask-user-dock__indicator::after {
  position: absolute;
  width: 5px;
  height: 5px;
  background: #fff;
  border-radius: 50%;
  content: '';
  inset: 3.5px;
}

.ask-user-dock__option.is-selected .ask-user-dock__indicator.is-multi::after {
  width: 7px;
  height: 4px;
  background: transparent;
  border-bottom: 1.5px solid #fff;
  border-left: 1.5px solid #fff;
  border-radius: 0;
  transform: translate(3px, 3px) rotate(-45deg);
  inset: auto;
}

.ask-user-dock__option-body {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
}

.ask-user-dock__option-label {
  font-size: 13px;
  line-height: 18px;
}

.ask-user-dock__option-desc {
  margin-top: 2px;
  color: #7a8494;
  font-size: 12px;
  line-height: 18px;
}

.ask-user-dock__custom {
  overflow: hidden;
  border-radius: 8px;
}

.ask-user-dock__custom.is-selected {
  background: #f7f9ff;
  border: 1px solid #8ea2ff;
}

.ask-user-dock__custom.is-selected .ask-user-dock__option {
  border-color: transparent;
  border-radius: 8px 8px 0 0;
}

.ask-user-dock__custom-input {
  box-sizing: border-box;
  width: calc(100% - 20px);
  height: 34px;
  margin: 0 10px 10px;
  padding: 0 10px;
  color: #252a33;
  font-size: 13px;
  background: #fff;
  border: 1px solid #dce2ea;
  border-radius: 7px;
}

.ask-user-dock__custom-input:focus-visible {
  border-color: #3d6dff;
  outline: 0;
  box-shadow: 0 0 0 1px #3d6dff;
}

.ask-user-dock__custom-input::placeholder {
  color: #88919e;
}

.ask-user-dock__footer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 12px 12px 16px;
  border-top: 1px solid #edf0f5;
}

.ask-user-dock__skip {
  flex: 1 1 120px;
  min-width: 0;
  padding: 0;
  overflow: hidden;
  color: #3d6dff;
  font-size: 12px;
  line-height: 30px;
  text-align: left;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;
  background: transparent;
  border: 0;
}

.ask-user-dock__skip:hover:not(:disabled) {
  color: #1768ef;
}

.ask-user-dock__navigation {
  display: flex;
  flex-shrink: 0;
  gap: 8px;
  margin-left: auto;
}

.ask-user-dock__button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 3px;
  height: 32px;
  padding: 0 12px;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  border-radius: 8px;
}

.ask-user-dock__button .app-icon {
  width: 14px;
  height: 14px;
}

.ask-user-dock__button.is-secondary {
  color: #5c6573;
  background: #fff;
  border: 1px solid #dce2ea;
}

.ask-user-dock__button.is-secondary:hover:not(:disabled) {
  color: #3d6dff;
  border-color: #8ea2ff;
}

.ask-user-dock__button.is-primary {
  color: #fff;
  background: #3a84ff;
  border: 1px solid #3a84ff;
}

.ask-user-dock__button.is-primary:hover:not(:disabled) {
  background: #1768ef;
  border-color: #1768ef;
}

.ask-user-dock__button.is-primary:disabled {
  color: #aab2bf;
  background: #f0f1f3;
  border-color: #f0f1f3;
}

.ask-user-dock-enter-active,
.ask-user-dock-leave-active {
  transition: opacity 0.18s ease, transform 0.2s cubic-bezier(0.22, 1, 0.36, 1);
}

.ask-user-dock-enter-from,
.ask-user-dock-leave-to {
  opacity: 0;
  transform: translateY(8px);
}

@media (max-width: 760px) {
  .ask-user-dock {
    max-height: min(460px, 58vh);
    margin-right: 12px;
    margin-left: 12px;
  }

  .ask-user-dock__header,
  .ask-user-dock__body {
    padding-right: 12px;
    padding-left: 12px;
  }

  .ask-user-dock__footer {
    align-items: stretch;
    flex-direction: column-reverse;
  }

  .ask-user-dock__navigation {
    width: 100%;
    margin-left: 0;
  }

  .ask-user-dock__button {
    flex: 1;
  }

  .ask-user-dock__skip {
    align-self: flex-start;
  }
}

@media (prefers-reduced-motion: reduce) {
  .ask-user-dock-enter-active,
  .ask-user-dock-leave-active,
  .ask-user-dock__option {
    transition: none;
  }
}
</style>
