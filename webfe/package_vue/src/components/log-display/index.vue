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
        'is-highlighted': line.id === highlightedLineId,
      }"
    >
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

// 关闭彩色输出时，用失败关键字识别报错行。
const ERROR_TEXT = /(?:^|\s|\[)(?:error|fatal|panic)(?:\s*[:\]]|\s+\d+\b)|\b(?:build|pre-release|deployment) failed\b|\bfail to succeed\b/i;
// 结合 ANSI 红色标记和失败关键字识别报错行。
const ERROR_COLOR = /(?:style="|;)color:rgb\((?:232,47,47|187,0,0|255,85,85|255,0,0)\)/;

export default {
  name: 'LogDisplay',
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
  },
  data() {
    return { highlightedLineId: null };
  },
  computed: {
    lines() {
      if (!this.ansiContent) return [];

      // 共用一个 AnsiUp 保留跨行颜色，使用纯文本识别报错。
      const ansi = new AnsiUp();
      const textDecoder = document.createElement('textarea');
      return this.ansiContent.split(/\r\n|[\n\r]/).map((line, index) => {
        const html = ansi.ansi_to_html(line);
        textDecoder.innerHTML = html.replace(/<[^>]+>/g, '');
        const text = textDecoder.value;
        return {
          id: `line-${index + 1}`,
          html,
          isError: !!text.trim() && (ERROR_COLOR.test(html) || ERROR_TEXT.test(text)),
        };
      });
    },
  },
  methods: {
    locate() {
      const lineId = this.lines.find(line => line.isError)?.id;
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
  }
}
</style>
