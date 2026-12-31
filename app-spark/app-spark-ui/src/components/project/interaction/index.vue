<template>
  <aside class="interaction-panel">
    <header class="interaction-panel__header">
      <div class="interaction-panel__title">
        <AppBreadcrumb />
      </div>
      <div class="interaction-panel__actions">
        <ConversationMenu :disabled="busy" :current-number="conversationNumber" />
      </div>
    </header>
    <div
      ref="scrollerRef"
      class="interaction-panel__body"
      :aria-busy="loadingEarlier"
      @scroll.passive="handleScroll"
      @wheel.passive="handleWheel"
    >
      <div
        v-if="hasEarlierHistory || loadingEarlier"
        class="interaction-panel__earlier"
      >
        <span
          v-if="loadingEarlier"
          class="interaction-panel__earlier-loading"
          role="status"
        >
          <span class="interaction-panel__earlier-spinner" aria-hidden="true" />
          <span>加载更早记录…</span>
        </span>
        <button
          v-else-if="loadEarlierFailed"
          type="button"
          class="interaction-panel__earlier-retry"
          @click="handleRetryLoadEarlier"
        >
          加载失败，点击重试
        </button>
        <button
          v-else
          type="button"
          class="interaction-panel__earlier-trigger"
          @click="handleManualLoadEarlier"
        >
          加载更早记录
        </button>
      </div>
      <ChatMessageList
        :messages="messages"
        :asap-prompts="asapPrompts"
        :status="status"
        :pending-ask-user-ids="pendingAskUserIds"
        :delivery-hint="deliveryHint"
        :can-interact="canInteractWithMessageActions"
        @recheck="handleRecheck"
        @resend="handleResend"
      />
    </div>
    <AskUserDock
      v-if="!viewingArchive"
      :pending-questions="pendingQuestions"
      :context-key="askUserContextKey"
      :busy="busy"
      @submit="handleAnswerQuestions"
    />
    <ChatComposer
      v-if="!viewingArchive"
      ref="composerRef"
      :disabled="composerDisabled"
      :enable-upload="true"
      :placeholder="composerPlaceholder"
      :running="running"
      :can-stop="canStop"
      @send="handleSend"
      @stop="handleStop"
    />
    <div v-else class="interaction-panel__archived" role="status">
      <AppIcon name="archive" />
      <p>
        <strong>已归档会话仅支持查看</strong>
        <span>会话 #{{ conversationNumber }}，不能继续发送消息</span>
      </p>
      <button
        v-if="canReturnToLive"
        type="button"
        :disabled="busy"
        @click="handleReturn"
      >
        返回当前会话
      </button>
    </div>
  </aside>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue';
import { storeToRefs } from 'pinia';
import Message from '@/common/message';
import AppIcon from '@/components/AppIcon.vue';
import AppBreadcrumb from '@/components/project/header/AppBreadcrumb.vue';
import { PromptPriority, type AskUserResponseInput } from '@/http/types';
import { useModelCatalogStore } from '@/store/model-catalog';
import AskUserDock from './AskUserDock.vue';
import ChatComposer from './ChatComposer.vue';
import ChatMessageList from './ChatMessageList.vue';
import ConversationMenu from './ConversationMenu.vue';
import { useProjectStore } from '@/store/project';

const projectStore = useProjectStore();
const modelCatalogStore = useModelCatalogStore();
const {
  projectId,
  messages,
  queuedPrompts,
  status,
  busy,
  conversationNumber,
  isLive,
  deliveryHint,
  pendingQuestions,
  hasPendingQuestions,
  loadingEarlier,
  hasEarlierHistory,
  entering,
  viewingArchive,
  canReturnToLive,
  canStop,
  canPrompt,
  stopping,
  changingPrompt,
} = storeToRefs(projectStore);
const scrollerRef = ref<HTMLElement>();
const composerRef = ref<InstanceType<typeof ChatComposer>>();
const asapPrompts = computed(() => (
  queuedPrompts.value.filter(item => item.priority === PromptPriority.ASAP)
));
const pinnedToBottom = ref(true);
const loadEarlierFailed = ref(false);
/** 距顶部小于该阈值且正在向上滚动时预加载更早历史，减少撞顶停顿。 */
const LOAD_TOP_THRESHOLD_PX = 160;
/** 正在把新接上的历史钉回原视口位置，期间禁止自动贴底与重复触发加载。 */
let restoringScroll = false;
/** 上一次观测到的 scrollTop，用于区分向上翻与向下滚 / 初始贴底。 */
let lastScrollTop = 0;
/** 每次切换项目或会话递增，过滤过期历史请求的失败回调与滚动补偿。 */
let loadEarlierToken = 0;
/** 本次会话中尚未解码完的历史附件图片监听清理函数，切换会话或卸载时统一释放。 */
const pendingImageCleanups = new Set<() => void>();

const clearPendingImageCleanups = () => {
  for (const cleanup of pendingImageCleanups) cleanup();
  pendingImageCleanups.clear();
};

onBeforeUnmount(clearPendingImageCleanups);
const pendingAskUserIds = computed(() => pendingQuestions.value.map(item => item.tool_call_id));
const askUserContextKey = computed(() => `${projectId.value}:${conversationNumber.value ?? ''}`);

const running = computed(() => status.value !== 'idle' || changingPrompt.value);
const composerDisabled = computed(() => (
  entering.value || (!running.value && busy.value) || !isLive.value || !conversationNumber.value
));

const canInteractWithMessageActions = computed(() => (
  !busy.value && !composerDisabled.value && !viewingArchive.value
));

const composerPlaceholder = computed(() => {
  if (stopping.value) return '正在停止…';
  if (running.value) return (canPrompt.value || changingPrompt.value) ? '继续输入…' : '正在准备…';
  if (hasPendingQuestions.value) return '可在上方卡片确认细节，或直接输入新消息继续';
  return undefined;
});

const distanceFromBottom = (el: HTMLElement) => (
  el.scrollHeight - el.scrollTop - el.clientHeight
);

const handleScroll = () => {
  const el = scrollerRef.value;
  if (!el) return;
  const currentTop = el.scrollTop;
  const scrollingUp = currentTop < lastScrollTop;
  lastScrollTop = currentTop;

  if (restoringScroll) return;
  pinnedToBottom.value = distanceFromBottom(el) < 48;

  if (
    scrollingUp
    && currentTop <= LOAD_TOP_THRESHOLD_PX
    && !loadEarlierFailed.value
  ) {
    void maybeLoadEarlier();
  }
};

/** 列表不足一屏（无法产生 scroll 事件）或已贴顶时，往上滑手势触发加载更早历史。 */
const handleWheel = (event: WheelEvent) => {
  if (event.deltaY >= 0 || restoringScroll || loadEarlierFailed.value) return;
  const el = scrollerRef.value;
  if (!el || el.scrollTop > 0) return;
  void maybeLoadEarlier();
};

watch([projectId, conversationNumber], () => {
  loadEarlierToken += 1;
  clearPendingImageCleanups();
  pinnedToBottom.value = true;
  loadEarlierFailed.value = false;
  restoringScroll = false;
  lastScrollTop = 0;
});

// 自己刚发的消息总要看得到：哪怕之前翻到了上面，发送也把视口拉回底部，之后照常跟着新内容走。
const handleSend: typeof projectStore.sendMessage = (...args) => {
  pinnedToBottom.value = true;
  return projectStore.sendMessage(...args);
};

const handleRecheck = async () => {
  try {
    await projectStore.recheckConversation();
  } catch (error) {
    Message({
      theme: 'error',
      message: error instanceof Error ? error.message : '重新检查状态失败',
    });
  }
};

const handleResend = (content: string) => {
  if (!content || composerDisabled.value) return;
  composerRef.value?.fillDraft(content);
};

const handleAnswerQuestions = (responses: AskUserResponseInput[]) => {
  pinnedToBottom.value = true;
  void projectStore.answerQuestions(responses, modelCatalogStore.requestModelId);
};

const handleStop = () => {
  void projectStore.stopRun();
};

watch([messages, asapPrompts], async () => {
  if (restoringScroll) return;
  await nextTick();
  if (restoringScroll) return;
  if (pinnedToBottom.value && scrollerRef.value) {
    scrollerRef.value.scrollTop = scrollerRef.value.scrollHeight;
    lastScrollTop = scrollerRef.value.scrollTop;
  }
}, { deep: true });

const handleReturn = async () => {
  if (busy.value) return;
  try {
    await projectStore.returnToLiveConversation();
  } catch (error) {
    Message({
      theme: 'error',
      message: error instanceof Error ? error.message : '返回当前会话失败',
    });
  }
};

/** 找到当前视口里第一条可见的消息及其相对滚动容器顶部的位置，用作 prepend 前后的视觉锚点。 */
const findVisibleAnchor = (el: HTMLElement): { node: HTMLElement; top: number } | null => {
  const scrollerTop = el.getBoundingClientRect().top;
  const items = el.querySelectorAll<HTMLElement>('.chat-message');
  for (let i = 0; i < items.length; i++) {
    const rect = items[i].getBoundingClientRect();
    if (rect.bottom > scrollerTop) {
      return { node: items[i], top: rect.top - scrollerTop };
    }
  }
  return null;
};

/**
 * 为本次新接上的尚未解码历史图片挂载一次性补偿：图片在 `nextTick` 之后才加载完成且位于当前
 * 视口上方时，按其高度增量补齐 `scrollTop`，避免把用户正在阅读的位置往下推走。
 */
const trackPrependedImages = (
  el: HTMLElement,
  existingImages: Set<HTMLImageElement>,
  token: number,
) => {
  const images = el.querySelectorAll<HTMLImageElement>('.chat-message__thumb');
  for (let i = 0; i < images.length; i++) {
    const img = images[i];
    if (existingImages.has(img) || img.complete) continue;

    const beforeHeight = img.getBoundingClientRect().height;
    const cleanup = () => {
      img.removeEventListener('load', handleLoad);
      img.removeEventListener('error', handleError);
      pendingImageCleanups.delete(cleanup);
    };
    const handleLoad = () => {
      cleanup();
      if (
        token !== loadEarlierToken
        || !el.isConnected
        || !img.isConnected
        || restoringScroll
        || pinnedToBottom.value
      ) {
        return;
      }
      const imgRect = img.getBoundingClientRect();
      const delta = imgRect.height - beforeHeight;
      if (delta >= 0.5 && imgRect.top < el.getBoundingClientRect().top) {
        el.scrollTop += delta;
        lastScrollTop = el.scrollTop;
      }
    };
    const handleError = () => {
      cleanup();
    };

    img.addEventListener('load', handleLoad);
    img.addEventListener('error', handleError);
    pendingImageCleanups.add(cleanup);
  }
};

/**
 * 往前接一页历史，并把视口钉在用户此刻正在看的那一条上。
 *
 * 关键点：
 * 1. 容器关闭浏览器原生 `overflow-anchor`，避免浏览器与手动补偿叠加造成二次跳动；
 * 2. 锚点在网络请求完成后、`messages.unshift` 执行前的同一微任务里采集，确保请求耗时期间
 *    用户的惯性滚动不会被回拉；
 * 3. `await nextTick()` 在 DOM patch 完成后、浏览器绘制本帧之前同步补齐 `scrollTop`，
 *    新旧内容与滚动位置在同一帧合批提交，视觉上无闪烁、无跳动；
 * 4. 通过 `loadEarlierToken` 绑定当前项目/会话，切换会话后过期请求的失败或完成不会污染新会话。
 */
const maybeLoadEarlier = async () => {
  if (!hasEarlierHistory.value || loadingEarlier.value || entering.value || restoringScroll) return;
  const el = scrollerRef.value;
  if (!el) return;

  const token = loadEarlierToken;
  loadEarlierFailed.value = false;
  const snapshot: {
    anchor: { node: HTMLElement; top: number } | null;
    scrollHeight: number;
    scrollTop: number;
    wasPinnedToBottom: boolean;
    existingImages: Set<HTMLImageElement>;
  } = {
    anchor: null,
    scrollHeight: 0,
    scrollTop: 0,
    wasPinnedToBottom: false,
    existingImages: new Set(),
  };

  try {
    await projectStore.loadEarlierHistory(() => {
      if (token !== loadEarlierToken) return;
      restoringScroll = true;
      snapshot.wasPinnedToBottom = pinnedToBottom.value;
      pinnedToBottom.value = false;
      snapshot.anchor = findVisibleAnchor(el);
      snapshot.scrollHeight = el.scrollHeight;
      snapshot.scrollTop = el.scrollTop;
      snapshot.existingImages = new Set(
        el.querySelectorAll<HTMLImageElement>('.chat-message__thumb'),
      );
    });

    if (token !== loadEarlierToken || !restoringScroll) return;

    await nextTick();
    if (token !== loadEarlierToken) return;

    if (el.isConnected) {
      if (snapshot.anchor?.node.isConnected) {
        const newTop = (
          snapshot.anchor.node.getBoundingClientRect().top
          - el.getBoundingClientRect().top
        );
        const delta = newTop - snapshot.anchor.top;
        if (Math.abs(delta) >= 0.5) {
          el.scrollTop += delta;
        }
      } else {
        const heightDelta = el.scrollHeight - snapshot.scrollHeight;
        if (Math.abs(heightDelta) >= 0.5) {
          el.scrollTop = snapshot.scrollTop + heightDelta;
        }
      }
      lastScrollTop = el.scrollTop;
      pinnedToBottom.value = snapshot.wasPinnedToBottom && distanceFromBottom(el) < 48;
      trackPrependedImages(el, snapshot.existingImages, token);
    }
  } catch (error) {
    // 失败的提示由 http 层的全局拦截器给（见 `http/fetch/error-interceptor`），这里只在请求仍属于
    // 当前会话时记录失败态，防止切会话后旧失败锁住新会话，也不挪动用户当前的滚动位置。
    if (token === loadEarlierToken) {
      loadEarlierFailed.value = true;
    }
    console.error('[project] 历史加载失败', error);
  } finally {
    if (token === loadEarlierToken) {
      restoringScroll = false;
    }
  }
};

const handleRetryLoadEarlier = () => {
  loadEarlierFailed.value = false;
  void maybeLoadEarlier();
};

const handleManualLoadEarlier = () => {
  void maybeLoadEarlier();
};
</script>

<style lang="postcss" scoped>
.interaction-panel {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  min-width: 0;
  overflow-x: clip;
  background: #fff;
}

.interaction-panel__header {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: space-between;
  height: var(--rail-h, 56px);
  padding: 0 8px;
  background: #fff;
  border-bottom: 1px solid var(--line, #e4e9f1);
}

.interaction-panel__title {
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
  overflow: hidden;
}

.interaction-panel__actions {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  gap: 2px;
}

.interaction-panel__body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  overflow-anchor: none;
  overscroll-behavior-y: contain;
}

.interaction-panel__body::-webkit-scrollbar {
  width: 6px;
  height: 6px;
  -webkit-appearance: none;
  background: transparent;
}

.interaction-panel__body::-webkit-scrollbar-thumb,
.interaction-panel__body::-webkit-scrollbar-thumb:hover,
.interaction-panel__body::-webkit-scrollbar-thumb:active {
  background-color: #c4c6cc;
  background-clip: padding-box;
  border: 1px solid transparent;
  border-radius: 999px;
}

.interaction-panel__body::-webkit-scrollbar-track,
.interaction-panel__body::-webkit-scrollbar-track:hover,
.interaction-panel__body::-webkit-scrollbar-corner {
  background: transparent;
}

.interaction-panel__earlier {
  display: flex;
  align-items: center;
  justify-content: center;
  height: 36px;
}

.interaction-panel__earlier-loading {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: #8b93a0;
  font-size: 12px;
  animation: earlier-fade-in 0.15s ease 0.12s both;
}

.interaction-panel__earlier-spinner {
  width: 12px;
  height: 12px;
  border: 1.5px solid #c4cad4;
  border-right-color: transparent;
  border-radius: 50%;
  animation: earlier-spin 0.8s linear infinite;
}

.interaction-panel__earlier-retry,
.interaction-panel__earlier-trigger {
  padding: 2px 8px;
  font-size: 12px;
  background: transparent;
  border: 0;
  border-radius: 4px;
  cursor: pointer;
}

.interaction-panel__earlier-retry {
  color: var(--accent, #3d6dff);
}

.interaction-panel__earlier-retry:hover {
  background: rgba(61, 109, 255, 0.08);
}

.interaction-panel__earlier-trigger {
  color: #8b93a0;
  transition: color 0.15s ease, background-color 0.15s ease;
}

.interaction-panel__earlier-trigger:hover {
  color: var(--accent, #3d6dff);
  background: rgba(61, 109, 255, 0.08);
}

.interaction-panel__earlier-retry:focus-visible,
.interaction-panel__earlier-trigger:focus-visible {
  outline: 2px solid var(--accent-focus, #8ea2ff);
  outline-offset: 2px;
}

@media (prefers-reduced-motion: reduce) {
  .interaction-panel__earlier-loading {
    animation: none;
  }

  .interaction-panel__earlier-spinner {
    animation: none;
    border-right-color: #c4cad4;
  }
}

@keyframes earlier-fade-in {
  from {
    opacity: 0;
  }

  to {
    opacity: 1;
  }
}

@keyframes earlier-spin {
  to {
    transform: rotate(360deg);
  }
}

.interaction-panel__archived {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  gap: 10px;
  min-height: 88px;
  margin: 12px 16px 16px;
  padding: 14px 16px;
  background: var(--subtle-bg);
  border: 1px dashed #d5dae3;
  border-radius: 16px;
}

.interaction-panel__archived :deep(.app-icon) {
  flex: 0 0 18px;
  width: 18px;
  height: 18px;
  color: var(--faint);
  font-size: 18px;
}

.interaction-panel__archived p {
  flex: 1;
  min-width: 0;
  margin: 0;
  line-height: 1.45;
}

.interaction-panel__archived strong,
.interaction-panel__archived span {
  display: block;
}

.interaction-panel__archived strong {
  color: var(--ink);
  font-size: 13px;
}

.interaction-panel__archived span {
  color: var(--faint);
  font-size: 12px;
}

.interaction-panel__archived button {
  flex-shrink: 0;
  padding: 0;
  color: var(--accent);
  font-size: 13px;
  background: transparent;
  border: 0;
  cursor: pointer;
}

.interaction-panel__archived button:disabled {
  color: var(--faint);
  cursor: not-allowed;
}
</style>
