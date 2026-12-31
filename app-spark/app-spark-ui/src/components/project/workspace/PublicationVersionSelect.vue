<template>
  <div ref="rootRef" class="version-select">
    <div v-if="loading && !versions.length" class="version-select__loading" role="status">
      <span class="version-select__spinner" aria-hidden="true" />
      <span>正在获取版本列表…</span>
    </div>

    <div v-else-if="error && !versions.length" class="version-select__error" role="alert">
      <span class="version-select__error-text">{{ error }}</span>
      <button
        type="button"
        class="version-select__retry"
        :disabled="loading"
        @click="$emit('retry')"
      >
        {{ loading ? '重试中…' : '重试' }}
      </button>
    </div>

    <p v-else-if="!versions.length" class="version-select__empty">
      暂无可用版本，先在左侧对话里开发一些功能吧。
    </p>

    <template v-else>
      <div class="version-select__control">
        <button
          type="button"
          class="version-select__trigger"
          :class="{ 'is-open': open }"
          :disabled="disabled"
          aria-haspopup="listbox"
          :aria-expanded="open"
          aria-label="选择发布版本"
          @click="toggle"
        >
          <span class="version-select__trigger-main">
            <span
              class="version-select__id"
              :title="selected?.version_id || ''"
            >
              {{ selected?.version_id || '请选择版本' }}
            </span>
            <span v-if="selected?.is_online" class="version-select__badge is-online">线上</span>
            <span v-if="selected?.is_latest" class="version-select__badge is-latest">最新</span>
          </span>
          <AppIcon name="chevron-down" class="version-select__arrow" />
        </button>

        <div
          v-if="open"
          class="version-select__menu"
          role="listbox"
          aria-label="可发布版本列表"
        >
          <button
            v-for="item in versions"
            :key="item.version_id"
            type="button"
            role="option"
            class="version-select__option"
            :class="{ 'is-selected': item.version_id === modelValue }"
            :aria-selected="item.version_id === modelValue"
            @click="pick(item.version_id)"
          >
            <div class="version-select__option-top">
              <span class="version-select__option-id" :title="item.version_id">
                {{ item.version_id }}
              </span>
              <span class="version-select__option-tags">
                <span v-if="item.is_online" class="version-select__badge is-online">线上</span>
                <span v-if="item.is_latest" class="version-select__badge is-latest">最新</span>
                <AppIcon
                  v-if="item.version_id === modelValue"
                  name="check"
                  class="version-select__check"
                />
              </span>
            </div>
            <div class="version-select__option-meta">
              <span :title="formatFullTime(item.saved_at)">{{ formatShortTime(item.saved_at) }}</span>
              <span aria-hidden="true">·</span>
              <span>会话 #{{ item.conversation_number }}</span>
            </div>
            <p
              class="version-select__option-summary"
              :class="{ 'is-muted': summaryOf(item).muted }"
              :title="summaryOf(item).text"
            >
              {{ summaryOf(item).text }}
            </p>
          </button>
        </div>
      </div>

      <div v-if="selected" class="version-select__preview">
        <span class="version-select__preview-meta">
          <span :title="formatFullTime(selected.saved_at)">{{ formatShortTime(selected.saved_at) }}</span>
          <span aria-hidden="true">·</span>
          <span>会话 #{{ selected.conversation_number }}</span>
        </span>
        <span
          class="version-select__preview-summary"
          :class="{ 'is-muted': summaryOf(selected).muted }"
          :title="summaryOf(selected).text"
        >
          {{ summaryOf(selected).text }}
        </span>
      </div>

      <div v-if="error" class="version-select__refresh-error" role="alert">
        <span>版本列表刷新失败：{{ error }}</span>
        <button
          type="button"
          class="version-select__retry"
          :disabled="loading"
          @click="$emit('retry')"
        >
          {{ loading ? '重试中…' : '重试' }}
        </button>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue';
import { formatVersionSummary } from '@/common/publication';
import { timeFormatter } from '@/common/util';
import AppIcon from '@/components/AppIcon.vue';
import type { ProjectVersionResponse } from '@/http/types';

const props = withDefaults(defineProps<{
  versions: ProjectVersionResponse[];
  modelValue: string;
  loading?: boolean;
  error?: string;
  disabled?: boolean;
}>(), {
  loading: false,
  error: '',
  disabled: false,
});

const emit = defineEmits<{
  (e: 'update:modelValue', versionId: string): void;
  (e: 'retry'): void;
}>();

const rootRef = ref<HTMLElement | null>(null);
const open = ref(false);

const selected = computed(
  () => props.versions.find(item => item.version_id === props.modelValue) ?? null,
);

const summaryOf = (item: ProjectVersionResponse) => formatVersionSummary(item);
const formatShortTime = (value: string) => timeFormatter(value, 'MM-DD HH:mm');
const formatFullTime = (value: string) => timeFormatter(value, 'YYYY-MM-DD HH:mm:ss');

const close = () => {
  open.value = false;
};

const toggle = () => {
  if (props.disabled) return;
  open.value = !open.value;
};

const pick = (versionId: string) => {
  emit('update:modelValue', versionId);
  close();
};

const handleDocumentMousedown = (event: MouseEvent) => {
  if (!open.value) return;
  const target = event.target as Node | null;
  if (target && rootRef.value?.contains(target)) return;
  close();
};

const handleDocumentKeydown = (event: KeyboardEvent) => {
  if (open.value && event.key === 'Escape') {
    event.stopPropagation();
    close();
  }
};

watch(open, (isOpen) => {
  if (isOpen) {
    document.addEventListener('mousedown', handleDocumentMousedown);
    document.addEventListener('keydown', handleDocumentKeydown);
  } else {
    document.removeEventListener('mousedown', handleDocumentMousedown);
    document.removeEventListener('keydown', handleDocumentKeydown);
  }
});

watch(() => props.disabled, (isDisabled) => {
  if (isDisabled) close();
});

onScopeDispose(() => {
  document.removeEventListener('mousedown', handleDocumentMousedown);
  document.removeEventListener('keydown', handleDocumentKeydown);
});
</script>

<style lang="postcss" scoped>
.version-select {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.version-select__control {
  position: relative;
}

.version-select__loading,
.version-select__error,
.version-select__empty {
  box-sizing: border-box;
  margin: 0;
  padding: 9px 12px;
  font-size: 12px;
  line-height: 1.5;
  border-radius: 8px;
}

.version-select__loading {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--muted);
  background: #f7f8fa;
  border: 1px solid var(--line);
}

.version-select__spinner {
  display: inline-block;
  flex-shrink: 0;
  box-sizing: border-box;
  width: 12px;
  height: 12px;
  color: var(--accent);
  border: 2px solid currentColor;
  border-right-color: transparent;
  border-radius: 50%;
  animation: version-spin 0.8s linear infinite;
}

.version-select__error,
.version-select__refresh-error {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  color: #8a2b2b;
  font-size: 12px;
  line-height: 1.4;
  background: var(--danger-soft);
  border-radius: 8px;
}

.version-select__refresh-error {
  padding: 6px 10px;
}

.version-select__error-text {
  min-width: 0;
  word-break: break-word;
}

.version-select__retry {
  flex-shrink: 0;
  padding: 2px 8px;
  color: var(--accent);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  background: #fff;
  border: 1px solid #d7dfef;
  border-radius: 6px;
}

.version-select__retry:hover:not(:disabled) {
  background: var(--accent-soft);
}

.version-select__retry:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.version-select__empty {
  color: var(--faint);
  background: var(--subtle-bg);
}

.version-select__trigger {
  box-sizing: border-box;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  min-height: 36px;
  padding: 0 10px 0 12px;
  color: var(--ink);
  font-size: 13px;
  text-align: left;
  cursor: pointer;
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 8px;
  transition: border-color 120ms ease, box-shadow 120ms ease, background-color 120ms ease;
}

.version-select__trigger:hover:not(:disabled) {
  border-color: #c2cad6;
}

.version-select__trigger.is-open {
  border-color: var(--accent);
  box-shadow: 0 0 0 2px rgba(61, 109, 255, 0.14);
}

.version-select__trigger:disabled {
  color: var(--muted);
  cursor: not-allowed;
  background: #f7f8fa;
}

.version-select__trigger-main {
  display: flex;
  flex: 1;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.version-select__id,
.version-select__option-id {
  min-width: 0;
  overflow: hidden;
  font-family: var(--font-mono);
  font-size: 12px;
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.version-select__arrow {
  flex-shrink: 0;
  color: var(--faint);
  font-size: 14px;
  transition: transform 140ms ease;
}

.version-select__trigger.is-open .version-select__arrow {
  transform: rotate(180deg);
}

.version-select__badge {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  height: 18px;
  padding: 0 6px;
  font-size: 11px;
  font-weight: 500;
  line-height: 1;
  border-radius: 4px;
}

.version-select__badge.is-online {
  color: #146c43;
  background: #e4faf0;
}

.version-select__badge.is-latest {
  color: var(--accent);
  background: var(--accent-soft);
}

.version-select__menu {
  position: absolute;
  top: calc(100% + 4px);
  right: 0;
  left: 0;
  z-index: 20;
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 256px;
  padding: 4px;
  overflow-y: auto;
  background: #fff;
  border: 1px solid #dcdfe6;
  border-radius: 10px;
  box-shadow: 0 10px 28px rgba(16, 22, 34, 0.14);
}

.version-select__option {
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  gap: 3px;
  width: 100%;
  padding: 8px 10px;
  color: var(--ink);
  text-align: left;
  cursor: pointer;
  background: transparent;
  border: 0;
  border-radius: 7px;
  transition: background-color 110ms ease;
}

.version-select__option:hover {
  background: #f5f7fb;
}

.version-select__option.is-selected {
  background: var(--accent-soft);
}

.version-select__option-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  min-width: 0;
}

.version-select__option-tags {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  gap: 4px;
}

.version-select__check {
  color: var(--accent);
  font-size: 13px;
}

.version-select__option-meta {
  display: flex;
  align-items: center;
  gap: 5px;
  color: var(--faint);
  font-size: 11px;
  line-height: 1.4;
}

.version-select__option-summary {
  margin: 0;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.45;
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  word-break: break-word;
}

.version-select__option-summary.is-muted,
.version-select__preview-summary.is-muted {
  color: var(--faint);
}

.version-select__preview {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 0 2px;
  font-size: 12px;
  line-height: 1.45;
}

.version-select__preview-meta {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--faint);
  font-size: 11px;
}

.version-select__preview-summary {
  overflow: hidden;
  color: var(--muted);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.version-select__trigger:focus-visible,
.version-select__option:focus-visible,
.version-select__retry:focus-visible {
  outline: 2px solid var(--accent-focus);
  outline-offset: 2px;
}

@keyframes version-spin {
  to { transform: rotate(360deg); }
}

@media (prefers-reduced-motion: reduce) {
  .version-select__spinner {
    animation: none;
  }
}
</style>
