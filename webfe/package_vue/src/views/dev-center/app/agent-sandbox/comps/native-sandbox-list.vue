<!--
 * TencentBlueKing is pleased to support the open source community by making
 * 蓝鲸智云 - PaaS 平台 (BlueKing - PaaS System) available.
 * Copyright (C) Tencent. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except
 * in compliance with the License. You may obtain a copy of the License at
 *
 *     http://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under
 * the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
 * either express or implied. See the License for the specific language governing permissions and
 * limitations under the License.
 *
 * We undertake not to change the open source license (MIT license) applicable
 * to the current version of the project delivered to anyone in the future.
 -->
<template>
  <div class="native-sandboxes">
    <div class="native-toolbar">
      <div class="sandbox-tip">
        <i class="bk-icon icon-info-circle" />
        <span v-bk-overflow-tips class="sandbox-tip-text">
          {{ $t('当前应用关联的 AIDEV 智能体使用的沙箱。') }}
        </span>
      </div>
      <bk-input
        v-model="keyword"
        class="sandbox-search"
        :placeholder="$t('搜索沙箱名称、沙箱 ID、镜像')"
        clearable
        right-icon="bk-icon icon-search"
      />
    </div>
    <bk-table
      ref="table"
      class="native-table"
      v-bkloading="{ isLoading: loading, zIndex: 10 }"
      :data="pagedSandboxes"
      :pagination="pagination"
      :size="tableSize"
      :outer-border="false"
      @filter-change="changeFilters"
      @sort-change="changeSort"
      @page-change="page = $event"
      @page-limit-change="changeLimit"
    >
      <bk-table-column :label="$t('沙箱名称 / ID')" min-width="210">
        <template slot-scope="{ row }">
          <div class="sandbox-name-cell">
            <bk-button text theme="primary" class="sandbox-name" @click="selectedSandbox = row">
              <span v-bk-overflow-tips>{{ row.name }}</span>
            </bk-button>
            <span class="sandbox-uuid">
              <span class="uuid-text" v-bk-overflow-tips>{{ row.uuid }}</span>
              <bk-button text theme="primary" class="copy-uuid" v-copy="row.uuid">
                <i class="paasng-icon paasng-general-copy" :title="$t('复制')" />
              </bk-button>
            </span>
          </div>
        </template>
      </bk-table-column>
      <bk-table-column
        v-for="column in visibleColumns"
        :key="column.id"
        :prop="column.id"
        :column-key="column.id"
        :label="column.label"
        :width="column.width"
        :min-width="column.minWidth"
        :filters="column.filters"
        :filtered-value="filters[column.id] ? [filters[column.id]] : []"
        :filter-multiple="false"
        :sortable="column.sortable"
        :class-name="column.id === 'snapshot' ? 'sandbox-image-column' : ''"
      >
        <template slot-scope="{ row }">
          <span v-if="column.id === 'status'">
            <span :class="['native-state-dot', row.status]" />{{ row.statusLabel }}
          </span>
          <span v-else-if="column.id === 'workload_type'">{{ row.runtimeLabel }}</span>
          <span
            v-else-if="column.id === 'snapshot'"
            v-bk-tooltips="{ content: row.snapshot, disabled: !row.snapshot }"
            class="sandbox-image"
          ><span class="sandbox-image-head">{{ row.imageHead }}</span><span
            v-if="row.imageTail"
            class="sandbox-image-tail"
          >{{ row.imageTail }}</span></span>
          <span v-else-if="column.id === 'resources'">{{ row.resources }}</span>
          <span
            v-else-if="column.id === 'policy'"
            v-bk-tooltips="row.policyTooltip"
            :class="['native-policy', { 'is-idle': row.policy === 'idle' }]"
          >{{ row.policyLabel }}</span>
          <span v-else-if="row[column.id]" v-bk-tooltips="formatAbsoluteTime(row[column.id])">
            {{ formatRelativeTime(row[column.id]) }}
          </span>
          <span v-else>--</span>
        </template>
      </bk-table-column>
      <bk-table-column :label="$t('操作')" fixed="right" width="108">
        <template slot-scope="{ row }">
          <span v-bk-tooltips="row.consoleTooltip">
            <bk-button
              text
              theme="primary"
              :disabled="row.status !== 'running' || opening"
              @click="openWebConsole(row)"
            >WebConsole</bk-button>
          </span>
        </template>
      </bk-table-column>
      <bk-table-column type="setting" fixed="right" width="42">
        <bk-table-setting-content
          :fields="columns"
          :selected="visibleColumns"
          :size="tableSize"
          @setting-change="changeSettings"
        />
      </bk-table-column>
      <div slot="empty">
        <table-empty
          v-if="sandboxes !== null"
          :is-error="loadError"
          :condition="hasFilters"
          :empty-title="$t('暂无智能体沙箱')"
          :explanation="!loadError && !hasFilters ? $t('与当前应用关联的 AIDEV 智能体使用沙箱后，可在此查看。') : ''"
          @clear-filter="clearFilters"
          @reacquire="loadSandboxes"
        />
      </div>
    </bk-table>
    <native-sandbox-detail
      :sandbox="selectedSandbox"
      :opening="opening"
      @close="selectedSandbox = null"
      @webconsole="openWebConsole"
    />
  </div>
</template>

<script>
import NativeSandboxDetail from './native-sandbox-detail.vue';
import { filterListByKeywordInFields } from '@/common/utils';
import {
  formatAbsoluteTime,
  formatIdleDuration,
  formatRelativeTime,
  getSandboxTimestamp,
  splitSandboxImage,
} from '../format';
import { clampPage, DEFAULT_PAGE_LIMIT, isNil } from '../utils';

const SETTINGS_KEY = 'paas-native-sandbox-table';
const SETTINGS_VERSION = 2;
const DEFAULT_COLUMNS = ['status', 'workload_type', 'snapshot', 'resources', 'policy', 'last_active_at', 'expired_at'];

function getTableSettings() {
  try {
    const settings = JSON.parse(localStorage.getItem(SETTINGS_KEY)) || {};
    // 运行时加入默认列后，旧列配置按新默认列重新展示。
    if (settings.version !== SETTINGS_VERSION) {
      return { size: settings.size };
    }
    return settings;
  } catch {
    return {};
  }
}

function filterOptions(labels) {
  return Object.entries(labels).map(([value, text]) => ({ value, text }));
}

function compareSandboxTime(left, right, direction) {
  const leftTime = getSandboxTimestamp(left);
  const rightTime = getSandboxTimestamp(right);
  if (leftTime === null && rightTime === null) return 0;
  if (leftTime === null) return 1;
  if (rightTime === null) return -1;
  return (leftTime - rightTime) * direction;
}

export default {
  name: 'NativeSandboxList',
  components: { NativeSandboxDetail },
  props: {
    appCode: { type: String, required: true },
  },
  data() {
    const settings = getTableSettings();
    return {
      // 首次请求尚无结果时，不展示空列表文案。
      sandboxes: null,
      loading: false,
      loadError: false,
      requestSequence: 0,
      keyword: '',
      filters: { status: '', workload_type: '', policy: '' },
      sort: { prop: '', order: '' },
      page: 1,
      limit: DEFAULT_PAGE_LIMIT,
      selectedColumnIds: settings.columns || DEFAULT_COLUMNS,
      tableSize: settings.size || 'medium',
      selectedSandbox: null,
      opening: false,
    };
  },
  computed: {
    statusLabels() {
      return {
        running: this.$t('运行中'),
        pending: this.$t('启动中'),
        stopped: this.$t('已停止'),
        err_creating: this.$t('创建失败'),
        err_deleting: this.$t('删除失败'),
        deleted: this.$t('已删除'),
      };
    },
    runtimeLabels() {
      return { default: this.$t('普通 Pod'), sandbox_instance: 'SandboxInstance' };
    },
    columns() {
      return [
        { id: 'status', label: this.$t('状态'), width: 105, filters: filterOptions(this.statusLabels) },
        { id: 'workload_type', label: this.$t('运行时'), width: 120, filters: filterOptions(this.runtimeLabels) },
        { id: 'snapshot', label: this.$t('镜像'), minWidth: 140 },
        { id: 'resources', label: this.$t('资源规格'), width: 120 },
        {
          id: 'policy',
          label: this.$t('回收策略'),
          width: 145,
          filters: filterOptions({ idle: this.$t('闲置回收'), fixed: this.$t('固定 TTL') }),
        },
        { id: 'created', label: this.$t('创建时间'), width: 115 },
        { id: 'last_active_at', label: this.$t('最后活跃'), width: 128, sortable: 'custom' },
        { id: 'expired_at', label: this.$t('过期时间'), width: 128, sortable: 'custom' },
      ];
    },
    visibleColumns() {
      return this.columns.filter(column => this.selectedColumnIds.includes(column.id));
    },
    // 接口的 name 只支持精确匹配，跨字段搜索和回收策略筛选在前端完成。
    requestParams() {
      const { status, workload_type: workloadType } = this.filters;
      const params = {};
      if (status) params.status = status;
      if (workloadType) params.workload_type = workloadType;
      return params;
    },
    hasFilters() {
      return !!this.keyword.trim() || Object.values(this.filters).some(Boolean);
    },
    filteredSandboxes() {
      if (this.sandboxes === null) return [];
      const { policy } = this.filters;
      const rows = policy ? this.sandboxes.filter(row => row.policy === policy) : this.sandboxes;
      return filterListByKeywordInFields(rows, this.keyword.trim(), ['name', 'uuid', 'snapshot']);
    },
    // 列表在前端分页，排序必须先作用在完整筛选结果上。
    sortedSandboxes() {
      const { prop, order } = this.sort;
      if (!prop || !order) return this.filteredSandboxes;
      const direction = order === 'ascending' ? 1 : -1;
      return [...this.filteredSandboxes].sort((left, right) => compareSandboxTime(left[prop], right[prop], direction));
    },
    pagedSandboxes() {
      const start = (this.page - 1) * this.limit;
      return this.sortedSandboxes.slice(start, start + this.limit);
    },
    pagination() {
      return {
        current: this.page,
        limit: this.limit,
        limitList: [10, 20, 50, 100],
        count: this.filteredSandboxes.length,
        showTotalCount: true,
      };
    },
  },
  watch: {
    requestParams: { immediate: true, handler: 'loadSandboxes' },
    keyword() {
      this.page = 1;
    },
  },
  beforeDestroy() {
    this.requestSequence += 1;
    this.opening = false;
  },
  methods: {
    formatAbsoluteTime,
    formatRelativeTime,
    formatSandbox(row) {
      const idle = !isNil(row.idle_timeout_seconds);
      const duration = idle ? formatIdleDuration(row.idle_timeout_seconds) : '';
      const imageParts = splitSandboxImage(row.snapshot);
      return {
        ...row,
        statusLabel: this.statusLabels[row.status],
        runtimeLabel: this.runtimeLabels[row.workload_type] || '--',
        imageHead: imageParts.head,
        imageTail: imageParts.tail,
        resources: this.$t('{cpu} 核 / {memory} GB', { cpu: Number(row.cpu), memory: Number(row.memory) }),
        policy: idle ? 'idle' : 'fixed',
        policyLabel: idle ? this.$t('闲置 {duration} 回收', { duration }) : this.$t('固定 TTL'),
        policyTooltip: idle
          ? this.$t('最后一次活跃后超过 {duration} 无调用将自动回收；有新操作时，过期时间会自动顺延', { duration })
          : this.$t('自创建起达到过期时间后将自动回收；过期时间固定不变'),
        consoleTooltip: {
          content: this.$t('仅运行中的沙箱支持打开 WebConsole'),
          disabled: row.status === 'running',
        },
      };
    },
    async loadSandboxes() {
      this.requestSequence += 1;
      const sequence = this.requestSequence;
      this.loading = true;
      try {
        const result = await this.$store.dispatch('agentSandbox/listNativeSandboxes', {
          appCode: this.appCode,
          params: this.requestParams,
        });
        if (sequence !== this.requestSequence) return;
        if (!Array.isArray(result)) {
          // HTTP 层已处理 401 并返回空对象，保留当前列表，避免重复提示。
          if (result && typeof result === 'object' && !Object.keys(result).length) return;
          throw new Error(this.$t('加载失败，请重试'));
        }
        this.loadError = false;
        this.sandboxes = result.map(this.formatSandbox);
        this.page = clampPage(this.page, this.filteredSandboxes.length, this.limit);
        if (this.selectedSandbox) {
          const current = this.sandboxes.find(row => row.uuid === this.selectedSandbox.uuid);
          // 刷新后记录已不在当前结果中时关闭详情，避免继续展示过期状态。
          this.selectedSandbox = current || null;
        }
      } catch (error) {
        if (sequence !== this.requestSequence) return;
        this.sandboxes = [];
        this.loadError = true;
        this.catchErrorHandler(error);
      } finally {
        if (sequence === this.requestSequence) this.loading = false;
      }
    },
    changeLimit(limit) {
      this.limit = limit;
      this.page = 1;
    },
    changeFilters(fields) {
      Object.entries(fields).forEach(([key, values]) => {
        this.filters[key] = values[0] || '';
      });
      this.page = 1;
    },
    changeSort({ prop, order }) {
      this.sort = { prop: order ? prop : '', order: order || '' };
      this.page = 1;
    },
    clearFilters() {
      // 异常重试也会触发 clear-filter，此时应保留原查询条件。
      if (this.loadError) return;
      this.keyword = '';
      this.changeFilters({ status: [], workload_type: [], policy: [] });
      this.$refs.table.clearFilter();
    },
    changeSettings({ fields, size }) {
      this.selectedColumnIds = fields.map(field => field.id);
      this.tableSize = size;
      Object.keys(this.filters).forEach((key) => {
        if (this.filters[key] && !this.selectedColumnIds.includes(key)) {
          this.changeFilters({ [key]: [] });
        }
      });
      if (this.sort.prop && !this.selectedColumnIds.includes(this.sort.prop)) {
        // clearSort 不会触发 sort-change，需要同步清空本地排序状态。
        this.changeSort({});
        this.$refs.table.clearSort();
      }
      localStorage.setItem(SETTINGS_KEY, JSON.stringify({
        columns: this.selectedColumnIds,
        size,
        version: SETTINGS_VERSION,
      }));
    },
    async openWebConsole(row) {
      if (row.status !== 'running' || this.opening) return;
      this.opening = true;
      try {
        const result = await this.$store.dispatch('agentSandbox/openNativeWebConsole', {
          appCode: this.appCode,
          uuid: row.uuid,
        });
        if (this.opening && result.web_console_url) {
          window.open(result.web_console_url, '_blank', 'noopener,noreferrer');
        }
      } catch (error) {
        if (!this.opening) return;
        if (error.status === 409 && error.code === 'AGENT_SANDBOX_NOT_RUNNING') {
          this.$paasMessage({
            theme: 'warning',
            message: this.$t('该沙箱当前未处于运行中状态，无法打开 WebConsole，已为您刷新列表'),
          });
          await this.loadSandboxes();
        } else {
          this.catchErrorHandler(error);
          if (error.status === 404) await this.loadSandboxes();
        }
      } finally {
        this.opening = false;
      }
    },
  },
};
</script>

<style lang="scss" scoped>
.native-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: nowrap;
  gap: 16px;
  margin: 0 0 16px;
}
.sandbox-tip {
  display: flex;
  align-items: center;
  flex: 1 1 auto;
  gap: 6px;
  min-width: 0;
  color: #63656e;
  font-size: 12px;
  line-height: 20px;
  .bk-icon {
    flex: 0 0 auto;
    color: #979ba5;
    font-size: 14px;
  }
  .sandbox-tip-text {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
}
.sandbox-search {
  flex: 0 0 auto;
  width: 340px;
  max-width: 100%;
  min-width: 0;
}
.native-table {
  /deep/ .bk-button-text {
    font-size: 12px;
  }
  /deep/ td .cell {
    word-break: normal;
  }
  /deep/ td.sandbox-image-column .cell {
    display: block;
    overflow: hidden;
    -webkit-line-clamp: unset;
  }
  &.bk-table-small /deep/ td .cell {
    -webkit-line-clamp: 2;
  }
  &.bk-table-medium /deep/ td {
    height: 56px;
  }
  // 固定右侧列补丁默认背景（#f5f7fa）与表头（#fafbfd）不一致，设置图标右侧会露出色块
  /deep/ .bk-table-fixed-right-patch {
    background-color: #fafbfd;
    border-bottom: none;
  }
  // 空数据时表格本身没有底边，固定列容器自带的底边会在右下角露出半截线
  /deep/ .bk-table-fixed-right {
    border-bottom: none;
  }
}
.sandbox-name-cell {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  line-height: 22px;
}
.sandbox-name {
  max-width: 100%;
  span {
    display: block;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
}
.sandbox-uuid {
  display: flex;
  align-items: center;
  max-width: 100%;
  color: #979ba5;
  .uuid-text {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .copy-uuid {
    flex: none;
    margin-left: 6px;
    opacity: 0;
  }
  &:hover .copy-uuid,
  &:focus-within .copy-uuid {
    opacity: 1;
  }
}
.sandbox-image {
  display: flex;
  align-items: center;
  width: 100%;
  max-width: 100%;
  min-width: 0;
  overflow: hidden;
  line-height: 18px;
  white-space: nowrap;
}
.sandbox-image-head {
  flex: 0 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.sandbox-image-tail {
  flex: none;
  max-width: 50%;
  overflow: hidden;
  text-overflow: ellipsis;
}
.native-sandboxes /deep/ .native-state-dot {
  display: inline-block;
  width: 8px;
  height: 8px;
  margin-right: 6px;
  border-radius: 50%;
  background: #979ba5;
  &.running {
    background: #2dcb56;
  }
  &.pending {
    background: #ff9c01;
  }
  &.err_creating,
  &.err_deleting {
    background: #ea3636;
  }
}
.native-sandboxes /deep/ .native-policy {
  display: inline-block;
  padding: 0 8px;
  color: #63656e;
  line-height: 22px;
  word-break: keep-all;
  white-space: normal;
  background: #f0f1f5;
  border-radius: 2px;
  &.is-idle {
    color: #3a84ff;
    background: #edf4ff;
  }
}
</style>
