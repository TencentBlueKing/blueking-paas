<template>
  <div
    v-if="interactive"
    class="log-display log-display-interactive"
  >
    <div
      v-for="line in lines"
      :key="line.id"
      :ref="line.id"
      class="log-line"
      :class="{
        'is-error': line.isError,
        'is-primary-error': line.id === firstErrorId,
        'is-highlighted': line.id === highlightedLineId,
      }"
    >
      <deploy-ai-button
        v-if="line.isError"
        class="log-ai-trigger"
        :label="$t('问小鲸')"
        @click="$emit('diagnose', { id: line.id, text: line.text })"
      />
      <span v-dompurify-html="line.html" />
    </div>
  </div>
  <pre
    v-else
    class="log-display"
    v-dompurify-html="content"
  />
</template>

<script>
import AnsiUp from 'ansi_up';
import DeployAiButton from '@/components/deploy/deploy-ai-button.vue';

// 关闭彩色输出时，用失败关键字识别报错行。
const ERROR_TEXT = /(?:^|\s|\[)(?:error|fatal|panic)(?:\s*[:\]]|\s+\d+\b)|\b(?:build|pre-release|deployment) failed\b|\bfail to succeed\b/i;
// ansi_up 默认红色。与失败关键字一起决定是否展示「问小鲸」。
const ERROR_COLOR = /(?:style="|;)color:rgb\((?:232,47,47|187,0,0|255,85,85|255,0,0)\)/;

export default {
  name: 'LogDisplay',
  components: { DeployAiButton },
  props: {
    content: {
      type: String,
      default: '',
    },
    ansiContent: {
      type: String,
      default: '',
    },
    interactive: Boolean,
    linePrefix: {
      type: String,
      default: 'deploy',
    },
  },
  data() {
    return { highlightedLineId: null };
  },
  computed: {
    lines() {
      if (!this.ansiContent) return [];

      // 共用一个 AnsiUp，保留跨行颜色；纯文本用于引用和报错识别。
      const ansi = new AnsiUp();
      const textDecoder = document.createElement('textarea');
      return this.ansiContent.split(/\r\n|[\n\r]/).map((line, index) => {
        const html = ansi.ansi_to_html(line);
        textDecoder.innerHTML = html.replace(/<[^>]+>/g, '');
        const text = textDecoder.value;
        return {
          id: `${this.linePrefix}-${index + 1}`,
          html,
          text,
          isError: !!text.trim() && (ERROR_COLOR.test(html) || ERROR_TEXT.test(text)),
        };
      });
    },
    // 整次诊断未指定行时定位到这里，并常驻展示「问小鲸」
    firstErrorId() {
      return this.lines.find(line => line.isError)?.id;
    },
  },
  methods: {
    /**
     * 滚动到指定日志行。未指定时定位第一条报错。
     */
    locate(id = null) {
      const lineId = id ?? this.firstErrorId;
      const element = this.$refs[lineId]?.[0];
      if (!element) return false;

      this.highlightedLineId = lineId;
      element.scrollIntoView({ block: 'nearest', inline: 'nearest' });
      return true;
    },
  },
};
</script>

<style lang="scss" scoped>
.log-display {
  flex: 1;
  min-width: 0;
  min-height: 0;
  margin: 0;
  padding: 20px;
  overflow: auto;
  color: #fff;
  background: #2a2b2f;
  font-family: Consolas, 'Source Code Pro', 'Bitstream Vera Sans Mono', 'Courier New', monospace;

  &::-webkit-scrollbar {
    width: 4px;
    height: 4px;
    background-color: lighten(transparent, 80%);
  }

  &::-webkit-scrollbar-thumb {
    border-radius: 2px;
    background-color: #63656e;
  }
}

.log-display-interactive {
  padding: 16px 20px;

  .log-line {
    min-height: 22px;
    padding: 1px 6px;
    border-radius: 3px;
    font-size: 12px;
    line-height: 20px;
    white-space: pre-wrap;
    overflow-wrap: anywhere;

    &.is-error {
      color: #ff7373;
      background: rgba(234, 54, 54, 0.08);
    }

    &.is-highlighted {
      box-shadow: inset 2px 0 #699df4;
      background: #39475b;
    }

    &:hover .log-ai-trigger,
    &:focus-within .log-ai-trigger,
    &.is-primary-error .log-ai-trigger {
      opacity: 1;
      pointer-events: auto;
    }
  }

  .deploy-ai-button.log-ai-trigger {
    float: right;
    height: 20px;
    min-height: 20px;
    margin-left: 6px;
    padding: 0 7px;
    border-color: rgba(114, 137, 255, 0.65);
    border-radius: 10px;
    color: #e8f0ff;
    background: linear-gradient(90deg, rgba(44, 56, 118, 0.94), rgba(74, 56, 128, 0.94));
    font-size: 11px;
    opacity: 0;
    pointer-events: none;

    &:not(:disabled):hover,
    &:not(:disabled):focus-visible {
      border-color: #839bff;
      background: linear-gradient(90deg, #35468f, #594595);
    }

    :deep(img) {
      width: 12px;
      height: 12px;
    }
  }
}
</style>
