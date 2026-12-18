<template>
  <paas-content-loader
    :is-loading="isLoading"
    placeholder="table-loading"
    :loader-props="{ operationCount: 1 }"
    :offset-top="0"
    :offset-left="-8"
    class="deploy-history m20"
  >
    <bk-form form-type="inline">
      <bk-form-item
        :label="$t('环境')"
        style="vertical-align: top"
      >
        <bk-select
          v-model="choosedEnv"
          style="width: 150px"
          :clearable="false"
          @change="getDeployHistory(1)"
        >
          <bk-option
            v-for="(option, index) in envList"
            :id="option.id"
            :key="index"
            :name="option.text"
          />
        </bk-select>
      </bk-form-item>
      <bk-form-item
        :label="$t('操作人')"
        style="vertical-align: top"
      >
        <user
          v-model="personnelSelectorList"
          style="width: 350px"
          :placeholder="$t('请选择')"
          :multiple="false"
          @change="getDeployHistory(1)"
        />
      </bk-form-item>
    </bk-form>
    <bk-table
      v-bkloading="{ isLoading: isPageLoading }"
      class="mt15 ps-history-list"
      :data="historyList"
      :outer-border="false"
      :size="'small'"
      :pagination="pagination"
      @row-click="handleShowLog($event)"
      @page-limit-change="handlePageLimitChange"
      @page-change="handlePageChange"
    >
      <div slot="empty">
        <table-empty
          :condition="{ personnelSelectorList, choosedEnv: choosedEnv !== 'all' }"
          :is-error="isTableError"
          @reacquire="getDeployHistory"
          @clear-filter="clearFilter"
        />
      </div>
      <bk-table-column
        :label="$t('部署环境')"
        prop="name"
        :render-header="$renderHeader"
      >
        <template slot-scope="props">
          <span v-if="props.row.environment === 'stag'"> {{ $t('预发布环境') }} </span>
          <span v-else> {{ $t('生产环境') }} </span>
        </template>
      </bk-table-column>
      <bk-table-column
        width="150"
        :label="$t('分支')"
        prop="name"
        :show-overflow-tooltip="false"
      >
        <template slot-scope="{ row }">
          <span
            v-bk-tooltips="getBranchTooltips(row)"
            class="text-ellipsis"
            v-dashed
          >
            {{ row.name || '--' }}
          </span>
        </template>
      </bk-table-column>
      <bk-table-column
        :label="$t('版本')"
        prop="revision"
        :show-overflow-tooltip="true"
      />
      <bk-table-column
        :label="$t('操作人')"
        prop="operator.username"
        :render-header="$renderHeader"
      />
      <bk-table-column
        :label="$t('类型')"
        prop="operation_act"
        :render-header="$renderHeader"
      />
      <bk-table-column
        :label="$t('耗时')"
        :render-header="$renderHeader"
      >
        <template slot-scope="{ row }">
          {{ computedDeployTime(row) }}
        </template>
      </bk-table-column>
      <bk-table-column :label="$t('结果')">
        <template slot-scope="{ row }">
          <div v-if="row.status === 'successful'">
            <span class="g-dot-default successful mr5" />
            {{ $t('成功') }}
          </div>
          <div v-else-if="row.status === 'failed'">
            <span class="g-dot-default failed mr5" />
            {{ $t('失败') }}
          </div>
          <div v-else-if="row.status === 'interrupted'">
            <span class="g-dot-default not_deployed mr5" /> {{ $t('中断') }}
          </div>
          <div v-else-if="row.status === 'pending' && row.operation_type === 'online'">
            <round-loading class="mr5" /> {{ $t('部署中') }}
          </div>
          <div v-else-if="row.status === 'pending' && row.operation_type === 'offline'">
            <span class="g-dot-default not_deployed mr5" /> {{ $t('下架中') }}
          </div>
        </template>
      </bk-table-column>
      <bk-table-column
        width="180"
        :label="$t('操作时间')"
        prop="created"
      />
    </bk-table>

    <!-- 顾问展开后加宽，避免日志区被挤没 -->
    <bk-sideslider
      :width="showAiAdvisor ? 'min(1320px, calc(100vw - 32px))' : 920"
      :is-show.sync="historySideslider.isShow"
      :quick-close="true"
      @hidden="handleLogHidden"
    >
      <div
        slot="header"
        class="flex-row align-items-center justify-content-between gap-12"
      >
        <div
          class="text-ellipsis"
          v-bk-overflow-tips
        >
          {{ historySideslider.title }}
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
        v-bkloading="{ isLoading: isLogLoading || isTimelineLoading, opacity: 1 }"
        class="deploy-detail"
      >
        <!-- advisorVisible 只控制面板。侧栏加宽用 showAiAdvisor，切换记录时两者不必一起关。 -->
        <bk-resize-layout
          v-if="!(isLogLoading || isTimelineLoading)"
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
            slot="main"
            class="deploy-history-main"
          >
            <deploy-timeline
              v-if="timeLineList.length"
              :list="timeLineList"
              :disabled="true"
              class="mt20 ml15 mr15"
              style="min-width: 250px"
            />
            <div
              class="paas-log-box"
              :class="{ 'with-ai-diagnosis': canDiagnose }"
            >
              <div
                v-if="isMatchedSolutionsFound || canDiagnose"
                class="wrapper danger"
              >
                <div class="fl">
                  <span class="paasng-icon paasng-info-circle-shape" />
                </div>
                <section class="failure-summary">
                  <div>
                    <p class="deploy-pending-text">
                      {{ $t('部署失败') }}
                    </p>
                    <p
                      v-if="isMatchedSolutionsFound"
                      class="deploy-text-wrapper"
                    >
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
                    </p>
                  </div>
                  <!-- 日志请求失败时不可诊断；空日志仍可打开后手动提问 -->
                  <deploy-ai-button
                    v-if="canDiagnose"
                    :disabled="logLoadFailed"
                    @click="openDeployDiagnosis"
                  />
                </section>
              </div>
              <bk-alert
                v-else
                style="margin: -20px -20px 10px -20px; border-radius: 0"
                type="warning"
                :title="$t('仅展示准备阶段、构建阶段日志')"
              />
              <log-display
                v-if="canDiagnose"
                ref="deployLog"
                :content="curDeployLog"
                :ansi-content="rawDeployLog"
                interactive
              />
              <pre
                v-else
                v-dompurify-html="curDeployLog"
              />
            </div>
          </div>
          <!-- 按部署 ID 重建会话，避免沿用上一条记录的诊断 -->
          <deploy-ai-advisor
            v-if="historySideslider.isShow && canDiagnose"
            slot="aside"
            :key="currentDeployment.deployment_id"
            ref="deployAiAdvisor"
            :app-code="appCode"
            :module-id="curModuleId"
            :environment="currentDeployment.environment"
            :deployment-id="currentDeployment.deployment_id"
            :has-logs="Boolean(rawDeployLog.trim())"
            @open="handleAdvisorOpen"
            @close="handleAdvisorClose"
            @locate="locateLogLine"
          />
        </bk-resize-layout>
      </div>
    </bk-sideslider>
  </paas-content-loader>
</template>

<script>
import appBaseMixin from '@/mixins/app-base-mixin';
import deployTimeline from './comps/deploy-timeline';
import user from '@/components/user';
import { deployAiAgentUrl } from '@/common/deploy-ai';
import DeployAiAdvisor from '@/components/deploy/deploy-ai-advisor.vue';
import deployAiResizeMixin from '@/components/deploy/deploy-ai-resize-mixin';
import DeployAiButton from '@/components/deploy/deploy-ai-button.vue';
import LogDisplay from '@/components/log-display';

export default {
  components: {
    user,
    deployTimeline,
    DeployAiAdvisor,
    DeployAiButton,
    LogDisplay,
  },
  mixins: [appBaseMixin, deployAiResizeMixin],
  data() {
    return {
      choosedEnv: 'all',
      historyList: [],
      curDeployLog: '',
      rawDeployLog: '',
      currentDeployment: null,
      showAiAdvisor: false,
      logLoadFailed: false,
      logDetail: '',
      isLoading: true,
      isPageLoading: true,
      isLogLoading: false,
      isTimelineLoading: false,
      ansiUp: null,
      personnelSelectorList: [],
      pagination: {
        current: 1,
        count: 0,
        limit: 10,
      },
      envList: [
        {
          id: 'all',
          text: this.$t('全部'),
        },
        {
          id: 'prod',
          text: this.$t('生产环境'),
        },
        {
          id: 'stag',
          text: this.$t('预发布环境'),
        },
      ],
      timeLineList: [],
      historySideslider: {
        title: '',
        isShow: false,
      },
      errorTips: {},
      isTableError: false,
      logExportUrl: '',
    };
  },
  computed: {
    isMatchedSolutionsFound() {
      return this.errorTips.matched_solutions_found;
    },
    // 未配置 Agent，或当前不是失败的部署记录时不展示。下架日志没有 currentDeployment。
    canDiagnose() {
      return Boolean(deployAiAgentUrl) && this.currentDeployment?.status === 'failed';
    },
  },
  watch: {
    // 只收起面板，侧栏宽度留给 showAiAdvisor。
    'currentDeployment.deployment_id'() {
      this.advisorVisible = false;
    },
    canDiagnose(value) {
      if (!value) this.advisorVisible = false;
    },
    $route(to, from) {
      // 只去掉 diagnose 时不重新拉列表，避免打断已经开始的自动诊断
      if (to.path === from.path && to.query.deployId === from.query.deployId
        && from.query.diagnose === '1' && !to.query.diagnose) {
        return;
      }
      this.isLoading = true;
      this.getDeployHistory();
    },
  },
  created() {
    this.isLoading = true;
    this.getDeployHistory();
  },
  mounted() {
    const AU = require('ansi_up');
    // eslint-disable-next-line
    this.ansiUp = new AU.default();
  },
  methods: {
    handleAdvisorOpen() {
      // 同时加宽侧栏和展开面板。收起面板不一定把侧栏缩回去。
      this.showAiAdvisor = true;
      this.advisorVisible = true;
    },
    handleAdvisorClose() {
      this.showAiAdvisor = false;
      this.advisorVisible = false;
    },
    updateValue(curVal) {
      curVal ? (this.personnelSelectorList = curVal) : (this.personnelSelectorList = '');
    },

    computedDeployTime(payload) {
      if (!payload.deployment) {
        return '--';
      }

      if (!payload.deployment.complete_time || !payload.deployment.start_time) {
        return '--';
      }

      const start = new Date(payload.deployment.start_time).getTime();
      const end = new Date(payload.deployment.complete_time).getTime();
      const interval = (end - start) / 1000;

      if (!interval) {
        return `< 1${this.$t('秒')}`;
      }

      return this.getDisplayTime(interval);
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
        return `<script 1${this.$t('秒')}`;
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

    getBranchTooltips(row) {
      const branchText = `${this.$t('部署分支：')}${row.name || '--'}`;
      const repoText = `${this.$t('仓库地址：')}${row.url || '--'}`;
      return {
        allowHTML: true,
        boundary: 'window',
        content: `${branchText}<br>${repoText}`,
      };
    },

    /**
     * 获取部署记录
     */
    async getDeployHistory(page = 1) {
      this.isPageLoading = true;
      const curPage = page || this.pagination.current;
      const pageParams = {
        limit: this.pagination.limit,
        offset: this.pagination.limit * (curPage - 1),
      };
      if (this.choosedEnv !== 'all') {
        pageParams.environment = this.choosedEnv;
      }

      if (this.personnelSelectorList.length) {
        pageParams.operator = this.personnelSelectorList[0];
      }

      try {
        const res = await this.$store.dispatch('deploy/getDeployHistory', {
          appCode: this.appCode,
          moduleId: this.curModuleId,
          pageParams,
        });

        const reg = RegExp('^[a-z0-9]{40}$');
        res.results.forEach((operation) => {
          if (operation.operation_type === 'offline') {
            operation.logDetail = operation.offline_operation.log;
            operation.operation_act = this.$t('下架');
            operation.environment = operation.offline_operation.environment;

            operation.name = operation.offline_operation.repo.name;
            operation.revision = operation.offline_operation.repo.revision;
            operation.url = operation.offline_operation.repo.url;

            if (reg.test(operation.offline_operation.repo.revision)) {
              operation.revision = operation.offline_operation.repo.revision.substring(0, 8);
            }
          } else {
            operation.deployment_id = operation.deployment.deployment_id;
            operation.environment = operation.deployment.environment;
            operation.logDetail = '';
            operation.operation_act = this.$t('部署');

            operation.name = operation.deployment.repo.name;
            operation.revision = operation.deployment.repo.revision;
            operation.url = operation.deployment.repo.url;

            if (reg.test(operation.deployment.repo.revision)) {
              operation.revision = operation.deployment.repo.revision.substring(0, 8);
            }
          }
        });
        this.historyList = res.results;
        this.pagination.count = res.count;

        const { deployId, diagnose, ...query } = this.$route.query;
        if (deployId) {
          const autoDiagnose = Boolean(deployAiAgentUrl) && diagnose === '1';
          let recordItem = this.historyList.find(item => item.deployment_id === deployId);
          if (autoDiagnose) {
            // 消费诊断意图，刷新页面或切换筛选时只按部署 ID 查看日志。
            await this.$router.replace({ query: { ...query, deployId } });
            if (!recordItem) {
              recordItem = await this.getLatestStagDeployment(deployId);
            }
          }
          if (recordItem) {
            this.handleShowLog(recordItem, autoDiagnose);
          }
        }
        this.isTableError = false;
      } catch (e) {
        this.isTableError = true;
        this.$paasMessage({
          theme: 'error',
          message: e.detail || e.message,
        });
      } finally {
        this.isLoading = false;
        this.isPageLoading = false;
      }
    },

    handlePageLimitChange(limit) {
      this.pagination.limit = limit;
      this.pagination.current = 1;
      this.getDeployHistory(this.pagination.current);
    },

    handlePageChange(newPage) {
      this.pagination.current = newPage;
      this.getDeployHistory(newPage);
    },

    /**
     * 当前页找不到目标时，用最新一条预发布部署核对部署 ID。
     */
    async getLatestStagDeployment(deployId) {
      const { results } = await this.$store.dispatch('deploy/getDeployHistory', {
        appCode: this.appCode,
        moduleId: this.curModuleId,
        pageParams: { environment: 'stag', limit: 1, offset: 0 },
      });
      const [operation] = results;
      if (operation?.operation_type === 'online' && operation.deployment.deployment_id === deployId) {
        return {
          ...operation,
          deployment_id: deployId,
          environment: operation.deployment.environment,
          name: operation.deployment.repo.name,
        };
      }
      return null;
    },

    async handleShowLog(row, autoDiagnose = false) {
      if (this.isTimelineLoading || this.isLogLoading) {
        return;
      }

      this.timeLineList = [];
      this.curDeployLog = '';
      this.rawDeployLog = '';
      this.errorTips = {};
      this.logLoadFailed = false;
      this.showAiAdvisor = false;
      this.advisorVisible = false;
      this.currentDeployment = row.operation_type === 'online' ? row : null;
      const operator = row.operator.username;
      const time = row.created;
      if (row.operation_type === 'offline') {
        const title = `${row.environment === 'prod' ? this.$t('生产环境') : this.$t('预发布环境')}${this.$t('下架日志')} (${operator}${this.$t('于')}${time}${this.$t('下架')}`;
        this.historySideslider.title = title;
        this.curDeployLog = row.logDetail;
        this.historySideslider.isShow = true;
        return;
      }

      const branch = row.name;
      this.historySideslider.title = `${
        row.environment === 'prod' ? this.$t('生产环境') : this.$t('预发布环境')
      }${this.$t('部署日志')} (${operator}${this.$t('于')}${time}${this.$t('部署')}${branch}${this.$t('分支')})`;
      this.historySideslider.isShow = true;
      const [timelineLoaded] = await Promise.all([this.getDeployTimeline(row), this.getDeployLog(row)]);
      // 阶段和日志都就绪后才自动诊断。日志请求失败时留给手动入口。
      if (autoDiagnose && row.environment === 'stag' && timelineLoaded && !this.logLoadFailed) {
        await this.$nextTick();
        this.openDeployDiagnosis();
      }
    },

    handleLogHidden() {
      this.errorTips = {};
      this.showAiAdvisor = false;
      this.advisorVisible = false;
    },

    openDeployDiagnosis() {
      this.$refs.deployAiAdvisor?.open();
    },

    locateLogLine() {
      this.$refs.deployLog?.locate();
    },

    async getDeployTimeline(params) {
      if (this.isTimelineLoading) {
        return false;
      }

      this.isTimelineLoading = true;
      try {
        const res = await this.$store.dispatch('deploy/getDeployTimeline', {
          appCode: this.appCode,
          moduleId: this.curModuleId,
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
        return true;
      } catch (e) {
        this.timeLineList = [];
        this.catchErrorHandler(e);
        return false;
      } finally {
        this.isTimelineLoading = false;
      }
    },

    async getDeployLog(params) {
      if (this.isLogLoading) {
        return false;
      }
      this.isLogLoading = true;
      this.logExportUrl = `${BACKEND_URL}/api/bkapps/applications/${this.appCode}/modules/${
        params.module_name || params.moduleName
      }/deployments/${params.deployment_id}/logs/export`;
      try {
        const res = await this.$store.dispatch('deploy/getDeployLog', {
          appCode: this.appCode,
          moduleId: this.curModuleId,
          env: params.environment,
          deployId: params.deployment_id,
        });
        this.rawDeployLog = res.logs || '';
        this.curDeployLog = this.ansiUp ? this.ansiUp.ansi_to_html(this.rawDeployLog) : this.rawDeployLog;
        this.errorTips = Object.assign({}, res.error_tips);
      } catch (e) {
        this.curDeployLog = '';
        this.logLoadFailed = true;
        this.catchErrorHandler(e);
      } finally {
        this.isLogLoading = false;
      }
    },

    clearFilter() {
      this.choosedEnv = 'all';
      this.personnelSelectorList = [];
      this.getDeployHistory();
    },
    handleExportLog() {
      window.open(this.logExportUrl, '_blank');
    },
  },
};
</script>

<style lang="scss" scoped>
.deploy-history {
  min-height: 500px !important;
}
.wrapper {
  margin: -20px -20px 10px;
  height: 64px;
  background: #f5f6fa;
  line-height: 64px;
  padding: 0 20px;

  &::after {
    display: block;
    clear: both;
    content: '';
    font-size: 0;
    height: 0;
    visibility: hidden;
  }

  &.default-box {
    padding: 11px 12px 11px 20px;
    height: auto;
    line-height: 16px;
    .span {
      height: 16px;
    }
  }

  &.not-deploy {
    height: 42px;
    line-height: 42px;
  }

  &.primary {
    background: #e1ecff;
    color: #979ba5;
  }

  &.warning {
    background: #fff4e2;
    border-color: #ffdfac;

    .paasng-icon {
      color: #fe9f07;
    }
  }

  &.danger {
    background: #ffecec;
    color: #979ba5;

    .paasng-icon {
      color: #eb3635;
      position: relative;
      top: 4px;
      font-size: 32px;
    }
  }

  &.success {
    background: #e7fcfa;
    color: #979ba5;

    .paasng-icon {
      position: relative;
      top: 4px;
      color: #3fc06d;
      font-size: 32px;
    }
  }
  .deploy-pending-text {
    position: relative;
    top: 5px;
    font-size: 14px;
    color: #313238;
    font-weight: 500;
    line-height: 32px;
  }
  .deploy-text-wrapper {
    position: relative;
    top: -5px;
    line-height: 32px;
    font-size: 12px;
    .branch-text,
    .version-text,
    .time-text {
      font-size: 12px;
      color: #63656e;
      opacity: 0.9;
    }
    .branch-text,
    .version-text {
      margin-right: 30px;
    }
  }
}

.deploy-detail {
  height: 100%;

  .failure-summary {
    position: relative;
    margin-left: 50px;
  }

  .with-ai-diagnosis {
    display: flex;
    flex-direction: column;
    min-width: 0;
    padding-right: 0;
    padding-bottom: 0;
    overflow: hidden;

    .wrapper {
      flex: none;
      height: auto;
      min-height: 64px;
      margin-right: 0;
    }

    .failure-summary {
      display: flex;
      align-items: center;
      justify-content: space-between;
      min-height: 64px;
      gap: 12px;
    }

    .log-display {
      padding: 0 20px 20px 0;
    }
  }

  /deep/ .paas-deploy-log-wrapper {
    height: 100%;
  }
}

.deploy-history-main {
  display: flex;
  min-width: 0;
  height: 100%;
}
</style>
