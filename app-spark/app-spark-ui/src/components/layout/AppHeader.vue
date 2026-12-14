<template>
  <header class="app-header">
    <component
      :is="brandTarget"
      class="app-header__brand"
      v-bind="brandAttrs"
    >
      <img
        class="app-header__logo"
        :src="logoSrc"
        :alt="isHome ? 'AppSpark' : ''"
        draggable="false"
      >
    </component>
    <div class="app-header__actions">
      <UserInfo />
    </div>
  </header>
</template>

<script setup lang="ts">
import { computed } from 'vue';
import { RouterLink, useRoute } from 'vue-router';
import UserInfo from '@/components/user-info.vue';

const route = useRoute();
const isHome = computed(() => route.name === 'home');
const brandTarget = computed(() => isHome.value ? 'div' : RouterLink);
const brandAttrs = computed(() => isHome.value
  ? {}
  : {
    to: { name: 'home' },
    'aria-label': '返回 AppSpark 首页',
  });

const staticBase = String(window.BK_STATIC_URL || '').replace(/\/$/, '');
const logoSrc = `${staticBase}/static/images/logo.png`;
</script>

<style lang="postcss" scoped>
.app-header {
  display: flex;
  flex: 0 0 var(--nav-h);
  align-items: center;
  justify-content: space-between;
  height: var(--nav-h);
  padding-right: 24px;
  overflow: hidden;
  background: var(--nav-bg);
}

.app-header__brand {
  display: flex;
  flex: 0 0 var(--sidebar-w);
  align-items: center;
  align-self: stretch;
  padding: 0 16px;
  color: #fff;
  text-decoration: none;
}

.app-header__brand:not(a) {
  cursor: default;
}

.app-header__logo {
  display: block;
  height: 28px;
  width: auto;
  max-width: min(160px, 100%);
  object-fit: contain;
  object-position: left center;
  user-select: none;
}

.app-header__brand:focus-visible {
  outline: 2px solid #8aa8ff;
  outline-offset: -2px;
}

.app-header__actions {
  display: flex;
  align-items: center;
  min-width: 0;
}

.app-header__actions :deep(.user-name) {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  color: var(--nav-text);
}

.app-header__actions :deep(.user-name:hover),
.app-header__actions :deep(.user-name:focus-visible) {
  color: #fff;
}

@media (max-width: 760px) {
  .app-header {
    padding-right: 12px;
  }

  .app-header__brand {
    flex-basis: auto;
    padding-right: 12px;
  }
}
</style>
