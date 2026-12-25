<template>
  <section class="db-card db-card--actions" data-role="db-quick-actions">
    <template v-if="env === 'prod'">
      <header class="db-card__head">
        <h3 class="db-card__title">快捷操作</h3>
      </header>
      <div class="db-actions__empty">暂不支持</div>
    </template>

    <template v-else>
      <header class="db-card__head">
        <h3 class="db-card__title">快捷操作</h3>
        <p class="db-card__desc">通过对话快捷完成数据库操作</p>
      </header>

      <div class="db-quick-list">
        <span
          v-bk-tooltips="{
            content: chatDisabledReason,
            disabled: !chatDisabledReason,
          }"
          class="db-btn-wrap"
          :class="{ 'is-disabled': Boolean(chatDisabledReason) }"
        >
          <button
            type="button"
            class="db-quick-btn"
            :class="{ 'is-open': confirmClear }"
            :disabled="Boolean(chatDisabledReason)"
            @click="confirmClear = !confirmClear"
          >
            <AppIcon name="message-circle" />
            <span>清空数据</span>
          </button>
        </span>

        <div
          v-if="confirmClear && !chatDisabledReason"
          class="db-confirm"
          role="alertdialog"
          aria-label="确认清空预览环境数据库中的所有数据"
        >
          <p class="db-confirm__text">
            确认清空预览环境数据库中的所有数据？该操作无法恢复。
          </p>
          <div class="db-confirm__actions">
            <button
              type="button"
              class="db-confirm__cancel"
              @click="confirmClear = false"
            >
              取消
            </button>
            <button
              type="button"
              class="db-confirm__danger"
              @click="handleConfirmClear"
            >
              确认清空
            </button>
          </div>
        </div>

        <span
          v-bk-tooltips="{
            content: chatDisabledReason,
            disabled: !chatDisabledReason,
          }"
          class="db-btn-wrap"
          :class="{ 'is-disabled': Boolean(chatDisabledReason) }"
        >
          <button
            type="button"
            class="db-quick-btn"
            :disabled="Boolean(chatDisabledReason)"
            @click="handleReportMigration"
          >
            <AppIcon name="message-circle" />
            <span>报告 migration 状态</span>
          </button>
        </span>
      </div>
    </template>
  </section>
</template>

<script setup lang="ts">
import { ref, watch } from 'vue';
import type { MysqlEnv } from '@/common/mysql-addon';
import AppIcon from '@/components/AppIcon.vue';

const props = withDefaults(defineProps<{
  env: MysqlEnv;
  chatDisabledReason?: string;
}>(), {
  chatDisabledReason: '',
});

const emit = defineEmits<{
  (e: 'clear-data'): void;
  (e: 'report-migration'): void;
}>();

const confirmClear = ref(false);

watch(() => [props.env, props.chatDisabledReason], () => {
  confirmClear.value = false;
});

const handleConfirmClear = () => {
  confirmClear.value = false;
  emit('clear-data');
};

const handleReportMigration = () => {
  confirmClear.value = false;
  emit('report-migration');
};
</script>

<style lang="postcss" scoped>
.db-card {
  display: flex;
  flex-direction: column;
  padding: 20px 22px 22px;
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 14px;
  box-shadow: 0 1px 4px rgba(18, 28, 48, 0.03);
}

.db-card__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding-bottom: 14px;
  border-bottom: 1px solid #f0f3f7;
}

.db-card__title {
  margin: 0;
  color: var(--ink);
  font-size: 15px;
  font-weight: 600;
}

.db-card__desc {
  flex-basis: 100%;
  margin: 2px 0 0;
  color: var(--faint);
  font-size: 12px;
}

.db-quick-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin-top: 16px;
}

.db-btn-wrap {
  display: inline-flex;
  width: 100%;
}

.db-btn-wrap.is-disabled {
  cursor: not-allowed;
}

.db-btn-wrap.is-disabled > button {
  pointer-events: none;
}

.db-quick-btn {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  height: 40px;
  padding: 0 14px;
  color: var(--ink);
  font-size: 13px;
  font-weight: 500;
  text-align: left;
  cursor: pointer;
  background: #fafbfd;
  border: 1px solid var(--line);
  border-radius: 10px;
  transition: background-color 120ms ease, border-color 120ms ease, color 120ms ease;
}

.db-quick-btn :deep(.app-icon) {
  color: var(--muted);
  font-size: 16px;
  transition: color 120ms ease;
}

.db-quick-btn:hover:not(:disabled),
.db-quick-btn.is-open {
  color: var(--accent);
  background: var(--accent-soft);
  border-color: #c8d6ff;
}

.db-quick-btn:hover:not(:disabled) :deep(.app-icon),
.db-quick-btn.is-open :deep(.app-icon) {
  color: var(--accent);
}

.db-quick-btn:disabled {
  color: var(--faint);
  opacity: 0.6;
  cursor: not-allowed;
}

.db-quick-btn:focus-visible {
  outline: 2px solid var(--accent-focus);
  outline-offset: 2px;
}

.db-confirm {
  padding: 12px 14px;
  background: #fff8f8;
  border: 1px solid #f7d4d6;
  border-radius: 10px;
}

.db-confirm__text {
  margin: 0;
  color: #7c2429;
  font-size: 12px;
  line-height: 1.55;
}

.db-confirm__actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 10px;
}

.db-confirm__cancel,
.db-confirm__danger {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 28px;
  padding: 0 12px;
  font-size: 12px;
  font-weight: 500;
  border: 0;
  border-radius: 6px;
  cursor: pointer;
  transition: background-color 120ms ease;
}

.db-confirm__cancel {
  color: var(--ink);
  background: #f3f4f7;
}

.db-confirm__cancel:hover {
  background: #e8eaef;
}

.db-confirm__danger {
  color: #fff;
  background: var(--danger);
}

.db-confirm__danger:hover {
  background: var(--danger-hover);
}

.db-confirm__cancel:focus-visible,
.db-confirm__danger:focus-visible {
  outline: 2px solid var(--accent-focus);
  outline-offset: 2px;
}

.db-actions__empty {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 112px;
  margin-top: 14px;
  color: var(--faint);
  font-size: 13px;
  background: #fafbfd;
  border: 1px dashed var(--line);
  border-radius: 10px;
}
</style>
