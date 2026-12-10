<template>
  <div class="mcp-server-container">
    <div class="flex-row justify-content-between mb-16">
      <bk-button
        theme="primary"
        :disabled="!selectionList.length"
        @click="handleShowApplyDialog('batch')"
      >
        {{ $t('批量申请') }}
      </bk-button>
      <bk-input
        v-model="searchQuery"
        style="width: 400px"
        :placeholder="$t('请输入 MCP Server 名称或描述')"
        :clearable="true"
        :right-icon="'bk-icon icon-search'"
        @clear="handleSearch"
        @right-icon-click="handleSearch"
      ></bk-input>
    </div>
    <bk-table
      ref="mcpServerTable"
      :data="mcpServerList"
      :size="'small'"
      :pagination="pagination"
      :shift-multi-checked="true"
      row-key="mcp_server.id"
      v-bkloading="{ isLoading: isLoading, zIndex: 10 }"
      @page-change="handlePageChange"
      @page-limit-change="handlePageLimitChange"
      @selection-change="handleSelectionChange"
      @filter-change="handleFilterChange"
    >
      <div slot="empty">
        <table-empty
          :condition="{ search: searchQuery, filters: { headerFilterField } }"
          :is-error="isTableError"
          @reacquire="fetchList(id)"
          @clear-filter="clearFilterKey"
        />
      </div>
      <bk-table-column
        type="selection"
        width="60"
        :selectable="selectable"
        :reserve-selection="true"
      ></bk-table-column>
      <bk-table-column
        v-for="column in columns"
        v-bind="column"
        :label="$t(column.label)"
        :key="column.prop"
        :show-overflow-tooltip="column.prop !== 'name'"
      >
        <template slot-scope="{ row }">
          <!-- 状态 -->
          <span v-if="column.prop === 'permission.status'">
            <round-loading
              v-if="row.permission?.status === 'pending'"
              ext-cls="applying"
            />
            <!-- eslint-disable max-len -- Preserve the complete translation key. -->
            <span
              v-else
              :class="['dot-icon', 'paasng-icon', row.permission?.status]"
            />
            <span
              v-bk-tooltips="{
                content: `${$t('请联系{n}负责人审批：', { n: ' MCP Server ' })} ${row.permission?.handled_by?.join(
                  '，'
                )}`,
                disabled: !row.permission?.handled_by?.length || row.permission?.status !== 'pending',
              }"
            >
              {{ $t(MCP_SERVER_STATUS[row.permission?.status]) || '--' }}
            </span>
            <bk-button
              v-if="row.permission?.status === 'pending' && row.permission?.approval_url"
              theme="primary"
              text
              class="ml-6"
              @click="handleCopyApprovalUrl(row.permission?.approval_url)"
            >
              <i class="paasng-icon paasng-link"></i>
              {{ $t('复制审批链接') }}
            </bk-button>
          </span>
          <!-- 名称 -->
          <component
            v-else-if="column.prop === 'name'"
            :is="row.mcp_server?.doc_link ? 'a' : 'div'"
            :href="row.mcp_server?.doc_link"
            :target="row.mcp_server?.doc_link ? '_blank' : undefined"
            class="name-cell"
          >
            <span
              class="text-ellipsis"
              v-bk-overflow-tips
              v-dompurify-html="highlight(getDisplayName(row))"
            ></span>
            <bk-tag
              v-if="row.mcp_server?.is_official"
              theme="success"
              class="official-tag"
            >
              {{ $t('官方') }}
            </bk-tag>
            <span
              v-if="row.mcp_server?.oauth2_public_client_enabled"
              v-bk-tooltips="{
                content: $t(
                  '该 MCP Server 已开启 OAuth2 公开客户端模式。在 Cursor、CodeBuddy 等工具中通过 OAuth 授权使用时，无需在此申请权限，授权完成后即可使用；仅在需要以当前应用的 ID / 密钥调用该 MCP 时，才需申请权限。'
                ),
              }"
              class="oauth2-public-client-icon"
            >
              <i class="paasng-icon paasng-cc-lang"></i>
            </span>
            <!-- eslint-enable max-len -->
          </component>
          <span v-else-if="column.prop === 'description'">
            <span v-dompurify-html="highlight(row.mcp_server?.description || '--')"></span>
          </span>
          <template v-else>
            {{ row.mcp_server?.[column.prop] || '--' }}
          </template>
        </template>
      </bk-table-column>
      <bk-table-column
        :label="$t('操作')"
        width="120"
      >
        <template slot-scope="{ row }">
          <bk-button
            theme="primary"
            text
            :disabled="row.applyDisabled"
            @click="handleShowApplyDialog('single', row)"
          >
            <span
              v-bk-tooltips="{
                content: $t(row.applyTips),
                disabled: !row.applyDisabled || !row.applyTips,
              }"
            >
              {{ $t('申请') }}
            </span>
          </bk-button>
        </template>
      </bk-table-column>
    </bk-table>

    <!-- 申请权限弹窗 -->
    <BatchDialog
      :show.sync="applyDialog.visiable"
      :title="applyDialog.title"
      :rows="applyDialog.rows"
      :app-code="appCode"
      :api-type="'mcp-service'"
      :is-apply-time="false"
      @on-apply="handleSuccessApply"
      @after-leave="handleAfterLeave"
    />
  </div>
</template>

<script>
import BatchDialog from './batch-apply-dialog';
import { filterListByKeywordInFields, paginationFun } from '@/common/utils';
import { MCP_SERVER_STATUS } from '@/common/constants';
import { debounce } from 'lodash';
import { copy } from '@/common/tools';
import { updateHeaderCheckboxState } from './table-utils';

export default {
  name: 'McpServer',
  components: {
    BatchDialog,
  },
  props: {
    appCode: {
      type: String,
      required: true,
    },
  },
  data() {
    return {
      isLoading: false,
      // 全量数据
      allMcpServerList: [],
      mcpServerList: [],
      selectionList: [],
      pagination: {
        current: 1,
        count: 0,
        limit: 10,
      },
      searchQuery: '',
      // 表头筛选字段
      headerFilterField: '',
      applyDialog: {
        visiable: false,
        title: '',
        rows: [],
      },
      isTableError: false,
      MCP_SERVER_STATUS,
      statusFilters: Object.keys(MCP_SERVER_STATUS).map(key => ({
        text: this.$t(MCP_SERVER_STATUS[key]),
        value: key,
      })),
    };
  },
  computed: {
    columns() {
      return [
        {
          label: '名称',
          prop: 'name',
        },
        {
          label: '描述',
          prop: 'description',
        },
        {
          label: '工具数',
          prop: 'tools_count',
        },
        {
          label: '状态',
          prop: 'permission.status',
          filters: this.statusFilters,
          'filter-multiple': false,
          'column-key': 'status',
        },
      ];
    },
  },
  watch: {
    searchQuery(newVal) {
      if (newVal.trim() === '') {
        this.pagination.current = 1;
        this.setTableData(this.allMcpServerList, this.pagination.current, this.pagination.limit);
      } else {
        this.debouncedHandleSearch();
      }
    },
    headerFilterField() {
      this.pagination.current = 1;
      const filteredData = this.getFilteredData();
      this.setTableData(filteredData, this.pagination.current, this.pagination.limit);
    },
  },
  created() {
    this.debouncedHandleSearch = debounce(this.handleSearch, 300);
    this.getMcpServerList();
  },
  beforeDestroy() {
    // 清理防抖函数
    if (this.debouncedHandleSearch) {
      this.debouncedHandleSearch.cancel();
    }
  },
  methods: {
    // 设置表格数据
    setTableData(data, page, limit) {
      const { pageData = [] } = paginationFun(data, page, limit);
      this.mcpServerList = pageData;
      this.pagination.count = data?.length || 0;
    },

    // 获取 MCP Server 列表（前端分页）
    async getMcpServerList() {
      this.isLoading = true;
      try {
        const results = await this.$store.dispatch('cloudApi/getMcpServerList', {
          appCode: this.appCode,
        });
        const disabledTips = {
          pending: this.$t('权限申请中'),
          approved: this.$t('已有权限，无需申请'),
          owned: this.$t('已有权限，无需申请'),
        };
        const mcpServers = results.map(item => ({
          ...item,
          applyDisabled: item?.permission?.action !== 'apply',
          applyTips: disabledTips[item?.permission?.status] || '',
        }));
        this.setTableData(mcpServers, this.pagination.current, this.pagination.limit);
        // 全量数据
        this.allMcpServerList = mcpServers;
        this.isTableError = false;
      } catch (e) {
        this.isTableError = true;
        this.catchErrorHandler(e);
      } finally {
        this.isLoading = false;
        this.$emit('data-ready');
      }
    },

    selectable(row) {
      return row.permission?.action === 'apply';
    },

    clearFilterKey() {
      this.searchQuery = '';
      this.pagination.current = 1;
      this.setTableData(this.allMcpServerList, this.pagination.current, this.pagination.limit);
    },

    // 获取过滤后的数据（根据搜索条件）
    getFilteredData() {
      const keywordFilteredData = filterListByKeywordInFields(this.allMcpServerList, this.searchQuery, [
        'mcp_server.title',
        'mcp_server.name',
        'mcp_server.description',
      ]);

      if (!this.headerFilterField) {
        return keywordFilteredData;
      }

      // 表头状态过滤
      return keywordFilteredData.filter(item => item.permission?.status === this.headerFilterField);
    },

    // 分页处理
    handlePageChange(page) {
      this.pagination.current = page;
      const filteredData = this.getFilteredData();
      this.setTableData(filteredData, page, this.pagination.limit);
      this.syncHeaderCheckbox();
    },

    // 页容量变化
    handlePageLimitChange(limit) {
      this.pagination.current = 1;
      this.pagination.limit = limit;
      const filteredData = this.getFilteredData();
      this.setTableData(filteredData, this.pagination.current, limit);
      this.syncHeaderCheckbox();
    },

    // 选择变化
    handleSelectionChange(selection) {
      this.selectionList = selection;
      this.syncHeaderCheckbox();
    },

    // 同步表头勾选框状态
    syncHeaderCheckbox() {
      this.$nextTick(() => {
        updateHeaderCheckboxState({
          tableRef: this.$refs.mcpServerTable,
          tableData: this.mcpServerList,
          selectedList: this.selectionList,
          selectable: this.selectable,
          rowKey: 'mcp_server.id',
        });
      });
    },

    // 表头筛选
    handleFilterChange(filds) {
      if (filds.status) {
        this.headerFilterField = filds.status.length ? filds.status[0] : '';
      }
    },

    // 搜索处理
    handleSearch() {
      this.pagination.current = 1;
      const filteredData = this.getFilteredData();
      this.setTableData(filteredData, this.pagination.current, this.pagination.limit);
    },

    // 格式化申请选择数据
    formatData(type, row) {
      const formatRow = row => ({
        id: row.mcp_server?.id,
        name: row.mcp_server?.name,
        description: row.mcp_server?.description,
        oauth2_public_client_enabled: row.mcp_server?.oauth2_public_client_enabled,
        status: row.permission?.status,
        expires_in: row.permission?.expires_in,
      });
      if (type === 'single') {
        return [formatRow(row)];
      } if (type === 'batch') {
        return this.selectionList.map(item => formatRow(item));
      }
    },

    // 显示申请权限弹窗
    handleShowApplyDialog(type, row = {}) {
      this.applyDialog.rows = this.formatData(type, row);
      this.applyDialog.visiable = true;
      this.applyDialog.title = '申请权限';
    },

    // 申请成功
    handleSuccessApply() {
      this.applyDialog.visiable = false;
      // 取消table勾选
      this.$refs.mcpServerTable.clearSelection();
      this.selectionList = [];
      this.getMcpServerList();
    },

    handleAfterLeave() {
      this.applyDialog.visiable = false;
    },

    // 复制审批链接
    handleCopyApprovalUrl(url) {
      if (!url) return;
      copy(url, this);
    },

    // 获取展示名称：title (name)
    getDisplayName(row) {
      const mcp = row.mcp_server || {};
      return `${mcp.title || '--'} (${mcp.name || '--'})`;
    },

    // 搜索关键词高亮
    highlight(text) {
      const keyword = this.searchQuery;
      if (!keyword || !text) return text;
      const escapeRegExp = str => str.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      const escapedKeyword = escapeRegExp(keyword);
      const regex = new RegExp(`(${escapedKeyword})`, 'gi');
      return text.replace(regex, '<marked>$1</marked>');
    },
  },
};
</script>

<style lang="scss" scoped>
.mcp-server-container {
  .dot-icon {
    display: inline-block;
    margin-right: 4px;
    width: 8px;
    height: 8px;
    background: #f0f1f5;
    border: 1px solid #c3c5ca;
    border-radius: 50%;
    &.rejected {
      background: #ffdddd;
      border-color: #ea3636;
    }
    &.approved,
    &.owned {
      background: #cbf0da;
      border-color: #2caf5e;
    }
  }
  .name-cell {
    display: flex;
    align-items: center;
    min-width: 0;
    .text-ellipsis {
      flex: 0 1 auto;
      min-width: 0;
      max-width: 100%;
    }
  }
  .official-tag {
    flex-shrink: 0;
    margin-left: 8px;
  }
  .oauth2-public-client-icon {
    margin-left: 8px;
    font-size: 14px;
    color: #3a84ff;
  }
}
</style>
