/**
 * 四个部署日志宿主共用的 AI 小鲸拖拽宽度。
 *
 * bk-resize-layout 负责拖拽本身：靠右、默认 400、最小 320、立即生效。
 * advisorVisible 只表示面板是否展开，不复用侧栏加宽标记（isAiAdvisorOpen / showAiAdvisor）。
 * 切换部署记录时宿主只把 advisorVisible 置回 false，侧栏宽度保持原样。
 * advisorMax 是拖拽时读取的像素上限，样式里的 max-width: 50% 管不了拖拽过程。
 * 660 是侧栏加宽到 1320 时的一半，第一次量到容器宽度之前用它兜底。
 */
export default {
  data() {
    return {
      advisorVisible: false,
      advisorMax: 660,
    };
  },
  watch: {
    // 打开时侧栏会同时变宽，等这一帧布局完成后再量，避免沿用收起时的宽度。
    advisorVisible(visible) {
      if (visible) this.$nextTick(this.bindAdvisorLayout);
    },
  },
  mounted() {
    this.$nextTick(this.bindAdvisorLayout);
  },
  beforeDestroy() {
    this.teardownAdvisorLayout();
  },
  methods: {
    bindAdvisorLayout() {
      const el = this.$refs.aiResizeLayout && this.$refs.aiResizeLayout.$el;
      if (!el) return;
      // 同一个节点只重新量宽度。日志区用 v-if 拆掉再挂上时，节点变了才重新监听。
      if (el === this.advisorLayoutEl) {
        this.updateAdvisorMax();
        return;
      }
      this.teardownAdvisorLayout();
      this.advisorLayoutEl = el;
      if (typeof ResizeObserver === 'undefined') {
        this.updateAdvisorMax();
        return;
      }
      // 观察者挂在实例上，不放进 data，避免被做成响应式对象。
      this.advisorLayoutObserver = new ResizeObserver(() => {
        this.updateAdvisorMax();
      });
      this.advisorLayoutObserver.observe(el);
      this.updateAdvisorMax();
    },
    updateAdvisorMax() {
      const width = this.advisorLayoutEl ? this.advisorLayoutEl.clientWidth : 0;
      // 布局尚未挂上或宽度为 0 时不覆盖，保留上一次量到的上限。
      if (width > 0) this.advisorMax = Math.floor(width / 2);
    },
    teardownAdvisorLayout() {
      if (this.advisorLayoutObserver) {
        this.advisorLayoutObserver.disconnect();
        this.advisorLayoutObserver = null;
      }
      this.advisorLayoutEl = null;
    },
  },
};
