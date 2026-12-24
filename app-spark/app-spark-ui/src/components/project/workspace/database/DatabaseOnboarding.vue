<template>
  <div
    class="db-hero"
    :class="{ 'db-hero--embedded': compact }"
    data-role="db-onboarding"
  >
    <div class="db-hero__head">
      <span class="db-hero__badge" aria-hidden="true">
        <AppIcon name="database" />
      </span>
      <h2 class="db-hero__title">启用 MySQL 数据库</h2>
      <p class="db-hero__subtitle">
        获取由平台托管的 MySQL 关系数据库，为项目增加持久化存储数据的能力
      </p>
    </div>

    <div class="db-features">
      <article
        v-for="item in MYSQL_ONBOARDING_FEATURES"
        :key="item.title"
        class="db-feature"
      >
        <span class="db-feature__icon" aria-hidden="true">
          <AppIcon :name="item.icon" />
        </span>
        <h3 class="db-feature__title">{{ item.title }}</h3>
        <p class="db-feature__desc">{{ item.desc }}</p>
      </article>
    </div>

    <div class="db-hero__action">
      <span
        v-bk-tooltips="{
          content: chatDisabledReason,
          disabled: creating || !chatDisabledReason,
        }"
        class="db-btn-wrap"
        :class="{ 'is-disabled': !creating && Boolean(chatDisabledReason) }"
      >
        <button
          type="button"
          class="db-hero__cta"
          :disabled="creating || Boolean(chatDisabledReason)"
          @click="$emit('create')"
        >
          <AppIcon name="message-circle" />
          <span>通过对话来创建数据库</span>
        </button>
      </span>

      <p v-if="creating" class="db-hero__waiting" role="status">
        <span class="db-spinner" aria-hidden="true" />
        <span>正在通过左侧对话创建数据库，请稍候…</span>
      </p>
    </div>
  </div>
</template>

<script setup lang="ts">
import { MYSQL_ONBOARDING_FEATURES } from '@/common/mysql-addon';
import AppIcon from '@/components/AppIcon.vue';

withDefaults(defineProps<{
  creating?: boolean;
  compact?: boolean;
  chatDisabledReason?: string;
}>(), {
  creating: false,
  compact: false,
  chatDisabledReason: '',
});

defineEmits<{
  (e: 'create'): void;
}>();
</script>

<style lang="postcss" scoped>
.db-hero {
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  align-items: center;
  width: 100%;
  padding: 36px 32px 40px;
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 16px;
  box-shadow: 0 2px 12px rgba(18, 28, 48, 0.04);
}

.db-hero--embedded {
  padding: 32px 28px 34px;
}

.db-hero__head {
  display: flex;
  flex-direction: column;
  align-items: center;
  max-width: 520px;
  text-align: center;
}

.db-hero__badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 48px;
  height: 48px;
  margin-bottom: 16px;
  color: var(--accent);
  font-size: 22px;
  background: var(--accent-soft);
  border-radius: 14px;
}

.db-hero__title {
  margin: 0;
  color: var(--ink);
  font-size: 22px;
  font-weight: 600;
  letter-spacing: -0.02em;
  line-height: 1.3;
}

.db-hero__subtitle {
  margin: 8px 0 0;
  color: var(--muted);
  font-size: 14px;
  line-height: 1.6;
}

.db-features {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 14px;
  width: 100%;
  margin-top: 28px;
}

.db-feature {
  display: flex;
  flex-direction: column;
  padding: 18px 18px 20px;
  background: #fafbfd;
  border: 1px solid #edf0f5;
  border-radius: 12px;
}

.db-feature__icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  margin-bottom: 12px;
  color: var(--accent);
  font-size: 16px;
  background: #fff;
  border: 1px solid var(--line);
  border-radius: 8px;
}

.db-feature__title {
  margin: 0;
  color: var(--ink);
  font-size: 14px;
  font-weight: 600;
  line-height: 1.4;
}

.db-feature__desc {
  margin: 6px 0 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.6;
}

.db-hero__action {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  margin-top: 30px;
}

.db-btn-wrap {
  display: inline-flex;
}

.db-btn-wrap.is-disabled {
  cursor: not-allowed;
}

.db-btn-wrap.is-disabled > button {
  pointer-events: none;
}

.db-hero__cta {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  height: 42px;
  padding: 0 22px;
  color: #fff;
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
  background: var(--accent);
  border: 0;
  border-radius: 10px;
  box-shadow: 0 4px 14px rgba(61, 109, 255, 0.24);
  transition: background-color 140ms ease, transform 120ms ease, box-shadow 140ms ease;
}

.db-hero__cta :deep(.app-icon) {
  font-size: 16px;
}

.db-hero__cta:hover:not(:disabled) {
  background: var(--check);
  box-shadow: 0 6px 18px rgba(47, 91, 255, 0.28);
}

.db-hero__cta:active:not(:disabled) {
  transform: scale(0.98);
}

.db-hero__cta:disabled {
  color: var(--faint);
  background: #e9edf3;
  box-shadow: none;
  cursor: not-allowed;
}

.db-hero__cta:focus-visible {
  outline: 2px solid var(--accent-focus);
  outline-offset: 2px;
}

.db-hero__waiting {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  margin: 0;
  color: var(--muted);
  font-size: 13px;
}

.db-spinner {
  display: inline-block;
  flex-shrink: 0;
  box-sizing: border-box;
  width: 14px;
  height: 14px;
  color: var(--accent);
  border: 2px solid currentColor;
  border-right-color: transparent;
  border-radius: 50%;
  animation: db-spin 0.8s linear infinite;
}

@keyframes db-spin {
  to { transform: rotate(360deg); }
}

@media (prefers-reduced-motion: reduce) {
  .db-spinner {
    animation: none;
  }
}

@media (max-width: 1120px) {
  .db-features {
    grid-template-columns: 1fr;
  }
}
</style>
