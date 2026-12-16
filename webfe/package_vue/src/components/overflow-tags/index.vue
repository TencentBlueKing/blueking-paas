<!--
  一行可点击的 bk-tag。容器宽度不够时，放不下的标签收成 +n，悬浮层里的项仍可点击。
  用在 bk-table 时，列需要加 class-name="overflow-tags-cell"，避免单元格省略号把 +n 画成 ...。
-->
<template>
  <div
    ref="root"
    class="overflow-tags"
  >
    <div class="overflow-tags__list">
      <bk-tag
        v-for="(item, index) in visibleTags"
        :key="`${item}-${index}`"
        class="overflow-tags__tag"
        @click="handleSelect(item)"
      >
        {{ item }}
      </bk-tag>
    </div>
    <div
      v-if="hiddenTags.length"
      :id="tooltipId"
      class="overflow-tags__tooltip-source"
    >
      <bk-tag
        v-for="(item, index) in hiddenTags"
        :key="`${item}-${index}`"
        class="overflow-tags__tag"
        @click="handleSelect(item)"
      >
        {{ item }}
      </bk-tag>
    </div>
    <span
      v-if="hiddenTags.length"
      ref="more"
      class="overflow-tags__more"
      v-bk-tooltips="tipConfig"
    >
      <bk-tag>+{{ hiddenTags.length }}</bk-tag>
    </span>
  </div>
</template>

<script>
const tagGap = 6;

let measureEl = null;

function measureTagWidth(text) {
  if (typeof document === 'undefined') {
    return String(text).length * 7 + 20;
  }
  if (!measureEl) {
    measureEl = document.createElement('span');
    measureEl.className = 'bk-tag';
    measureEl.style.cssText = 'position:absolute;left:-9999px;top:0;visibility:hidden;pointer-events:none;';
    document.body.appendChild(measureEl);
  }
  measureEl.textContent = text;
  const width = measureEl.offsetWidth;
  return width > 0 ? width : String(text).length * 7 + 20;
}

function sumTagWidth(widths, count) {
  let total = 0;
  for (let index = 0; index < count; index += 1) {
    total += widths[index] + (index === 0 ? 0 : tagGap);
  }
  return total;
}

export default {
  name: 'OverflowTags',
  props: {
    tags: {
      type: Array,
      default: () => [],
    },
  },
  data() {
    return {
      visibleCount: 0,
      tagsKey: '',
    };
  },
  computed: {
    tooltipId() {
      return `overflow-tags-tip-${this._uid}`;
    },
    tipConfig() {
      return {
        allowHTML: true,
        theme: 'light',
        content: `#${this.tooltipId}`,
        extCls: 'overflow-tags-tips',
      };
    },
    visibleTags() {
      return this.tags.slice(0, this.visibleCount);
    },
    hiddenTags() {
      return this.tags.slice(this.visibleCount);
    },
  },
  watch: {
    tags: {
      immediate: true,
      handler(tags) {
        const nextKey = JSON.stringify(tags);
        if (nextKey === this.tagsKey) {
          return;
        }
        this.tagsKey = nextKey;
        this.visibleCount = tags.length;
        this.$nextTick(this.updateVisibleCount);
      },
    },
  },
  mounted() {
    if (typeof ResizeObserver === 'undefined' || !this.$refs.root) {
      return;
    }
    this.resizeObserver = new ResizeObserver(() => {
      this.updateVisibleCount();
    });
    this.resizeObserver.observe(this.$refs.root);
  },
  beforeDestroy() {
    this.resizeObserver?.disconnect();
  },
  methods: {
    updateVisibleCount() {
      const available = this.$refs.root?.clientWidth;
      if (!available || !this.tags.length) {
        this.visibleCount = this.tags.length;
        return;
      }
      const widths = this.tags.map(name => measureTagWidth(name));
      if (sumTagWidth(widths, this.tags.length) <= available) {
        this.visibleCount = this.tags.length;
        return;
      }
      let visibleCount = 0;
      for (let count = 1; count < this.tags.length; count += 1) {
        const plusWidth = measureTagWidth(`+${this.tags.length - count}`) + tagGap;
        if (sumTagWidth(widths, count) + plusWidth <= available) {
          visibleCount = count;
        } else {
          break;
        }
      }
      this.visibleCount = visibleCount || 1;
    },
    handleSelect(item) {
      const more = this.$refs.more;
      // eslint-disable-next-line no-underscore-dangle
      if (more && more._tippy) {
        // eslint-disable-next-line no-underscore-dangle
        more._tippy.hide();
      }
      this.$emit('select', item);
    },
  },
};
</script>

<style lang="scss" scoped>
.overflow-tags {
  display: flex;
  align-items: center;
  flex: 1;
  width: 100%;
  min-width: 0;
  position: relative;
  &__list {
    display: flex;
    align-items: center;
    min-width: 0;
    overflow: hidden;
  }
  &__tag {
    flex: none;
    max-width: 100%;
    cursor: pointer;
    &:hover {
      color: #3a84ff;
    }
  }
  &__list &__tag:first-child {
    margin-left: 0;
  }
  &__list &__tag:last-child {
    min-width: 0;
    flex-shrink: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  > &__tooltip-source {
    position: absolute;
    width: 0;
    height: 0;
    overflow: hidden;
  }
  &__more {
    flex: none;
    display: inline-flex;
    align-items: center;
    .bk-tag {
      margin-left: 6px;
      cursor: pointer;
    }
  }
}
</style>

<style lang="scss">
.bk-table td.overflow-tags-cell > .cell {
  display: flex;
  align-items: center;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: clip;
  -webkit-line-clamp: unset;
  -webkit-box-orient: unset;
}
.overflow-tags-tips .tippy-tooltip {
  padding: 8px !important;
  .bk-tag {
    cursor: pointer;
    &:hover {
      color: #3a84ff;
    }
  }
  .bk-tag:first-child {
    margin-left: 0;
  }
}
</style>
