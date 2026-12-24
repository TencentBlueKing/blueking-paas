<template>
  <section class="db-card db-card--creds" data-role="db-credentials">
    <header class="db-card__head">
      <h3 class="db-card__title">凭据信息</h3>
      <span
        v-bk-tooltips="{
          content: MYSQL_CREDENTIAL_TIP,
          placement: 'top',
          extCls: 'db-help-tooltip',
        }"
        class="db-card__help"
        tabindex="0"
        :aria-label="MYSQL_CREDENTIAL_TIP"
      >
        <AppIcon name="help" />
      </span>
    </header>

    <dl class="db-cred">
      <div
        v-for="field in MYSQL_CREDENTIAL_FIELDS"
        :key="field.key"
        class="db-cred__row"
      >
        <dt class="db-cred__key">{{ field.label }}</dt>
        <dd class="db-cred__val">
          <code
            class="db-cred__code"
            :class="{ 'is-masked': Boolean(field.secret && !passwordVisible) }"
          >
            {{ displayValue(field) }}
          </code>
          <span class="db-cred__tools">
            <button
              v-if="field.secret"
              v-bk-tooltips="passwordVisible ? '隐藏密码' : '显示密码'"
              type="button"
              class="db-cred__icon-btn"
              :aria-label="passwordVisible ? '隐藏密码' : '显示密码'"
              @click="$emit('toggle-password')"
            >
              <AppIcon :name="passwordVisible ? 'eye' : 'eye-off'" />
            </button>
            <button
              v-bk-tooltips="copiedField === field.key ? '已复制' : '复制'"
              type="button"
              class="db-cred__icon-btn db-cred__copy"
              :class="{ 'is-done': copiedField === field.key }"
              :aria-label="`复制${field.label}`"
              @click="copyField(field.key)"
            >
              <AppIcon :name="copiedField === field.key ? 'check' : 'copy'" />
            </button>
          </span>
        </dd>
      </div>
    </dl>

    <footer v-if="adminUrl" class="db-card__foot">
      <a
        class="db-btn"
        :href="adminUrl"
        target="_blank"
        rel="noopener noreferrer"
      >
        <span>在线管理</span>
        <AppIcon name="external-link" />
      </a>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onScopeDispose, ref } from 'vue';
import Message from '@/common/message';
import {
  MYSQL_CREDENTIAL_FIELDS,
  MYSQL_CREDENTIAL_TIP,
  formatCredentialValue,
  getMysqlAdminUrl,
} from '@/common/mysql-addon';
import type { MysqlCredentialField, MysqlCredentialKey } from '@/common/mysql-addon';
import AppIcon from '@/components/AppIcon.vue';
import type { MysqlConnectionResponse } from '@/http/types';

const props = defineProps<{
  connection: MysqlConnectionResponse;
  passwordVisible: boolean;
}>();

defineEmits<{
  (e: 'toggle-password'): void;
}>();

const copiedField = ref<MysqlCredentialKey | null>(null);
let copyResetTimer = 0;

const adminUrl = computed(() => getMysqlAdminUrl(props.connection));

const displayValue = (field: MysqlCredentialField): string => {
  if (field.secret && !props.passwordVisible) return '••••••••';
  return formatCredentialValue(props.connection, field.key) || '--';
};

const copyText = async (text: string) => {
  if (window.isSecureContext && navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const area = document.createElement('textarea');
  area.value = text;
  area.style.cssText = 'position:fixed;opacity:0;pointer-events:none;';
  document.body.appendChild(area);
  area.select();
  const copied = document.execCommand('copy');
  area.remove();
  if (!copied) throw new Error('copy failed');
};

const copyField = async (key: MysqlCredentialKey) => {
  const value = formatCredentialValue(props.connection, key);
  if (!value) return;
  try {
    await copyText(value);
    copiedField.value = key;
    window.clearTimeout(copyResetTimer);
    copyResetTimer = window.setTimeout(() => {
      copiedField.value = null;
    }, 1600);
    Message({ theme: 'success', message: '已复制凭据信息', delay: 1200 });
  } catch {
    Message({ theme: 'error', message: '复制失败，请手动复制' });
  }
};

onScopeDispose(() => window.clearTimeout(copyResetTimer));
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

.db-card__help {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  color: var(--faint);
  font-size: 15px;
  cursor: help;
  border-radius: 50%;
  transition: color 120ms ease, background-color 120ms ease;
}

.db-card__help:hover,
.db-card__help:focus-visible {
  color: var(--muted);
  background: var(--subtle-bg);
  outline: none;
}

:global(.db-help-tooltip) {
  box-sizing: border-box;
  max-width: 248px;
  line-height: 1.6;
  white-space: normal;
  word-break: break-word;
}

.db-cred {
  margin: 6px 0 0;
}

.db-cred__row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  min-height: 44px;
  padding: 8px 6px;
  margin: 0 -6px;
  border-radius: 8px;
  transition: background-color 120ms ease;
}

.db-cred__row + .db-cred__row {
  border-top: 1px solid #f4f6f9;
}

.db-cred__row:hover {
  background: #f8fafc;
}

.db-cred__key {
  flex-shrink: 0;
  color: var(--muted);
  font-size: 13px;
}

.db-cred__val {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 6px;
  min-width: 0;
  margin: 0;
}

.db-cred__code {
  overflow: hidden;
  color: var(--ink);
  font-family: var(--font-mono);
  font-size: 13px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.db-cred__code.is-masked {
  color: var(--muted);
  letter-spacing: 0.14em;
}

.db-cred__tools {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  gap: 2px;
}

.db-cred__icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  padding: 0;
  color: var(--faint);
  font-size: 14px;
  cursor: pointer;
  background: transparent;
  border: 0;
  border-radius: 6px;
  transition: color 120ms ease, background-color 120ms ease, opacity 120ms ease;
}

.db-cred__copy {
  opacity: 0.55;
}

.db-cred__row:hover .db-cred__copy,
.db-cred__copy:focus-visible,
.db-cred__copy.is-done {
  opacity: 1;
}

.db-cred__icon-btn:hover {
  color: var(--ink);
  background: var(--hover-bg);
}

.db-cred__icon-btn.is-done {
  color: #14a568;
}

.db-cred__icon-btn:focus-visible {
  outline: 2px solid var(--accent-focus);
  outline-offset: 1px;
}

.db-card__foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 18px;
  padding-top: 16px;
  border-top: 1px solid #f0f3f7;
}

.db-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: 34px;
  padding: 0 14px;
  color: var(--ink);
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  text-decoration: none;
  cursor: pointer;
  background: #fff;
  border: 1px solid #d6dce6;
  border-radius: 8px;
  transition: background-color 120ms ease, border-color 120ms ease, color 120ms ease;
}

.db-btn :deep(.app-icon) {
  color: var(--faint);
  font-size: 13px;
}

.db-btn:hover {
  background: var(--subtle-bg);
  border-color: #bfc7d6;
}

.db-btn:focus-visible {
  outline: 2px solid var(--accent-focus);
  outline-offset: 2px;
}
</style>
