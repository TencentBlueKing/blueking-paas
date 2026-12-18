<template>
  <bk-sideslider
    :width="isAiAdvisorOpen ? 'min(1320px, calc(100vw - 40px))' : 920"
    :is-show.sync="historySideslider.isShow"
    :quick-close="true"
    ext-cls="deploy-history-sideslider"
    @hidden="handleSidesliderHidden"
  >
    <div
      slot="header"
      class="deploy-header"
    >
      <div
        class="text-ellipsis"
        v-bk-overflow-tips
      >
        <template v-if="isMultiTenantDisplayMode">
          <span>{{ historySideslider.titlePrefix }}</span>
          <UserDisplay :value="historySideslider.operator" />
          <span>{{ historySideslider.titleSuffix }}</span>
        </template>
        <span v-else>{{ historySideslider.title }}</span>
      </div>
      <bk-button
        class="flex-shrink-0"
        size="small"
        @click="handleExportLog"
      >
        {{ $t('下载日志') }}
      </bk-button>
    </div>
    <div
      slot="content"
      v-bkloading="{ isLoading: isLogLoading || isTimelineLoading || isDebugStatusLoading, opacity: 1 }"
      class="deploy-log-layout"
    >
      <!-- advisorVisible 只控制面板。侧栏加宽用 isAiAdvisorOpen，切换记录时两者不必一起关。 -->
      <bk-resize-layout
        ref="aiResizeLayout"
        ext-cls="deploy-ai-resize-layout"
        placement="right"
        :initial-divide="advisorVisible ? 400 : 0"
        :min="320"
        :max="advisorMax"
        :border="false"
        :immediate="true"
        :disabled="!advisorVisible"
        :class="{ 'is-advisor-closed': !advisorVisible }"
      >
        <div
          v-if="!(isLogLoading || isTimelineLoading || isDebugStatusLoading)"
          slot="main"
          class="deploy-detail"
        >
          <!-- 部署状态栏 -->
          <deploy-status-bar
            v-if="isDeployOperation"
            :app-code="appCode"
            :module-id="moduleId"
            :deployment="currentDeployment"
            :possible-reason="errorTips.possible_reason"
            :show-debug-action="isBuildDebugEnabled"
            :debug-available="isBuildDebugAvailable"
            :debug-disabled="!currentDeployment.isLatestDeployment"
            @redeploy="handleRedeploy"
            @back="handleBack"
          >
            <deploy-ai-button
              v-if="canDiagnoseDeployment"
              slot="before-actions"
              @click="$refs.deployAiAdvisor.open()"
            />
          </deploy-status-bar>
          <div class="deploy-log-content">
            <deploy-timeline
              v-if="timeLineList.length"
              :list="timeLineList"
              :disabled="true"
              style="min-width: 250px; margin-right: 24px"
            />
            <div class="paas-log-box">
              <deploy-status-bar
                v-if="!isDeployOperation && isMatchedSolutionsFound"
                :deployment="{ status: 'failed' }"
                :show-actions="false"
                class="legacy-error-summary"
              >
                <template slot="description">
                  <span class="reason mr5">{{ errorTips.possible_reason }}</span>
                  <span
                    v-for="(help, index) in errorTips.helpers"
                    :key="index"
                  >
                    <a
                      :href="help.link"
                      target="_blank"
                      class="mr10"
                    >
                      {{ help.text }}
                    </a>
                  </span>
                </template>
              </deploy-status-bar>
              <bk-alert
                v-else-if="!isMatchedSolutionsFound"
                class="log-stage-alert"
                type="warning"
                :title="$t('仅展示准备阶段、构建阶段日志')"
              />
              <log-display
                ref="logDisplay"
                :content="curDeployLog"
                :ansi-content="rawDeployLog || ''"
                :interactive="canDiagnoseDeployment && hasDeployLogs"
              />
            </div>
          </div>
        </div>
        <!-- 按部署 ID 重建会话，避免沿用上一条记录的诊断 -->
        <deploy-ai-advisor
          v-if="canDiagnoseDeployment && historySideslider.isShow"
          slot="aside"
          :key="currentDeployment.deployment_id"
          ref="deployAiAdvisor"
          :app-code="appCode"
          :module-id="currentDeployment.moduleName || moduleId"
          :environment="currentDeployment.environment"
          :deployment-id="currentDeployment.deployment_id"
          :has-logs="hasDeployLogs"
          @open="handleAdvisorOpen"
          @close="handleAdvisorClose"
          @locate="$refs.logDisplay.locate()"
        />
      </bk-resize-layout>
    </div>
  </bk-sideslider>
</template>

<script>
import deployTimeline from './deploy-timeline';
import DeployStatusBar from './deploy-status-bar.vue';
import DeployAiAdvisor from './deploy-ai-advisor.vue';
import DeployAiButton from './deploy-ai-button.vue';
import { deployAiAgentUrl } from '@/common/deploy-ai';
import LogDisplay from '@/components/log-display';
import UserDisplay from '@/components/user/user-display.vue';
import deployAiResizeMixin from './deploy-ai-resize-mixin';
import { mapGetters } from 'vuex';

export default {
  components: {
    deployTimeline,
    DeployStatusBar,
    DeployAiAdvisor,
    DeployAiButton,
    LogDisplay,
    UserDisplay,
  },
  mixins: [deployAiResizeMixin],
  props: {
    appCode: {
      type: [String, Number],
      default: '',
    },
    moduleId: {
      type: [String, Number],
      default: '',
    },
    // 仅云原生部署历史传入。镜像构建等调用方保持关闭。
    enableAiAdvisor: {
      type: Boolean,
      default: false,
    },
  },

  data() {
    return {
      isLogLoading: false,
      isTimelineLoading: false,
      isDebugStatusLoading: false,
      isBuildDebugEnabled: false,
      isBuildDebugAvailable: false,
      ansiUp: null,
      curDeployLog: '',
      rawDeployLog: null,
      isAiAdvisorOpen: false,
      timeLineList: [],
      historySideslider: {
        title: '',
        titlePrefix: '',
        titleSuffix: '',
        operator: '',
        isShow: false,
      },
      errorTips: {},
      logExportUrl: '',
      currentDeployment: {},
    };
  },

  computed: {
    isMatchedSolutionsFound() {
      return this.errorTips.matched_solutions_found;
    },
    isDeployOperation() {
      return this.currentDeployment.operation_type === 'online';
    },
    // rawDeployLog 为 null 表示日志未返回或请求失败，空字符串才是空日志
    canDiagnoseDeployment() {
      return !!deployAiAgentUrl
        && this.enableAiAdvisor
        && this.isDeployOperation
        && this.currentDeployment.status === 'failed'
        && this.rawDeployLog !== null;
    },
    // 空日志仍展示入口，打开后只提示并保留手动输入
    hasDeployLogs() {
      return !!this.rawDeployLog?.trim();
    },
    ...mapGetters(['isMultiTenantDisplayMode']),
  },

  watch: {
    // 只收起面板，侧栏宽度留给 isAiAdvisorOpen。
    'currentDeployment.deployment_id'() {
      this.advisorVisible = false;
    },
    canDiagnoseDeployment(value) {
      if (!value) this.advisorVisible = false;
    },
  },

  mounted() {
    // eslint-disable-next-line no-undef
    const AU = require('ansi_up');
    this.ansiUp = new AU.default();
  },

  methods: {
    handleAdvisorOpen() {
      // 同时加宽侧栏和展开面板。收起面板不一定把侧栏缩回去。
      this.isAiAdvisorOpen = true;
      this.advisorVisible = true;
    },

    handleAdvisorClose() {
      this.isAiAdvisorOpen = false;
      this.advisorVisible = false;
    },

    /**
     * 获取部署阶段详情
     */
    async getDeployTimeline(params) {
      if (this.isTimelineLoading) {
        return false;
      }

      this.isTimelineLoading = true;
      try {
        const res = await this.$store.dispatch('deploy/getDeployTimeline', {
          appCode: this.appCode,
          moduleId: this.moduleId || params.moduleName,
          env: params.environment,
          deployId: params.deployment_id,
        });
        const timeLineList = [];
        res.forEach((stageItem) => {
          timeLineList.push({
            tag: stageItem.display_name,
            content: this.computedDeployTimelineTime(stageItem.start_time, stageItem.complete_time),
            status: stageItem.status || 'default',
            stage: stageItem.type,
          });

          stageItem.steps.forEach((stepItem) => {
            timeLineList.push({
              tag: stepItem.display_name,
              content: this.computedDeployTimelineTime(stepItem.start_time, stepItem.complete_time),
              status: stepItem.status || 'default',
              parentStage: stageItem.type,
            });
          });
        });
        this.timeLineList = timeLineList;
      } catch (e) {
        this.timeLineList = [];
      } finally {
        this.isTimelineLoading = false;
      }
    },

    /**
     * 获取部署日志
     */
    async getDeployLog(params) {
      if (this.isLogLoading) {
        return false;
      }
      this.isLogLoading = true;
      const moduleId = params.moduleName || this.moduleId;
      this.logExportUrl = `${BACKEND_URL}/api/bkapps/applications/${this.appCode}/modules/${moduleId}/deployments/${params.deployment_id}/logs/export`;
      try {
        const res = await this.$store.dispatch('deploy/getDeployLog', {
          appCode: this.appCode,
          moduleId: params.moduleName || this.moduleId,
          deployId: params.deployment_id,
        });
        const logs = res.logs || '';
        // 失败部署保留原文供逐行识别。请求失败时不赋值，维持 null，不当作空日志。
        this.rawDeployLog = this.enableAiAdvisor && params.status === 'failed' ? logs : null;
        const logContent = logs === '\n' ? this.$t('暂无日志') : logs;
        this.curDeployLog = this.ansiUp ? this.ansiUp.ansi_to_html(logContent) : logContent;
        this.errorTips = Object.assign({}, res.error_tips);
      } catch (e) {
        this.curDeployLog = '';
        this.$paasMessage({
          theme: 'error',
          message: e.detail || e.message,
        });
      } finally {
        this.isLogLoading = false;
      }
    },

    /**
     * 获取构建调试开启状态
     */
    async getBuildDebugEnabled(params) {
      this.isDebugStatusLoading = true;
      this.isBuildDebugEnabled = false;
      this.isBuildDebugAvailable = false;
      try {
        const res = await this.$store.dispatch('deploy/getBuildDebugStatus', {
          appCode: this.appCode,
          moduleId: params.moduleName || this.moduleId,
          deployId: params.deployment_id,
        });
        // 旧部署的构建容器会被后续部署覆盖，保留禁用入口说明失效原因
        this.isBuildDebugEnabled = !!res.enabled || !params.isLatestDeployment;
        this.isBuildDebugAvailable = !!res.available && params.isLatestDeployment;
      } catch (e) {
        this.catchErrorHandler(e);
      } finally {
        this.isDebugStatusLoading = false;
      }
    },

    computedDeployTimelineTime(startTime, endTime) {
      if (!startTime || !endTime) {
        return '--';
      }

      const start = new Date(startTime).getTime() / 1000;
      const end = new Date(endTime).getTime() / 1000;
      const interval = Math.ceil(end - start);

      if (!interval) {
        return `< 1${this.$t('秒')}`;
      }

      return this.getDisplayTime(interval);
    },

    getDisplayTime(payload) {
      let theTime = payload;
      if (theTime < 1) {
        return `< 1${this.$t('秒')}`;
      }
      let middle = 0;
      let hour = 0;

      if (theTime > 60) {
        middle = parseInt(theTime / 60, 10);
        theTime = parseInt(theTime % 60, 10);
        if (middle > 60) {
          hour = parseInt(middle / 60, 10);
          middle = parseInt(middle % 60, 10);
        }
      }

      let result = '';

      if (theTime > 0) {
        result = `${theTime}${this.$t('秒')}`;
      }
      if (middle > 0) {
        result = `${middle}${this.$t('分')}${result}`;
      }
      if (hour > 0) {
        result = `${hour}${this.$t('时')}${result}`;
      }

      return result;
    },

    /**
     * 构建环境显示文本
     * @param {string} environment - 环境类型 (prod/stag)
     * @returns {string} 环境显示文本
     */
    getEnvironmentText(environment) {
      return environment === 'prod' ? this.$t('生产环境') : this.$t('预发布环境');
    },

    /**
     * 构建日志标题信息
     * @param {Object} params - 参数对象
     * @param {string} params.moduleName - 模块名称
     * @param {string} params.environment - 环境类型
     * @param {string} params.operator - 操作者
     * @param {string} params.time - 操作时间
     * @param {string} params.logType - 日志类型 ('deploy' | 'offline')
     * @returns {Object} 包含标题信息的对象
     */
    buildLogTitleInfo({ moduleName, environment, operator, time, logType }) {
      const envText = this.getEnvironmentText(environment);

      if (logType === 'offline') {
        return {
          title: `${moduleName} ${this.$t('模块')}${envText}${this.$t('下架日志')} (${operator}${this.$t('于')}${time}${this.$t('下架')})`,
          titlePrefix: `${moduleName} ${this.$t('模块')}${envText}${this.$t('下架日志')} (`,
          titleSuffix: `${this.$t('于')}${time}${this.$t('下架')})`,
          operator,
        };
      }
      return {
        title: `${moduleName} ${this.$t('模块')}${envText}${this.$t('部署日志')} ${operator}${this.$t('于')}${time}${this.$t('部署')}`,
        titlePrefix: `${moduleName} ${this.$t('模块')}${envText}${this.$t('部署日志')} `,
        titleSuffix: `${this.$t('于')}${time}${this.$t('部署')}`,
        operator,
      };
    },

    /**
     * 设置侧边栏标题
     * @param {Object} titleInfo - 标题信息对象
     */
    setSidesliderTitle(titleInfo) {
      this.historySideslider.title = titleInfo.title;
      this.historySideslider.titlePrefix = titleInfo.titlePrefix;
      this.historySideslider.titleSuffix = titleInfo.titleSuffix;
      this.historySideslider.operator = titleInfo.operator;
    },

    handleRedeploy(deployment) {
      this.historySideslider.isShow = false;
      this.$emit('redeploy', deployment);
    },

    handleBack() {
      this.historySideslider.isShow = false;
    },

    handleSidesliderHidden() {
      this.errorTips = {};
      this.currentDeployment = {};
      this.isAiAdvisorOpen = false;
      this.advisorVisible = false;
      this.isBuildDebugEnabled = false;
      this.isBuildDebugAvailable = false;
    },

    handleShowLog(row) {
      this.timeLineList = [];
      this.curDeployLog = '';
      this.isBuildDebugEnabled = false;
      this.isBuildDebugAvailable = false;
      if (this.isTimelineLoading || this.isLogLoading || this.isDebugStatusLoading) {
        return false;
      }
      this.currentDeployment = row;
      this.rawDeployLog = null;

      const { operator, created: time, moduleName, environment, operation_type: operationType } = row;

      // 构建标题信息
      const titleInfo = this.buildLogTitleInfo({
        moduleName,
        environment,
        operator: operator.username,
        time,
        logType: operationType,
      });

      this.setSidesliderTitle(titleInfo);

      if (operationType === 'offline') {
        this.curDeployLog = row.logDetail;
      } else {
        if (row.status === 'failed') {
          this.getBuildDebugEnabled(row);
        }
        this.getDeployTimeline(row);
        this.getDeployLog(row);
      }
      this.historySideslider.isShow = true;
    },

    /** 构建详情 */
    handleShowBuildLog(row) {
      this.timeLineList = [];
      this.curDeployLog = '';
      this.isBuildDebugEnabled = false;
      this.isBuildDebugAvailable = false;
      this.currentDeployment = {};
      if (this.isTimelineLoading || this.isLogLoading || this.isDebugStatusLoading) {
        return false;
      }

      this.historySideslider.title = this.$t('构建详情');
      if (row.operation_type === 'offline') {
        this.curDeployLog = row.logDetail;
      } else {
        this.getDeployTimeline(row);
        this.getDeployLog(row);
      }
      this.historySideslider.isShow = true;
    },

    handleExportLog() {
      window.open(this.logExportUrl, '_blank');
    },
  },
};
</script>

<style lang="scss" scoped>
.deploy-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.deploy-history-sideslider :deep(.bk-sideslider-content) {
  overflow: unset;
}
.deploy-log-layout {
  display: flex;
  height: 100%;
}
.deploy-detail {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
  height: 100%;
  padding: 20px 24px;

  /deep/ .paas-deploy-log-wrapper {
    height: 100%;
  }

  .deploy-log-content {
    display: flex;
    flex: 1;
    min-height: 0;

    .paas-log-box {
      display: flex;
      flex-direction: column;
      min-width: 0;
      padding: 0;
      overflow: hidden;
      gap: 10px;
      background: #fff;
    }

    .log-stage-alert {
      flex-shrink: 0;
      border-radius: 0;
    }

    .legacy-error-summary {
      flex-shrink: 0;
    }
  }
}
</style>
