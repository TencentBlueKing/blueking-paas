<template>
  <div v-if="askUser.state === 'streaming'" class="ask-user ask-user--streaming">
    <LiveDot :live="live" />
    <span>正在整理确认问题…</span>
  </div>

  <div v-else-if="askUser.state === 'answered'" class="ask-user ask-user--summary">
    <div class="ask-user__summary-head">
      <Done class="ask-user__check" />
      <span>已确认需求细节</span>
    </div>
    <dl v-if="answeredEntries.length" class="ask-user__summary-list">
      <div
        v-for="entry in answeredEntries"
        :key="entry.header"
        class="ask-user__summary-row"
      >
        <dt>{{ entry.header }}</dt>
        <dd>{{ entry.values.join('、') }}</dd>
      </div>
    </dl>
  </div>

  <div v-else-if="askUser.state === 'declined'" class="ask-user ask-user--muted">
    <Done class="ask-user__check is-muted" />
    <span>已跳过确认，按默认方案继续</span>
  </div>

  <div v-else-if="askUser.state === 'bypassed'" class="ask-user ask-user--muted">
    <Done class="ask-user__check is-muted" />
    <span>已直接回复新消息继续</span>
  </div>

  <div
    v-else-if="showUnresolvedDetails"
    class="ask-user ask-user--summary ask-user--unresolved"
  >
    <div class="ask-user__summary-head">
      <LiveDot />
      <span>需求确认未完成</span>
    </div>
    <ul class="ask-user__question-list">
      <li
        v-for="question in askUser.questions"
        :key="`${question.header}:${question.question}`"
      >
        <strong>{{ question.header }}</strong>
        <span>{{ question.question }}</span>
        <small>
          可选：{{ question.options.map(option => option.label).join('、') }}
        </small>
      </li>
    </ul>
  </div>

  <div
    v-else
    class="ask-user ask-user--pending"
  >
    <LiveDot :live="Boolean(live || processing)" />
    <span>
      <strong>{{ pendingLabel }}</strong>
      <small v-if="active">
        {{ askUser.questions.length }} 项问题已固定在输入框上方
      </small>
    </span>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue';
import { Done } from 'bkui-vue/lib/icon';
import { shouldShowUnresolvedAskUserDetails } from '@/services/agent/ask-user';
import LiveDot from './LiveDot.vue';
import type { ChatAskUser } from './types';

const props = defineProps<{
  askUser: ChatAskUser;
  live?: boolean;
  /** 当前提问是否仍由服务端挂起；消息流只据此显示定位提示，不承担答题交互。 */
  active?: boolean;
  /** 回答或旁路消息已经发出，等待 TOOL_CALL_RESULT 将历史块收敛。 */
  processing?: boolean;
}>();

const pendingLabel = computed(() => {
  if (props.active) return '等待确认需求细节';
  if (props.live) return '正在准备确认问题…';
  if (props.processing) return '正在处理确认结果…';
  return '需求确认未完成';
});

const showUnresolvedDetails = computed(() => (
  shouldShowUnresolvedAskUserDetails(
    Boolean(props.active),
    Boolean(props.live),
    Boolean(props.processing),
    props.askUser.questions.length,
  )
));

const answeredEntries = computed(() => {
  const answers = props.askUser.answers || {};
  return Object.entries(answers)
    .filter(([, values]) => values.length > 0)
    .map(([header, values]) => ({ header, values }));
});
</script>

<style lang="postcss" scoped>
.ask-user {
  margin: 8px 0;
  font-size: 13px;
  line-height: 1.5;
}

.ask-user--streaming,
.ask-user--muted {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 6px 10px;
  color: #5a6270;
  background: #f5f7fa;
  border-radius: 8px;
}

.ask-user--summary {
  padding: 8px 10px;
  background: #f5f7fa;
  border: 1px solid #e7ecf3;
  border-radius: 10px;
}

.ask-user--pending {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  padding: 7px 10px;
  color: #5a6270;
  background: #f5f7fa;
  border-radius: 8px;
}

.ask-user--pending > span {
  display: flex;
  flex-direction: column;
  min-width: 0;
}

.ask-user--pending :deep(.live-dot) {
  margin-top: 5px;
}

.ask-user--pending strong {
  color: #424a57;
  font-size: 12px;
  font-weight: 500;
  line-height: 18px;
}

.ask-user--pending small {
  color: #88919e;
  font-size: 11px;
  line-height: 17px;
}

.ask-user__summary-head {
  display: flex;
  align-items: center;
  gap: 6px;
  color: #424a57;
  font-weight: 500;
}

.ask-user__summary-list {
  margin: 6px 0 0;
  padding: 0;
}

.ask-user__question-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 8px 0 0;
  padding: 0;
  list-style: none;
}

.ask-user__question-list li,
.ask-user__question-list li > span,
.ask-user__question-list li > small {
  display: block;
}

.ask-user__question-list li {
  color: #424a57;
  font-size: 12px;
  line-height: 18px;
}

.ask-user__question-list li > strong {
  margin-right: 6px;
  color: #244fc4;
  font-weight: 600;
}

.ask-user__question-list li > span {
  margin-top: 2px;
}

.ask-user__question-list li > small {
  margin-top: 2px;
  color: #7a8494;
  font-size: 11px;
  line-height: 17px;
}

.ask-user__summary-row {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin-top: 4px;
  font-size: 12px;
}

.ask-user__summary-row dt {
  flex-shrink: 0;
  color: #7a8494;
}

.ask-user__summary-row dd {
  margin: 0;
  color: #1d2026;
  word-break: break-word;
}

.ask-user__check {
  flex-shrink: 0;
  color: #2f5bff;
  font-size: 14px;
}

.ask-user__check.is-muted {
  color: #8b93a0;
}
</style>
