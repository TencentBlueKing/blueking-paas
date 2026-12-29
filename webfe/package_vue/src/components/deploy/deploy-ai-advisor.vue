<!--
  TencentBlueKing is pleased to support the open source community by making
  蓝鲸智云 - PaaS 平台 (BlueKing - PaaS System) available.
  Copyright (C) Tencent. All rights reserved.
  Licensed under the MIT License (the "License"); you may not use this file except
  in compliance with the License. You may obtain a copy of the License at

      http://opensource.org/licenses/MIT

  Unless required by applicable law or agreed to in writing, software distributed under
  the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
  either express or implied. See the License for the specific language governing permissions
  and limitations under the License.

  We undertake not to change the open source license (MIT license) applicable
  to the current version of the project delivered to anyone in the future.
-->

<template>
  <aside
    v-if="visible || chatComponent"
    v-show="visible"
    class="deploy-ai-advisor"
    :aria-label="$t('AI 智能顾问')"
  >
    <header class="advisor-header">
      <img
        src="@static/images/deploy-ai-avatar.png"
        alt=""
      >
      <strong>{{ $t('AI 智能顾问') }}</strong>
      <span
        class="advisor-context"
        :title="contextLabel"
      >{{ contextLabel }}</span>
      <bk-popover
        ref="historyPopover"
        class="advisor-history"
        ext-cls="deploy-ai-history-popover"
        theme="light"
        placement="bottom-end"
        trigger="click"
        :arrow="false"
        :tippy-options="{ animateFill: false }"
        :disabled="!chatComponent"
        @show="loadHistory()"
      >
        <button
          v-bk-tooltips="$t('历史会话')"
          type="button"
          class="paasng-icon paasng-time advisor-history-button"
          :aria-label="$t('历史会话')"
          :disabled="!chatComponent"
        />
        <div
          slot="content"
          class="advisor-history-panel"
        >
          <strong class="advisor-history-title">{{ $t('历史会话') }}</strong>
          <bk-input
            v-model="historySearch"
            class="advisor-history-search"
            behavior="simplicity"
            :placeholder="$t('搜索会话名称')"
            :aria-label="$t('搜索会话名称')"
            right-icon="bk-icon icon-search"
            clearable
          />
          <div
            v-bkloading="{ isLoading: isLoadingHistory }"
            class="advisor-history-list"
            @scroll="handleHistoryScroll"
          >
            <section
              v-for="group in historyGroups"
              :key="group.label"
            >
              <div class="advisor-history-time">{{ group.label }}</div>
              <button
                v-for="session in group.sessions"
                :key="session.sessionCode"
                type="button"
                class="advisor-history-item"
                :class="{ active: session.sessionCode === currentSessionCode }"
                :title="session.sessionName"
                :disabled="isStartingDiagnosis || isSending"
                @click="switchSession(session.sessionCode)"
              >
                {{ session.sessionName }}
              </button>
            </section>
            <div
              v-if="!isLoadingHistory && !historyGroups.length"
              class="advisor-history-empty"
            >{{ $t('暂无数据') }}</div>
          </div>
        </div>
      </bk-popover>
      <button
        type="button"
        class="paasng-icon paasng-close advisor-close"
        :aria-label="$t('关闭')"
        @click="close"
      />
    </header>
    <!-- 空日志不自动发送，下方输入框仍可手动提问 -->
    <div
      v-if="!hasLogs"
      class="advisor-empty"
    >
      <bk-alert
        type="warning"
        :title="$t('未获取到本次部署的错误日志内容，无法自动发起根因诊断。您可以将本地报错或标准输出日志粘贴到下方输入框继续向小鲸提问。')"
      />
    </div>
    <div class="advisor-chat">
      <!-- 错误交给页面统一处理；本期不展示执行情况和模型选择；挂载时新建会话 -->
      <component
        :is="chatComponent"
        v-if="chatComponent"
        ref="chat"
        :url="agentUrl"
        :message-tools="messageTools"
        :error-toast="false"
        :execution-tab-visible="false"
        :enable-model-select="false"
        always-create-new-session
        @send-message="isSending = true"
        @receive-start="isSending = true"
        @receive-end="finishRequest"
        @stop="finishRequest"
        @error="handleError"
        @agent-action="handleAgentAction"
      />
    </div>
  </aside>
</template>

<script>
import Vue from 'vue';
import { deployAiAgentUrl } from '@/common/deploy-ai';
import dayjs from '@/common/dayjs';

const LOCATE_LOG_TOOL = 'locate-deploy-log';

export default {
  name: 'DeployAiAdvisor',
  props: {
    appCode: {
      type: String,
      required: true,
    },
    moduleId: {
      type: String,
      required: true,
    },
    environment: {
      type: String,
      required: true,
    },
    deploymentId: {
      type: String,
      required: true,
    },
    hasLogs: Boolean,
  },
  data() {
    return {
      agentUrl: deployAiAgentUrl,
      visible: false,
      chatComponent: null,
      messageTools: [],
      isStartingDiagnosis: false, // 正在准备并发送本次诊断
      isSending: false, // SDK 已开始生成，尚未结束或停止
      historySessions: [],
      historySearch: '',
      currentSessionCode: '',
      hasMoreHistory: false,
      isLoadingHistory: false,
    };
  },
  computed: {
    contextLabel() {
      const environment = this.environment === 'prod' ? this.$t('生产环境') : this.$t('预发布环境');
      return `${this.moduleId} · ${environment}`;
    },
    historyGroups() {
      const today = dayjs().startOf('day');
      const keyword = this.historySearch.trim().toLowerCase();
      const groups = [
        { label: this.$t('今天'), maxDays: 0, sessions: [] },
        { label: this.$t('昨天'), maxDays: 1, sessions: [] },
        { label: this.$t('3天前'), maxDays: 3, sessions: [] },
        { label: this.$t('5天前'), maxDays: 5, sessions: [] },
        { label: this.$t('1周前'), maxDays: 7, sessions: [] },
        { label: this.$t('更早'), maxDays: Infinity, sessions: [] },
      ];
      this.historySessions
        .filter(({ sessionName }) => (sessionName || '').toLowerCase().includes(keyword))
        .sort((a, b) => new Date(b.createdAt || 0) - new Date(a.createdAt || 0))
        .forEach((session) => {
          const daysAgo = today.diff(dayjs(session.createdAt || '').startOf('day'), 'day');
          const group = groups.find(({ maxDays }) => daysAgo <= maxDays) || groups[groups.length - 1];
          group.sessions.push(session);
        });
      return groups.filter(group => group.sessions.length);
    },
  },
  watch: {
    historySearch(value) {
      if (value.trim() && this.hasMoreHistory && !this.isLoadingHistory) {
        this.loadHistory(true);
      }
    },
  },
  beforeDestroy() {
    // 父组件关闭侧栏或切换部署记录时，也中止等待中的诊断和历史加载。
    this.visible = false;
  },
  methods: {
    async open() {
      if (!this.visible) {
        this.visible = true;
        this.$emit('open');
      }
      if (this.isStartingDiagnosis || this.isSending) {
        this.$paasMessage({
          theme: 'warning',
          message: this.$t('当前正在生成诊断结果，请等待完成或先停止当前任务'),
        });
        return;
      }

      this.isStartingDiagnosis = true;
      let chat;

      try {
        if (!this.chatComponent) {
          const [{ ChatBotV2, h }] = await Promise.all([
            import('@blueking/ai-blueking/vue2'),
            import('@blueking/ai-blueking/dist/vue2/style.css'),
          ]);
          if (!this.visible) return; // 组件加载完成前已关闭，不再挂载
          this.messageTools = [{
            id: LOCATE_LOG_TOOL,
            name: this.$t('定位到报错日志行'),
            icon: h('i', { class: 'paasng-icon paasng-search' }),
          }];
          this.chatComponent = Vue.extend(ChatBotV2);
        }
        await this.$nextTick();

        chat = this.$refs.chat;
        if (!chat) return;
        await chat.whenReady();
        if (!this.visible || !this.hasLogs) return; // 空日志只展示提示，不自动发送

        const question = this.$t('请结合本次部署日志和阶段状态，诊断部署失败根因并给出修复方案。');
        const deployment = `app_code: ${this.appCode}, module_name: ${this.moduleId}, deployment_id: ${this.deploymentId}`;
        await chat.sendMessage(`${deployment}  ${question}`);
      } catch (error) {
        // SDK 初始化和发送失败通过 error 事件上报。
        if (!chat) this.handleError(error);
      } finally {
        this.isStartingDiagnosis = false;
      }
    },
    close() {
      this.$refs.historyPopover.instance.hide();
      this.visible = false;
      this.$emit('close');
    },
    async loadHistory(loadMore = false) {
      if (!this.visible || this.isLoadingHistory) return;
      this.isLoadingHistory = true;
      try {
        const chat = this.$refs.chat;
        await chat.whenReady();
        if (!this.visible) return;
        const { session } = chat.getChatHelper();
        let append = loadMore;
        do {
          if (append) {
            await session.loadMoreSessions();
          } else {
            await session.getSessions();
          }
          if (!this.visible) return;
          this.historySessions = session.list.value.map(({ sessionCode, sessionName, createdAt }) => ({
            sessionCode,
            sessionName,
            createdAt,
          }));
          this.currentSessionCode = session.current.value.sessionCode;
          this.hasMoreHistory = session.hasMore.value;
          append = true;
          // 名称搜索在本地过滤，继续加载后续页，避免漏掉尚未滚动到的会话。
        } while (this.historySearch.trim() && this.hasMoreHistory);
      } catch (error) {
        this.catchErrorHandler(error);
      } finally {
        this.isLoadingHistory = false;
      }
    },
    async switchSession(sessionCode) {
      this.$refs.historyPopover.instance.hide();
      await this.$refs.chat.switchSession(sessionCode);
    },
    handleHistoryScroll({ target }) {
      if (this.isLoadingHistory || !this.hasMoreHistory) return;
      if (target.scrollHeight - target.scrollTop - target.clientHeight <= 5) {
        this.loadHistory(true);
      }
    },
    finishRequest() {
      this.isSending = false;
    },
    handleError(error) {
      this.finishRequest();
      this.catchErrorHandler(error);
    },
    handleAgentAction(tool) {
      if (tool.id === LOCATE_LOG_TOOL) {
        this.$emit('locate');
      }
    },
  },
};
</script>

<style lang="scss" scoped>
.deploy-ai-advisor {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 0;
  background: #fff;
}

.advisor-header {
  display: flex;
  flex: 0 0 48px;
  align-items: center;
  gap: 8px;
  padding: 0 16px;
  border-bottom: 1px solid #ebeef5;
  color: #313238;

  img {
    width: 24px;
    height: 24px;
  }

  strong {
    white-space: nowrap;
  }
}

.advisor-context {
  overflow: hidden;
  padding: 2px 6px;
  color: #3a84ff;
  background: #edf4ff;
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.advisor-history {
  flex: 0 0 auto;
  margin-left: auto;
}

.advisor-history-button,
.advisor-close {
  flex: 0 0 auto;
  padding: 4px;
  border: 0;
  color: #63656e;
  background: transparent;
  font-size: 12px;
  cursor: pointer;

  &:hover,
  &:focus-visible {
    color: #3a84ff;
  }
}

.advisor-history-button {
  font-size: 16px !important;
}


.advisor-history-button:disabled {
  color: #c4c6cc;
  cursor: not-allowed;
}

.advisor-history-panel {
  width: 280px;
}

.advisor-history-title {
  display: block;
  padding: 8px 16px;
  color: #313238;
  font-size: 14px;
}

.advisor-history-search {
  width: calc(100% - 32px);
  margin: 0 16px 8px;
}

.advisor-history-list {
  overflow-y: auto;
  min-height: 48px;
  max-height: 360px;
}

.advisor-history-time {
  padding: 8px 16px 4px;
  color: #979ba5;
  font-size: 12px;
}

.advisor-history-item {
  display: block;
  overflow: hidden;
  width: 100%;
  padding: 8px 16px;
  border: 0;
  color: #63656e;
  background: transparent;
  text-align: left;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: pointer;

  &:hover,
  &:focus-visible,
  &.active {
    color: #3a84ff;
    background: #e1ecff;
  }

  &:disabled {
    color: #c4c6cc;
    cursor: not-allowed;
  }
}

.advisor-history-empty {
  padding: 12px;
  color: #979ba5;
  text-align: center;
}

.advisor-empty {
  margin: 12px 16px 0;
}

.advisor-chat {
  flex: 1;
  min-width: 0;
  min-height: 0;
  overflow: hidden;
}
</style>

<style lang="scss">
.deploy-ai-history-popover {
  .tippy-tooltip.light-theme {
    padding: 6px 0;
  }

  .tippy-content {
    padding: 0;
  }
}

.deploy-ai-resize-layout {
  flex: 1;
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 0;
  overflow: hidden;

  > .bk-resize-layout-main,
  > .bk-resize-layout-aside {
    height: 100%;
    min-width: 0;
    min-height: 0;
  }

  > .bk-resize-layout-main > * {
    height: 100%;
    min-width: 0;
  }
}

// 拖拽中的上限是 advisorMax。窗口变窄后，已写入的行内宽度靠这里收回来。
.deploy-ai-resize-layout:not(.is-advisor-closed) > .bk-resize-layout-aside {
  max-width: 50%;
}

// disabled 只隐藏拖拽热区，不隐藏代理线和分隔点。
// flex 子项默认 min-width:auto，不强制为 0 时，收起后面板内容仍会把侧栏撑开。
.deploy-ai-resize-layout.is-advisor-closed > .bk-resize-layout-aside {
  width: 0 !important;
  min-width: 0 !important;
  overflow: hidden;
  border: none !important;

  &::after,
  .bk-resize-trigger,
  .bk-resize-proxy {
    display: none;
  }
}
</style>
