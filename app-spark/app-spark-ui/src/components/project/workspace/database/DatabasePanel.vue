<template>
  <div class="database-view" role="tabpanel" aria-label="数据库">
    <div
      class="db-stage"
      :class="{ 'db-stage--env': panelView === 'env' }"
    >
      <div
        v-if="addon && loadError"
        class="db-refresh-alert"
        role="alert"
      >
        <AppIcon name="alert-triangle" class="db-refresh-alert__icon" />
        <span class="db-refresh-alert__text">
          状态刷新失败：{{ loadError }}（当前展示的可能是之前的缓存状态）
        </span>
        <button
          type="button"
          class="db-refresh-alert__retry"
          :disabled="refreshing"
          @click="refresh"
        >
          {{ refreshing ? '重试中…' : '重试' }}
        </button>
      </div>

      <DatabaseStatusCard
        v-if="panelView === 'loading'"
        kind="loading"
      />

      <DatabaseStatusCard
        v-else-if="panelView === 'load-error'"
        kind="error"
        title="获取数据库状态失败"
        :description="loadError || '请检查网络后重试。'"
        :retrying="refreshing"
        @retry="refresh"
      />

      <DatabaseStatusCard
        v-else-if="panelView === 'unavailable'"
        kind="unavailable"
        title="数据库信息暂不可用"
        description="查询开发者中心失败或凭据不完整，请稍后重试。"
        :retrying="refreshing"
        @retry="refresh"
      />

      <DatabaseOnboarding
        v-else-if="panelView === 'onboarding'"
        :creating="previewCreating"
        :chat-disabled-reason="chatDisabledReason"
        @create="handleCreateDatabase"
      />

      <template v-else-if="addon">
        <div class="db-env-bar">
          <div class="db-env" role="tablist" aria-label="数据库环境">
            <button
              type="button"
              role="tab"
              class="db-env__btn"
              :class="{ 'is-on': activeEnv === 'preview' }"
              :aria-selected="activeEnv === 'preview'"
              @click="switchEnv('preview')"
            >
              预览环境
            </button>
            <span
              v-bk-tooltips="{
                content: MYSQL_PROD_DISABLED_TIP,
                disabled: prodAccessible,
              }"
              class="db-env__wrap"
              :class="{ 'is-disabled': !prodAccessible }"
            >
              <button
                type="button"
                role="tab"
                class="db-env__btn"
                :class="{ 'is-on': activeEnv === 'prod' }"
                :aria-selected="activeEnv === 'prod'"
                :disabled="!prodAccessible"
                @click="switchEnv('prod')"
              >
                <span>正式环境</span>
                <span
                  v-if="prodDot"
                  class="db-env__dot"
                  :class="`is-${prodDot}`"
                  aria-hidden="true"
                />
              </button>
            </span>
          </div>
        </div>

        <div v-if="envBodyView === 'credentials'" class="db-grid">
          <DatabaseCredentialsCard
            :connection="currentConnection"
            :password-visible="showPassword[activeEnv]"
            @toggle-password="showPassword[activeEnv] = !showPassword[activeEnv]"
          />
          <DatabaseQuickActionsCard
            :env="activeEnv"
            :chat-disabled-reason="chatDisabledReason"
            @clear-data="handleClearData"
            @report-migration="handleReportMigration"
          />
        </div>

        <DatabaseOnboarding
          v-else-if="envBodyView === 'onboarding'"
          compact
          :creating="previewCreating"
          :chat-disabled-reason="chatDisabledReason"
          @create="handleCreateDatabase"
        />

        <DatabaseStatusCard
          v-else-if="envBodyView === 'prod-not-provisioned'"
          kind="prod-not-provisioned"
          :is-publishing="isPublishing"
          @publish-now="$emit('open-publish')"
        />

        <DatabaseStatusCard
          v-else
          kind="unavailable"
          :title="activeEnv === 'prod' ? '正式环境数据库信息暂不可用' : '预览环境数据库信息暂不可用'"
          description="查询开发者中心失败或凭据不完整，请稍后重试。"
          :retrying="refreshing"
          @retry="refresh"
        />
      </template>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, reactive, ref, toRef, watch } from 'vue';
import { storeToRefs } from 'pinia';
import {
  MYSQL_CLEAR_DATA_PROMPT,
  MYSQL_CREATE_PROMPT,
  MYSQL_PROD_DISABLED_TIP,
  MYSQL_REPORT_MIGRATION_PROMPT,
  canAccessProdEnv,
  getProdTabDot,
  isPreviewCreating,
  resolveMysqlEnvBodyView,
  resolveMysqlPanelView,
} from '@/common/mysql-addon';
import type { MysqlEnv } from '@/common/mysql-addon';
import AppIcon from '@/components/AppIcon.vue';
import { useMysqlAddon } from '@/composables/use-mysql-addon';
import type { PublicationTask } from '@/http/types';
import { useModelCatalogStore } from '@/store/model-catalog';
import { useProjectStore } from '@/store/project';
import DatabaseCredentialsCard from './DatabaseCredentialsCard.vue';
import DatabaseOnboarding from './DatabaseOnboarding.vue';
import DatabaseQuickActionsCard from './DatabaseQuickActionsCard.vue';
import DatabaseStatusCard from './DatabaseStatusCard.vue';

const props = withDefaults(defineProps<{
  active: boolean;
  isPublishing?: boolean;
  publicationTask?: PublicationTask | null;
}>(), {
  isPublishing: false,
  publicationTask: null,
});

defineEmits<{
  (e: 'open-publish'): void;
}>();

const projectStore = useProjectStore();
const modelCatalogStore = useModelCatalogStore();
const {
  projectId,
  status: projectStatus,
  busy,
  isLive,
  viewingArchive,
  conversationNumber,
} = storeToRefs(projectStore);

const activeRef = toRef(props, 'active');
const {
  addon,
  loading,
  refreshing,
  loadError,
  awaitingCreation,
  refresh,
  syncAfterChatTurn,
  markCreationRequested,
  clearCreationRequested,
} = useMysqlAddon(projectId, activeRef);

const activeEnv = ref<MysqlEnv>('preview');
const showPassword = reactive<Record<MysqlEnv, boolean>>({
  preview: false,
  prod: false,
});

const panelView = computed(() => resolveMysqlPanelView(addon.value, {
  loading: loading.value,
  loadError: loadError.value,
}));

const prodAccessible = computed(() => canAccessProdEnv(addon.value));
const prodDot = computed(() => getProdTabDot(addon.value));
const previewCreating = computed(() => isPreviewCreating(addon.value, awaitingCreation.value));

const envBodyView = computed(() => {
  if (!addon.value) return 'unavailable';
  return resolveMysqlEnvBodyView(addon.value, activeEnv.value);
});

const currentConnection = computed(() => (
  activeEnv.value === 'prod' ? addon.value!.prod : addon.value!.preview
));

const chatDisabledReason = computed(() => {
  if (!conversationNumber.value) return '正在准备会话…';
  if (viewingArchive.value || !isLive.value) return '请先返回当前会话';
  if (busy.value) return 'AI 执行中';
  return '';
});

watch(projectId, () => {
  activeEnv.value = 'preview';
  showPassword.preview = false;
  showPassword.prod = false;
});

watch(prodAccessible, (accessible) => {
  if (!accessible && activeEnv.value === 'prod') {
    activeEnv.value = 'preview';
  }
});

// 对话一轮回复结束时（如 AI 调用了 enable_mysql），自动同步一次最新数据库状态。
watch(projectStatus, (next, prev) => {
  if (!prev || prev === 'idle' || next !== 'idle' || !projectId.value) return;
  if (!props.active && !awaitingCreation.value) return;
  void syncAfterChatTurn();
});

// 发布或下架任务完成时刷新，确保正式环境状态（如 not_published / not_provisioned -> active）及时更新。
watch(() => props.publicationTask, (next, prev) => {
  if (prev && !next && props.active && projectId.value) {
    void refresh();
  }
});

const sendDatabasePrompt = (prompt: string, onRejected?: () => void) => {
  if (chatDisabledReason.value) return;
  void projectStore.sendMessage(
    prompt,
    [],
    modelCatalogStore.requestModelId,
    onRejected ? { onRejected } : undefined,
  );
};

const handleCreateDatabase = () => {
  if (previewCreating.value || chatDisabledReason.value) return;
  markCreationRequested();
  sendDatabasePrompt(MYSQL_CREATE_PROMPT, () => {
    clearCreationRequested();
  });
};

const handleClearData = () => {
  sendDatabasePrompt(MYSQL_CLEAR_DATA_PROMPT);
};

const handleReportMigration = () => {
  sendDatabasePrompt(MYSQL_REPORT_MIGRATION_PROMPT);
};

// 切换环境时实时刷新一次接口，确保带短时效鉴权 token 的 admin_url 保持最新。
const switchEnv = (nextEnv: MysqlEnv) => {
  if (nextEnv === 'prod' && !prodAccessible.value) return;
  if (activeEnv.value === nextEnv) return;
  activeEnv.value = nextEnv;
  if (props.active && projectId.value) {
    void refresh();
  }
};
</script>

<style lang="postcss" scoped>
.database-view {
  flex: 1;
  min-width: 0;
  min-height: 0;
  overflow-y: auto;
  background: #fafbfd;
}

.db-stage {
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  width: 100%;
  max-width: 880px;
  min-height: 100%;
  margin: 0 auto;
  padding: 36px 28px 48px;
}

.db-stage:not(.db-stage--env) {
  justify-content: center;
}

.db-stage--env {
  padding-top: 24px;
}

.db-refresh-alert {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 16px;
  padding: 10px 14px;
  color: #9f2d2d;
  font-size: 13px;
  line-height: 1.5;
  background: #fff5f5;
  border: 1px solid #ffd6d6;
  border-radius: 10px;
}

.db-refresh-alert__icon {
  flex-shrink: 0;
  color: var(--danger);
  font-size: 15px;
}

.db-refresh-alert__text {
  flex: 1;
  min-width: 0;
}

.db-refresh-alert__retry {
  flex-shrink: 0;
  height: 26px;
  padding: 0 10px;
  color: var(--danger);
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  background: #fff;
  border: 1px solid #f7bcbc;
  border-radius: 6px;
  transition: background-color 120ms ease, border-color 120ms ease;
}

.db-refresh-alert__retry:hover:not(:disabled) {
  background: #ffecec;
  border-color: #ef9a9a;
}

.db-refresh-alert__retry:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.db-refresh-alert__retry:focus-visible {
  outline: 2px solid var(--accent-focus);
  outline-offset: 2px;
}

.db-env-bar {
  display: flex;
  align-items: center;
  margin-bottom: 20px;
}

.db-env {
  display: inline-flex;
  align-items: center;
  padding: 3px;
  background: #eef1f6;
  border-radius: 10px;
}

.db-env__wrap {
  display: inline-flex;
}

.db-env__wrap.is-disabled {
  cursor: not-allowed;
}

.db-env__wrap.is-disabled .db-env__btn {
  pointer-events: none;
}

.db-env__btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 14px;
  color: var(--muted);
  font-size: 13px;
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  background: transparent;
  border: 0;
  border-radius: 8px;
  transition: color 120ms ease, background-color 120ms ease, box-shadow 120ms ease;
}

.db-env__btn:hover:not(:disabled):not(.is-on) {
  color: var(--ink);
}

.db-env__btn.is-on {
  color: var(--ink);
  font-weight: 600;
  background: #fff;
  box-shadow: 0 1px 3px rgba(18, 28, 48, 0.1);
}

.db-env__btn:disabled {
  color: #a8b0bd;
  cursor: not-allowed;
}

.db-env__btn:focus-visible {
  outline: 2px solid var(--accent-focus);
  outline-offset: 2px;
}

.db-env__dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
}

.db-env__dot.is-ready {
  background: #14a568;
}

.db-env__dot.is-pending {
  background: #f59e0b;
}

.db-env__dot.is-unavailable {
  background: var(--danger);
}

.db-grid {
  display: grid;
  grid-template-columns: minmax(0, 1.45fr) minmax(240px, 1fr);
  align-items: start;
  gap: 20px;
}

@media (max-width: 1120px) {
  .db-grid {
    grid-template-columns: 1fr;
  }
}
</style>
