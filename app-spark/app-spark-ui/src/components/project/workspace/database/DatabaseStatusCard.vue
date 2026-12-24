<template>
  <section
    class="db-status-card"
    :class="`is-${kind}`"
    :role="kind === 'error' || kind === 'unavailable' ? 'alert' : 'status'"
  >
    <template v-if="kind === 'loading'">
      <span class="db-status-card__spinner" aria-hidden="true" />
      <p class="db-status-card__desc">正在获取数据库状态…</p>
    </template>

    <template v-else-if="kind === 'prod-not-provisioned'">
      <div class="db-switch-row" data-role="db-prod-toggle">
        <span
          v-bk-tooltips="'暂不支持单独关闭正式环境数据库'"
          class="db-switch-wrap"
        >
          <button
            type="button"
            role="switch"
            class="db-switch is-on"
            aria-checked="true"
            aria-label="正式环境数据库开关"
            disabled
          >
            <span class="db-switch__thumb" />
          </button>
        </span>
        <div class="db-switch__body">
          <span class="db-switch__text">已启用，将在下次发布时完成初始化</span>
          <span v-if="isPublishing" class="db-switch__publishing" role="status">
            <span class="db-status-card__spinner is-small" aria-hidden="true" />
            <span>发布进行中…</span>
          </span>
          <button
            v-else
            type="button"
            class="db-switch__link"
            @click.stop="$emit('publish-now')"
          >
            现在发布
          </button>
        </div>
      </div>
    </template>

    <template v-else>
      <span class="db-status-card__mark" aria-hidden="true">
        <AppIcon name="alert-triangle" />
      </span>
      <h3 class="db-status-card__title">
        {{ title || (kind === 'unavailable' ? '数据库信息暂不可用' : '获取数据库状态失败') }}
      </h3>
      <p class="db-status-card__desc">
        {{ description || '查询开发者中心失败或凭据不完整，请稍后重试。' }}
      </p>
      <button
        type="button"
        class="db-status-card__retry"
        :disabled="retrying"
        @click="$emit('retry')"
      >
        <AppIcon name="rotate-cw" />
        <span>{{ retrying ? '正在重试…' : '重试' }}</span>
      </button>
    </template>
  </section>
</template>

<script setup lang="ts">
import AppIcon from '@/components/AppIcon.vue';

withDefaults(defineProps<{
  kind: 'loading' | 'error' | 'unavailable' | 'prod-not-provisioned';
  title?: string;
  description?: string;
  retrying?: boolean;
  isPublishing?: boolean;
}>(), {
  title: '',
  description: '',
  retrying: false,
  isPublishing: false,
});

defineEmits<{
  (e: 'retry'): void;
  (e: 'publish-now'): void;
}>();
</script>

<style lang="postcss" scoped>
.db-status-card {
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  align-items: center;
  width: 100%;
  padding: 40px 28px;
  text-align: center;
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 14px;
  box-shadow: 0 1px 4px rgba(18, 28, 48, 0.03);
}

.db-status-card.is-prod-not-provisioned {
  align-items: stretch;
  padding: 24px 26px;
  text-align: left;
}

.db-status-card__spinner {
  display: inline-block;
  flex-shrink: 0;
  box-sizing: border-box;
  width: 28px;
  height: 28px;
  margin-bottom: 12px;
  color: var(--accent);
  border: 2.5px solid currentColor;
  border-right-color: transparent;
  border-radius: 50%;
  animation: db-status-spin 0.8s linear infinite;
}

.db-status-card__spinner.is-small {
  width: 14px;
  height: 14px;
  margin: 0;
  border-width: 2px;
}

.db-status-card__mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  margin-bottom: 14px;
  color: var(--warning);
  font-size: 20px;
  background: var(--warning-soft);
  border-radius: 12px;
}

.db-status-card.is-error .db-status-card__mark {
  color: var(--danger);
  background: var(--danger-soft);
}

.db-status-card__title {
  margin: 0;
  color: var(--ink);
  font-size: 16px;
  font-weight: 600;
}

.db-status-card__desc {
  max-width: 440px;
  margin: 8px 0 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
}

.db-status-card__retry {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: 34px;
  margin-top: 20px;
  padding: 0 16px;
  color: var(--ink);
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  background: #fff;
  border: 1px solid #d6dce6;
  border-radius: 8px;
  transition: background-color 120ms ease, border-color 120ms ease;
}

.db-status-card__retry:hover:not(:disabled) {
  background: var(--subtle-bg);
  border-color: #bfc7d6;
}

.db-status-card__retry:disabled {
  color: var(--faint);
  cursor: not-allowed;
  opacity: 0.65;
}

.db-status-card__retry:focus-visible {
  outline: 2px solid var(--accent-focus);
  outline-offset: 2px;
}

.db-switch-row {
  display: flex;
  align-items: center;
  gap: 14px;
}

.db-switch-wrap {
  display: inline-flex;
  flex-shrink: 0;
  cursor: not-allowed;
}

.db-switch-wrap > button {
  pointer-events: none;
}

.db-switch {
  position: relative;
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  box-sizing: border-box;
  width: 42px;
  height: 24px;
  padding: 2px;
  cursor: pointer;
  background: #cfd5e0;
  border: 0;
  border-radius: 999px;
  transition: background-color 160ms ease, opacity 120ms ease;
}

.db-switch.is-on {
  background: var(--accent);
}

.db-switch:disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

.db-switch__thumb {
  width: 20px;
  height: 20px;
  background: #fff;
  border-radius: 50%;
  box-shadow: 0 1px 3px rgba(16, 22, 34, 0.22);
  transition: transform 160ms cubic-bezier(0.2, 0.8, 0.2, 1);
}

.db-switch.is-on .db-switch__thumb {
  transform: translateX(18px);
}

.db-switch__body {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  min-height: 24px;
}

.db-switch__text {
  color: var(--ink);
  font-size: 14px;
  font-weight: 500;
}

.db-switch__link {
  padding: 0;
  color: var(--accent);
  font-size: 14px;
  font-weight: 500;
  cursor: pointer;
  background: transparent;
  border: 0;
  border-radius: 4px;
}

.db-switch__link:hover {
  color: var(--check);
  text-decoration: underline;
  text-underline-offset: 3px;
}

.db-switch__link:focus-visible {
  outline: 2px solid var(--accent-focus);
  outline-offset: 2px;
}

.db-switch__publishing {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  color: var(--muted);
  font-size: 13px;
}

@keyframes db-status-spin {
  to { transform: rotate(360deg); }
}

@media (prefers-reduced-motion: reduce) {
  .db-status-card__spinner {
    animation: none;
  }
}
</style>
