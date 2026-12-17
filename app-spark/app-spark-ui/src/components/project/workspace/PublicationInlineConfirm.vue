<template>
  <div class="publication-confirm" role="alertdialog" :aria-label="text">
    <p class="publication-confirm__text">{{ text }}</p>
    <div class="publication-confirm__actions">
      <button
        type="button"
        class="publication-confirm__cancel"
        :disabled="pending"
        @click="$emit('cancel')"
      >
        取消
      </button>
      <button
        type="button"
        class="publication-confirm__danger"
        :disabled="pending"
        @click="$emit('confirm')"
      >
        {{ confirmLabel }}
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
withDefaults(defineProps<{
  text: string;
  confirmLabel: string;
  pending?: boolean;
}>(), {
  pending: false,
});

defineEmits<{
  (e: 'cancel'): void;
  (e: 'confirm'): void;
}>();
</script>

<style lang="postcss" scoped>
.publication-confirm {
  padding: 10px 12px;
  background: var(--warning-soft);
  border: 1px solid #f7e3c1;
  border-radius: 8px;
  animation: publication-confirm-pop 0.2s ease-out;
}

.publication-confirm__text {
  margin: 0;
  color: var(--ink);
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}

.publication-confirm__actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 8px;
}

.publication-confirm__cancel,
.publication-confirm__danger {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 26px;
  padding: 0 12px;
  font-size: 12px;
  font-weight: 500;
  border: 0;
  border-radius: 6px;
  cursor: pointer;
  transition: background-color 120ms ease;
}

.publication-confirm__cancel {
  color: var(--ink);
  background: #f3f4f7;
}

.publication-confirm__cancel:hover:not(:disabled) {
  background: #e8eaef;
}

.publication-confirm__danger {
  color: #fff;
  background: var(--danger);
}

.publication-confirm__danger:hover:not(:disabled) {
  background: var(--danger-hover);
}

.publication-confirm__cancel:disabled,
.publication-confirm__danger:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

.publication-confirm__cancel:focus-visible,
.publication-confirm__danger:focus-visible {
  outline: 2px solid var(--accent-focus);
  outline-offset: 2px;
}

@keyframes publication-confirm-pop {
  from {
    opacity: 0;
    transform: translateY(-4px);
  }

  to {
    opacity: 1;
    transform: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .publication-confirm {
    animation: none;
  }
}
</style>
