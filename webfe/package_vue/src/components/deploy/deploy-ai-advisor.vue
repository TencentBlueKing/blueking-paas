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
      <!-- 错误交给页面统一处理；本期不展示执行情况；挂载时新建会话 -->
      <component
        :is="chatComponent"
        v-if="chatComponent"
        ref="chat"
        :url="agentUrl"
        :message-tools="messageTools"
        :error-toast="false"
        :execution-tab-visible="false"
        always-create-new-session
        @send-message="isSending = true"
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
    };
  },
  computed: {
    contextLabel() {
      const environment = this.environment === 'prod' ? this.$t('生产环境') : this.$t('预发布环境');
      return `${this.moduleId} · ${environment}`;
    },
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
      this.visible = false;
      this.$emit('close');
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
  flex: 0 0 400px;
  flex-direction: column;
  min-height: 0;
  max-width: 50%;
  border-left: 1px solid #e5e8ee;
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

.advisor-close {
  flex: 0 0 auto;
  margin-left: auto;
  padding: 4px;
  border: 0;
  color: #63656e;
  background: transparent;
  font-size: 14px;
  cursor: pointer;

  &:hover,
  &:focus-visible {
    color: #3a84ff;
  }
}

.advisor-empty {
  margin: 12px 16px 0;
}

.advisor-chat {
  flex: 1;
  min-height: 0;
}
</style>
