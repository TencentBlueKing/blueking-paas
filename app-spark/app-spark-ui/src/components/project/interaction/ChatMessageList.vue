<template>
  <div class="chat-message-list">
    <article
      v-for="(message, messageIndex) in messages"
      :key="message.id"
      :class="[
        'chat-message',
        `chat-message--${message.role}`,
        { 'is-error': message.tone === 'error' },
      ]"
    >
      <template v-for="(block, index) in message.blocks" :key="index">
        <div
          v-if="block.type === 'text' && block.text && message.role === 'assistant'"
          class="chat-message__markdown"
          v-html="renderMarkdown(block.text)"
        />
        <p v-else-if="block.type === 'text' && block.text" class="chat-message__text">
          {{ block.text }}
        </p>
        <ToolCallBlock
          v-else-if="block.type === 'tool' && block.tool"
          :tool="block.tool"
          :live="message.id === liveMessageId"
        />
        <ReasoningBlock
          v-else-if="block.type === 'reasoning' && block.reasoning"
          :reasoning="block.reasoning"
          :live="message.id === liveMessageId"
        />
        <AskUserBlock
          v-else-if="block.type === 'ask-user' && block.askUser"
          :ask-user="block.askUser"
          :live="message.id === liveMessageId"
          :active="isAskUserActive(block.askUser.id, block.askUser.state)"
          :processing="block.askUser.state === 'pending' && status !== 'idle'"
        />
        <figure v-else-if="block.type === 'image'" class="chat-message__image">
          <button
            v-if="block.src"
            type="button"
            class="chat-message__image-trigger"
            :aria-label="`放大预览 ${block.filename || '会话图片'}`"
            @click="previewImage = {
              src: block.src,
              alt: block.filename || '会话图片',
            }"
          >
            <img
              class="chat-message__thumb"
              :src="block.src"
              :alt="block.filename || '会话图片'"
            >
          </button>
          <div
            v-else
            class="chat-message__image-unavailable"
            role="img"
            :aria-label="block.filename ? `${block.filename} 已不可用` : '图片已不可用'"
          >
            图片已不可用
          </div>
          <figcaption v-if="block.filename">{{ block.filename }}</figcaption>
        </figure>
        <a
          v-else-if="block.type === 'file' && block.href"
          class="chat-message__file"
          :href="block.href"
          :download="block.filename || ''"
        >
          <AppIcon name="file" />
          <span>
            <strong>{{ block.filename || '附件' }}</strong>
            <small v-if="block.size != null">{{ formatAttachmentSize(block.size) }}</small>
          </span>
          <AppIcon class="chat-message__file-download" name="download" />
        </a>
        <div
          v-else-if="block.type === 'file'"
          class="chat-message__file is-unavailable"
          role="status"
        >
          <AppIcon name="file" />
          <span>
            <strong>{{ block.filename || '附件' }}</strong>
            <small>文件已不可用</small>
          </span>
        </div>
        <ul v-else-if="block.type === 'summary'" class="chat-message__summary">
          <li v-for="item in block.items" :key="item">
            <Done class="chat-message__icon" />
            {{ item }}
          </li>
        </ul>
      </template>
      <p
        v-if="isPending(message)"
        class="chat-message__pending"
        :role="message.progress ? undefined : 'status'"
        :aria-label="message.progress ? undefined : '正在回复'"
      >
        <SparkPending />
        <span v-if="message.progress">{{ message.progress }}</span>
      </p>
      <p v-if="message.stopped" class="chat-message__stopped">已停止</p>
      <div
        v-if="message.role === 'user' && message.deliveryError"
        class="chat-message__delivery-error"
        role="alert"
      >
        <span>发送失败：{{ message.deliveryError }}</span>
        <button
          v-if="canInteract && messageIndex === messages.length - 1 && messageText(message)"
          type="button"
          class="chat-message__action-link"
          @click="$emit('resend', messageText(message))"
        >
          重新发送
        </button>
      </div>
    </article>
    <article
      v-for="item in asapPrompts"
      :key="item.id"
      class="chat-message chat-message--user"
    >
      <p v-if="item.content" class="chat-message__text">
        {{ item.content }}
      </p>
      <template v-for="(block, index) in asapAttachmentBlocks(item)" :key="index">
        <figure v-if="block.type === 'image'" class="chat-message__image">
          <button
            v-if="block.src"
            type="button"
            class="chat-message__image-trigger"
            :aria-label="`放大预览 ${block.filename || '会话图片'}`"
            @click="previewImage = {
              src: block.src,
              alt: block.filename || '会话图片',
            }"
          >
            <img
              class="chat-message__thumb"
              :src="block.src"
              :alt="block.filename || '会话图片'"
            >
          </button>
          <div
            v-else
            class="chat-message__image-unavailable"
            role="img"
            :aria-label="block.filename ? `${block.filename} 已不可用` : '图片已不可用'"
          >
            图片已不可用
          </div>
          <figcaption v-if="block.filename">{{ block.filename }}</figcaption>
        </figure>
        <a
          v-else-if="block.type === 'file' && block.href"
          class="chat-message__file"
          :href="block.href"
          :download="block.filename || ''"
        >
          <AppIcon name="file" />
          <span>
            <strong>{{ block.filename || '附件' }}</strong>
            <small v-if="block.size != null">{{ formatAttachmentSize(block.size) }}</small>
          </span>
          <AppIcon class="chat-message__file-download" name="download" />
        </a>
        <div
          v-else-if="block.type === 'file'"
          class="chat-message__file is-unavailable"
          role="status"
        >
          <AppIcon name="file" />
          <span>
            <strong>{{ block.filename || '附件' }}</strong>
            <small>文件已不可用</small>
          </span>
        </div>
      </template>
    </article>
    <article
      v-if="awaitingFirstReply"
      class="chat-message chat-message--assistant"
    >
      <p
        class="chat-message__pending"
        :role="pendingText ? undefined : 'status'"
        :aria-label="pendingText ? undefined : '正在回复'"
      >
        <SparkPending />
        <span v-if="pendingText">{{ pendingText }}</span>
      </p>
    </article>
    <article
      v-if="showUnconfirmedNotice"
      class="chat-message chat-message--assistant chat-message--notice"
      role="status"
    >
      <p class="chat-message__notice-text">
        消息发送状态确认失败，消息可能未送达，建议重新检查状态，或重新发送。
      </p>
      <div v-if="canInteract" class="chat-message__notice-actions">
        <button
          type="button"
          class="chat-message__action-link"
          @click="$emit('recheck')"
        >
          重新检查
        </button>
        <button
          v-if="lastUserMessageText"
          type="button"
          class="chat-message__action-link"
          @click="$emit('resend', lastUserMessageText)"
        >
          重新发送
        </button>
      </div>
    </article>
    <ImageLightbox
      :open="Boolean(previewImage)"
      :src="previewImage?.src || ''"
      :alt="previewImage?.alt"
      @close="previewImage = null"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue';
import { Done } from 'bkui-vue/lib/icon';
import AppIcon from '@/components/AppIcon.vue';
import type { DeliveryHint, QueuedPrompt } from '@/http/types';
import { currentTurnAssistant, messageHasContent } from '@/services/agent/ag-ui';
import type { ProjectStatus } from '@/store/project';
import AskUserBlock from './AskUserBlock.vue';
import { formatAttachmentSize, isImageAttachmentMimeType } from './attachment';
import { toAttachmentBlock } from './message-attachment';
import ImageLightbox from './ImageLightbox.vue';
import SparkPending from './SparkPending.vue';
import ReasoningBlock from './ReasoningBlock.vue';
import ToolCallBlock from './ToolCallBlock.vue';
import { renderMarkdown } from './render-markdown';
import type { ChatAskUserState, ChatMessage } from './types';

const props = defineProps<{
  messages: ChatMessage[];
  /** 已触发立即引导、正在等待下一次模型调用接住的消息，先直接画在对话区末尾。 */
  asapPrompts?: QueuedPrompt[];
  status?: ProjectStatus;
  /** 当前仍由服务端挂起的 tool_call_id，用于给消息流中的历史摘要标记当前状态。 */
  pendingAskUserIds?: string[];
  deliveryHint?: DeliveryHint | null;
  /** 是否允许在消息提示上触发重查/重发（活跃会话且空闲时为真）。 */
  canInteract?: boolean;
}>();

defineEmits<{
  (e: 'recheck'): void;
  (e: 'resend', content: string): void;
}>();

const previewImage = ref<{ src: string; alt: string } | null>(null);
const pendingAskUserIdSet = computed(() => new Set(props.pendingAskUserIds || []));

const messageText = (message: ChatMessage | undefined) => (
  message?.blocks.find(block => block.type === 'text' && block.text)?.text?.trim() || ''
);

const lastMessage = computed(() => props.messages[props.messages.length - 1]);
const lastUserMessageText = computed(() => (
  lastMessage.value?.role === 'user' ? messageText(lastMessage.value) : ''
));

const isAskUserActive = (toolCallId: string, state: ChatAskUserState) => (
  state === 'pending'
  && pendingAskUserIdSet.value.has(toolCallId)
);

/**
 * 正在进行的那一轮的助手消息，空闲或这一轮还没有助手消息时为 null。
 *
 * 只有它里面的工具调用、思考才算「还在动」。更早的消息里停在 running 上的块是被打断的历史，
 * 永远等不到收尾事件，新开一轮时不能跟着又转起来。
 */
const liveMessageId = computed(() => (
  props.status === 'idle' ? null : currentTurnAssistant(props.messages)?.id ?? null
));

/**
 * 这一轮在跑，却还没有自己的助手消息。
 *
 * 本页发出的一轮会先摆好一条空的助手消息，不会走到这里；刷新页面或从别处切进来时，模型还没开口
 * 的那一轮在历史里只有用户那句话，得替它摆等待标记，否则只剩输入框上的「正在回复」。
 */
const hasAsapPrompts = computed(() => Boolean(props.asapPrompts?.length));

const asapAttachmentBlocks = (item: QueuedPrompt) => (
  (item.attachments ?? []).map(attachment => toAttachmentBlock({
    kind: isImageAttachmentMimeType(attachment.mime_type) ? 'image' : 'file',
    filename: attachment.filename,
    size: attachment.size,
    url: attachment.url,
  }))
);

const awaitingFirstReply = computed(() => (
  props.status !== 'idle' && (lastMessage.value?.role === 'user' || hasAsapPrompts.value)
));

const pendingText = computed(() => (
  props.deliveryHint === 'sending' ? '正在准备运行环境…' : ''
));

const showUnconfirmedNotice = computed(() => (
  props.status === 'idle'
  && props.deliveryHint === 'unconfirmed'
  && lastMessage.value?.role === 'user'
  && !lastMessage.value.deliveryError
));

/**
 * 助手消息末尾要不要挂「还在进行」的等待标记（有进度时后面跟着进度文字）。
 *
 * 一条空的助手消息是「已经发出去、还没等到第一个字」的样子，这时候必须有点动静，否则界面看着
 * 像没反应；已经有内容之后就只在有 STEP_STARTED 之类带来的进度时才挂。思考块算内容：它自己挂着
 * 状态点，下面不必再挂一颗。
 */
const isPending = (message: ChatMessage) => (
  !hasAsapPrompts.value
  && message.id === liveMessageId.value
  && (Boolean(message.progress) || !messageHasContent(message))
);
</script>

<style lang="postcss" scoped>
.chat-message-list {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 12px 16px 24px;
}

.chat-message {
  max-width: 92%;
  padding: 10px 14px;
  font-size: 14px;
  line-height: 1.65;
  border-radius: 14px;
}

.chat-message--user {
  align-self: flex-end;
  color: #1a2744;
  background: var(--accent-soft, #edf1ff);
  border-bottom-right-radius: 6px;
}

.chat-message--assistant {
  align-self: flex-start;
  color: var(--ink, #12141a);
  background: var(--surface, #fff);
  border-bottom-left-radius: 6px;
  box-shadow: 0 10px 24px rgba(18, 28, 48, 0.05);
}

.chat-message--assistant.is-error {
  color: #8a2b2b;
  background: #fff6f6;
  border-color: #f0d0d0;
}

.chat-message__text {
  margin: 0;
  white-space: pre-wrap;
  word-break: break-word;
}

.chat-message__markdown {
  word-break: break-word;
}

.chat-message__markdown :deep(> *:first-child) {
  margin-top: 0;
}

.chat-message__markdown :deep(> *:last-child) {
  margin-bottom: 0;
}

.chat-message__markdown :deep(p),
.chat-message__markdown :deep(ul),
.chat-message__markdown :deep(ol),
.chat-message__markdown :deep(pre),
.chat-message__markdown :deep(blockquote) {
  margin: 0 0 8px;
}

.chat-message__markdown :deep(h1),
.chat-message__markdown :deep(h2),
.chat-message__markdown :deep(h3),
.chat-message__markdown :deep(h4) {
  margin: 0 0 8px;
  color: inherit;
  font-size: 14px;
  font-weight: 600;
  line-height: 1.5;
}

.chat-message__markdown :deep(ul),
.chat-message__markdown :deep(ol) {
  padding-left: 18px;
}

.chat-message__markdown :deep(li + li) {
  margin-top: 4px;
}

.chat-message__markdown :deep(a) {
  color: var(--accent, #3d6dff);
  text-decoration: none;
}

.chat-message__markdown :deep(code) {
  padding: 1px 4px;
  color: #c41d7f;
  background: #f3f5f8;
  border-radius: 3px;
}

.chat-message__markdown :deep(pre) {
  padding: 8px 10px;
  overflow: auto;
  background: #f5f7fa;
  border-radius: 8px;
}

.chat-message__markdown :deep(pre code) {
  padding: 0;
  color: #1d2026;
  background: transparent;
}

.chat-message__markdown :deep(blockquote) {
  padding-left: 8px;
  color: #5a6270;
  border-left: 3px solid #e4e8ef;
}

.chat-message__pending {
  display: flex;
  align-items: center;
  gap: 8px;
  min-height: 18px;
  margin: 0;
  color: #7a8494;
  font-size: 13px;
  line-height: 1.6;
}

.chat-message__pending:not(:first-child) {
  margin-top: 8px;
}

.chat-message__stopped {
  margin: 0;
  color: #8b93a0;
  font-size: 12px;
  line-height: 1.6;
}

.chat-message__stopped:not(:first-child) {
  margin-top: 6px;
}

.chat-message__delivery-error {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 6px;
  padding-top: 6px;
  color: #a93232;
  font-size: 12px;
  line-height: 1.5;
  border-top: 1px solid rgba(169, 50, 50, 0.16);
}

.chat-message--notice {
  color: #6b5324;
  background: #fffaf0;
  border: 1px solid #f0dfb8;
  box-shadow: none;
}

.chat-message__notice-text {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
}

.chat-message__notice-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 8px;
}

.chat-message__action-link {
  padding: 0;
  color: var(--accent, #3d6dff);
  font-size: 12px;
  font-weight: 500;
  background: transparent;
  border: 0;
  cursor: pointer;
}

.chat-message__action-link:hover {
  text-decoration: underline;
}

.chat-message__image {
  max-width: 100%;
  margin: 8px 0 0;
}

.chat-message__image-trigger {
  display: block;
  max-width: 100%;
  padding: 0;
  overflow: hidden;
  background: transparent;
  border: 0;
  border-radius: 8px;
  cursor: zoom-in;
}

.chat-message__image-trigger:focus-visible {
  outline: 2px solid var(--accent-focus, #8ea2ff);
  outline-offset: 2px;
}

.chat-message__thumb {
  display: block;
  max-width: 100%;
  max-height: 160px;
  object-fit: cover;
  background: #f5f7fa;
  border: 1px solid #e4e8ef;
  border-radius: 8px;
  transition: filter 0.15s ease;
}

.chat-message__image-trigger:hover .chat-message__thumb {
  filter: brightness(0.94);
}

.chat-message__image-unavailable {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 160px;
  max-width: 100%;
  height: 96px;
  color: #8b93a0;
  font-size: 12px;
  background: #f5f7fa;
  border: 1px dashed #c9ced8;
  border-radius: 8px;
}

.chat-message__image figcaption {
  max-width: 240px;
  margin-top: 4px;
  overflow: hidden;
  color: #7a8494;
  font-size: 11px;
  line-height: 16px;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.chat-message__file {
  box-sizing: border-box;
  display: flex;
  align-items: center;
  gap: 10px;
  width: 260px;
  max-width: 100%;
  min-height: 52px;
  margin-top: 8px;
  padding: 8px 10px;
  color: inherit;
  text-decoration: none;
  background: rgba(255, 255, 255, 0.72);
  border: 1px solid #dfe5ee;
  border-radius: 8px;
}

.chat-message__file:hover {
  border-color: #a9baff;
}

.chat-message__file > :deep(.app-icon) {
  flex: 0 0 20px;
  width: 20px;
  height: 20px;
  color: var(--accent, #3d6dff);
  font-size: 20px;
}

.chat-message__file span {
  flex: 1;
  min-width: 0;
}

.chat-message__file strong,
.chat-message__file small {
  display: block;
}

.chat-message__file strong {
  overflow: hidden;
  font-size: 12px;
  font-weight: 500;
  line-height: 18px;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.chat-message__file small {
  color: #7a8494;
  font-size: 11px;
  line-height: 16px;
}

.chat-message__file > :deep(.chat-message__file-download) {
  flex-basis: 16px;
  width: 16px;
  height: 16px;
  margin-left: auto;
  color: #7a8494;
  font-size: 16px;
}

.chat-message__file.is-unavailable {
  color: #7a8494;
  background: #f5f7fa;
  border-style: dashed;
}

.chat-message__summary {
  margin: 4px 0 0;
  padding: 0;
}

.chat-message__summary li {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  margin-top: 6px;
}

.chat-message__icon {
  flex-shrink: 0;
  margin-top: 2px;
  color: #2f5bff;
  font-size: 14px;
}

@media (prefers-reduced-motion: reduce) {
  .chat-message__thumb {
    transition: none;
  }
}
</style>
