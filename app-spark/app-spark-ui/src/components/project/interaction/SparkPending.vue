<template>
  <span class="spark-pending" aria-hidden="true">
    <img
      class="spark-pending__mark"
      :src="markSrc"
      alt=""
      draggable="false"
    >
  </span>
</template>

<script setup lang="ts">
const staticBase = String(window.BK_STATIC_URL || '').replace(/\/$/, '');
const markSrc = `${staticBase}/static/images/spark-mark.png`;
</script>

<style lang="postcss" scoped>
.spark-pending {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  width: 18px;
  height: 18px;
}

.spark-pending__mark {
  display: block;
  width: 18px;
  height: 18px;
  object-fit: contain;
  transform-origin: 50% 52%;
  animation: spark-breathe 1.8s ease-in-out infinite;
}

@keyframes spark-breathe {
  0%,
  100% {
    opacity: 0.42;
    transform: scale(0.9);
  }

  50% {
    opacity: 1;
    transform: scale(1);
  }
}

@media (prefers-reduced-motion: reduce) {
  .spark-pending__mark {
    animation: none;
    opacity: 1;
    transform: none;
  }
}
</style>
