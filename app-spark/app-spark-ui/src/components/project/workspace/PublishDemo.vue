<template>
  <bk-popover
    ref="popoverRef"
    trigger="click"
    placement="bottom-end"
    theme="light"
    :arrow="false"
    :padding="0"
    ext-cls="publish-demo-popover"
    @after-show="handlePopoverShow"
    @after-hidden="handlePopoverHidden"
  >
    <button
      type="button"
      class="publish-trigger"
      :class="{
        'is-busy': Boolean(publication?.task),
        'is-online': Boolean(publication?.online) && !publication?.task,
        'has-failure': Boolean(publication?.last_failure) && !publication?.task,
        'is-open': visible,
      }"
    >
      <span v-if="publication?.task" class="publish-panel__spinner is-small" aria-hidden="true" />
      <span v-else-if="publication?.online" class="publish-trigger__dot" aria-hidden="true" />
      <AppIcon v-else name="globe" />
      <span>{{ triggerLabel }}</span>
    </button>

    <template #content>
      <section class="publish-panel" aria-label="发布项目">
        <template v-if="view === 'loading'">
          <header class="publish-panel__head"><h3>发布项目</h3></header>
          <div class="publish-panel__status">
            <span class="publish-panel__spinner" aria-hidden="true" />
            <p>正在获取发布状态…</p>
          </div>
        </template>

        <template v-else-if="view === 'load-error'">
          <header class="publish-panel__head"><h3>发布项目</h3></header>
          <div class="publish-panel__status is-error">
            <span class="publish-panel__status-mark"><AppIcon name="x" /></span>
            <h4>发布状态获取失败</h4>
            <p>{{ loadError }}</p>
          </div>
          <button
            type="button"
            class="publish-panel__primary"
            :disabled="refreshing"
            @click="pull()"
          >
            {{ refreshing ? '正在重试…' : '重试' }}
          </button>
        </template>

        <template v-else-if="publication">
          <header class="publish-panel__head">
            <button
              v-if="view === 'failure-detail' || view === 'update'"
              type="button"
              class="publish-panel__back"
              aria-label="返回"
              @click="leaveManualPage"
            >
              <AppIcon name="chevron-left" />
            </button>
            <h3>{{ view === 'update' ? '更新版本' : '发布项目' }}</h3>
            <span
              v-bk-tooltips="{
                content: PUBLISH_HELP,
                placement: 'bottom-end',
                extCls: 'publish-help-tooltip',
              }"
              class="publish-panel__help"
            >
              <AppIcon name="help" />
            </span>
          </header>

          <template v-if="view === 'form' || view === 'update'">
            <p class="publish-panel__desc">
              {{ view === 'update' ? '选择要发布到线上的版本。' : '发布以获取可分享的公开访问地址。' }}
            </p>
            <FailureBar
              v-if="view === 'form' && publication.last_failure"
              :failure="publication.last_failure"
              @view="openFailureDetail"
            />
            <PublicationAppNameField
              v-if="view === 'form' && isFirstPublication"
              :model-value="appName"
              :pending="appNamePending"
              :result="appNameResult"
              :suggestion="appNameSuggestion"
              @update:model-value="handleAppNameInput"
              @pick="acceptSuggestedAppName"
            />
            <div class="publish-panel__field">
              <span class="publish-panel__field-label">版本</span>
              <PublicationVersionSelect
                :versions="versions"
                :model-value="selectedVersionId"
                :loading="versionsLoading"
                :error="versionsError"
                :disabled="submitting"
                @update:model-value="handleVersionSelect"
                @retry="fetchVersions()"
              />
              <p
                v-if="view === 'update' && publication.online"
                class="publish-panel__hint"
              >
                线上当前为
                <span class="publish-panel__hint-id" :title="publication.online.version_id">
                  {{ publication.online.version_id }}
                </span>
                ，发布完成后自动替换
              </p>
            </div>
            <p v-if="actionError" class="publish-panel__error" role="alert">{{ actionError }}</p>
            <button
              type="button"
              class="publish-panel__primary"
              :disabled="!canSubmit"
              @click="submitSelectedVersion"
            >
              {{ submittingAction === 'publish' ? '正在提交…' : '发布' }}
            </button>
          </template>

          <template v-else-if="view === 'publishing'">
            <div class="publish-panel__status" role="status">
              <span class="publish-panel__spinner" aria-hidden="true" />
              <h4>{{ publication.task?.is_update ? '新版本发布中' : '发布进行中' }}</h4>
              <p>{{ progressText }}</p>
              <a
                v-if="publicationLinks?.deployments"
                class="publish-panel__link"
                :href="publicationLinks.deployments"
                target="_blank"
                rel="noopener noreferrer"
              >
                查看进度（跳转开发者中心）
                <AppIcon name="external-link" />
              </a>
            </div>
            <p v-if="actionError" class="publish-panel__error" role="alert">{{ actionError }}</p>
            <template v-if="publication.task?.kind === 'publish'">
              <button
                v-if="interruptPending || submittingAction === 'interrupt'"
                type="button"
                class="publish-panel__secondary"
                disabled
              >
                正在中断…
              </button>
              <PublicationInlineConfirm
                v-else-if="inlineConfirm === 'interrupt'"
                :text="interruptConfirmText"
                confirm-label="中断发布"
                :pending="submitting"
                @cancel="inlineConfirm = null"
                @confirm="confirmInterrupt"
              />
              <button
                v-else
                type="button"
                class="publish-panel__secondary"
                :disabled="submitting"
                @click="openInlineConfirm('interrupt')"
              >
                中断
              </button>
            </template>
          </template>

          <template v-else-if="view === 'unpublishing'">
            <div class="publish-panel__status" role="status">
              <span class="publish-panel__spinner" aria-hidden="true" />
              <h4>下架进行中</h4>
              <p>预计耗时 1 分钟，请耐心等待</p>
              <a
                v-if="publicationLinks?.deployments"
                class="publish-panel__link"
                :href="publicationLinks.deployments"
                target="_blank"
                rel="noopener noreferrer"
              >
                查看进度（跳转开发者中心）
                <AppIcon name="external-link" />
              </a>
            </div>
          </template>

          <template v-else-if="view === 'unpublished'">
            <div class="publish-panel__status" role="status">
              <span class="publish-panel__status-mark is-success"><AppIcon name="check" /></span>
              <h4>下架成功</h4>
              <p>访问地址已失效，其他人将无法继续访问</p>
            </div>
            <button
              type="button"
              class="publish-panel__primary"
              @click="republishFromResult"
            >
              重新发布
            </button>
          </template>

          <template v-else-if="view === 'success'">
            <div class="publish-panel__banner">
              <span><AppIcon name="check" /></span>
              <div>
                <strong>项目已成功发布</strong>
                <p>把下面的地址分享给其他人即可访问</p>
              </div>
            </div>
            <OnlineDetails
              v-if="publication.online"
              :online="publication.online"
              :copied="copyDone"
              @copy="copyOnlineUrl"
            />
            <ManagedLinks :links="publicationLinks" />
          </template>

          <template v-else-if="view === 'online'">
            <FailureBar
              v-if="publication.last_failure"
              :failure="publication.last_failure"
              @view="openFailureDetail"
            />
            <OnlineDetails
              v-if="publication.online"
              :online="publication.online"
              :copied="copyDone"
              :show-unpublish="inlineConfirm !== 'unpublish' && !publication.task"
              @copy="copyOnlineUrl"
              @unpublish="openInlineConfirm('unpublish')"
            />
            <PublicationInlineConfirm
              v-if="inlineConfirm === 'unpublish'"
              text="确认下架？其他人将无法继续访问"
              confirm-label="下架"
              :pending="submittingAction === 'unpublish'"
              @cancel="inlineConfirm = null"
              @confirm="confirmUnpublish"
            />
            <ManagedLinks :links="publicationLinks" />
            <p v-if="actionError" class="publish-panel__error" role="alert">{{ actionError }}</p>
            <span
              v-bk-tooltips="{
                content: '暂无可用版本',
                disabled: !noPublishableVersions,
              }"
              class="publish-panel__button-wrap"
              :class="{ 'is-disabled': noPublishableVersions }"
            >
              <button
                type="button"
                class="publish-panel__secondary"
                :disabled="noPublishableVersions || submitting"
                @click="openUpdatePage"
              >
                更新版本
              </button>
            </span>
          </template>

          <template v-else>
            <div class="publish-panel__status is-error" role="alert">
              <span class="publish-panel__status-mark"><AppIcon name="x" /></span>
              <h4>{{ failureCopy.title }}</h4>
              <p
                v-if="failureCopy.note"
                class="publish-panel__status-note"
              >
                {{ failureCopy.note }}
              </p>
              <p class="publish-panel__failure-message">{{ publication.last_failure?.error }}</p>
              <a
                v-if="publication.last_failure?.detail_url"
                class="publish-panel__link"
                :href="publication.last_failure.detail_url"
                target="_blank"
                rel="noopener noreferrer"
              >
                查看详情（跳转开发者中心）
                <AppIcon name="external-link" />
              </a>
            </div>
            <p v-if="actionError" class="publish-panel__error" role="alert">{{ actionError }}</p>
            <div class="publish-panel__actions">
              <button
                v-if="view === 'failed'"
                type="button"
                class="publish-panel__secondary"
                @click="close"
              >
                取消
              </button>
              <button
                type="button"
                class="publish-panel__primary"
                :disabled="retryDisabled"
                @click="retryFailedAction"
              >
                {{ submitting ? '正在提交…' : '重试' }}
              </button>
            </div>
          </template>
        </template>
      </section>
    </template>
  </bk-popover>
</template>

<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue';
import { storeToRefs } from 'pinia';
import Message from '@/common/message';
import {
  getBackgroundFinishNotice,
  getFailureViewCopy,
  getInterruptConfirmText,
  getPublicationLinks,
  getPublicationTriggerLabel,
  isPublicationResultView,
  resolvePublicationView,
} from '@/common/publication';
import type {
  PublicationManualPage,
  PublicationSettlement,
  PublicationView,
} from '@/common/publication';
import AppIcon from '@/components/AppIcon.vue';
import { useAppNameValidate } from '@/composables/use-app-name-validate';
import { usePopoverVisible } from '@/composables/use-popover-visible';
import { useProjectVersions } from '@/composables/use-project-versions';
import { usePublication } from '@/composables/use-publication';
import { ApiErrorCode } from '@/http/error-codes';
import type { PublicationResponse } from '@/http/types';
import { useProjectStore } from '@/store/project';
import PublicationAppNameField from './PublicationAppNameField.vue';
import FailureBar from './PublicationFailureBar.vue';
import PublicationInlineConfirm from './PublicationInlineConfirm.vue';
import ManagedLinks from './PublicationManagedLinks.vue';
import OnlineDetails from './PublicationOnlineDetails.vue';
import PublicationVersionSelect from './PublicationVersionSelect.vue';

const emit = defineEmits<{
  (e: 'change', value: PublicationResponse | null): void;
}>();

const PUBLISH_HELP = '发布会把所选版本部署到蓝鲸开发者中心并生成公开访问地址，之后可以随时更新版本或下架。';

const { projectId, status: projectStatus, replicationPending } = storeToRefs(useProjectStore());
const {
  popoverRef,
  visible,
  onAfterShow,
  onAfterHidden,
  open,
  close,
} = usePopoverVisible();

let lastNotifiedFingerprint = '';

const handleSettlement = (settlement: PublicationSettlement) => {
  if (settlement.type === 'interrupted') {
    Message({ theme: 'success', message: '已中断发布' });
    return;
  }
  if (visible.value || lastNotifiedFingerprint === settlement.fingerprint) return;
  lastNotifiedFingerprint = settlement.fingerprint;
  const notice = getBackgroundFinishNotice(settlement.unseen);
  Message({ theme: notice.theme, message: notice.message });
};

const {
  publication,
  loading,
  refreshing,
  submitting,
  submittingAction,
  interruptPending,
  loadError,
  actionError,
  conflictedAppName,
  isFirstPublication,
  pull,
  deploy,
  interruptPublish,
  unpublish,
  acknowledgeResult,
  clearActionError,
} = usePublication(projectId, { onSettlement: handleSettlement });
const {
  versions,
  selectedVersionId,
  loading: versionsLoading,
  loaded: versionsLoaded,
  error: versionsError,
  fetchVersions,
  selectVersion,
} = useProjectVersions(projectId);
const appNameValidation = useAppNameValidate(projectId);

const manualPage = ref<PublicationManualPage>(null);
const inlineConfirm = ref<'interrupt' | 'unpublish' | null>(null);
const appName = ref('');
const copyDone = ref(false);
let appNameTouched = false;
let resultWasDisplayed = false;
let copyResetTimer = 0;

const publicationLinks = computed(() => getPublicationLinks(publication.value));
const appNamePending = computed(() => appNameValidation.isPending(appName.value));
const appNameResult = computed(() => appNameValidation.resultFor(appName.value));
const appNameSuggestion = computed(() => appNameValidation.suggestionFor(appName.value));

const view = computed<PublicationView>(() => resolvePublicationView(publication.value, {
  loading: loading.value,
  loadError: loadError.value,
  manualPage: manualPage.value,
}));

const triggerLabel = computed(() => getPublicationTriggerLabel(publication.value));

const failureCopy = computed(() => getFailureViewCopy(
  publication.value?.last_failure ?? null,
  Boolean(publication.value?.online),
));

const interruptConfirmText = computed(() => getInterruptConfirmText(
  publication.value?.task,
  publication.value?.online,
));

const noPublishableVersions = computed(() => (
  versionsLoaded.value && !versionsLoading.value && !versionsError.value && versions.value.length === 0
));

const canSubmit = computed(() => {
  const state = publication.value;
  if (!state || state.task || submitting.value) return false;
  if (!selectedVersionId.value || versions.value.length === 0) return false;
  if (view.value !== 'form' || !isFirstPublication.value) return true;

  // 首次发布要等名称检查完；检查接口失败时没有结论，不拦发布，由发布时的校验兜底。
  if (!appName.value.trim() || appNamePending.value) return false;
  return appNameResult.value?.is_available !== false;
});

const retryDisabled = computed(() => {
  const state = publication.value;
  if (!state || submitting.value) return true;
  if (state.last_failure?.kind === 'unpublish') return !state.online;
  return !state.last_failure?.version_id && !state.latest_version_id;
});

const progressText = computed(() => {
  if (publication.value?.task?.stage === 'binding') {
    return '正在创建蓝鲸开发者中心应用，预计耗时 2 分钟，请耐心等待';
  }
  const versionId = publication.value?.task?.version_id;
  if (versionId) {
    return `正在发布 ${versionId}，预计耗时 2 分钟，请耐心等待`;
  }
  return '正在发布所选版本，预计耗时 2 分钟，请耐心等待';
});

const openInlineConfirm = (kind: 'interrupt' | 'unpublish') => {
  clearActionError();
  inlineConfirm.value = kind;
};

const openFailureDetail = () => {
  inlineConfirm.value = null;
  clearActionError();
  manualPage.value = 'failure';
};

const leaveManualPage = () => {
  manualPage.value = null;
  clearActionError();
};

const openUpdatePage = () => {
  inlineConfirm.value = null;
  clearActionError();
  manualPage.value = 'update';
  void fetchVersions({ preserveSelection: false });
};

const handleVersionSelect = (versionId: string) => {
  selectVersion(versionId);
  clearActionError();
};

const handleAppNameInput = (name: string) => {
  appName.value = name;
  appNameTouched = true;
  clearActionError();
};

const acceptSuggestedAppName = (name: string) => {
  appName.value = name;
  appNameTouched = true;
  clearActionError();
  appNameValidation.validate(name, true);
};

const submitDeployment = async (versionId?: string) => {
  inlineConfirm.value = null;
  const result = await deploy({
    appName: isFirstPublication.value ? appName.value : undefined,
    versionId,
  });
  if (result.ok) {
    manualPage.value = null;
    return;
  }
  if (result.errorCode === ApiErrorCode.PUBLICATION_VERSION_NOT_FOUND) {
    void fetchVersions({ preserveSelection: false });
    if (view.value === 'failed') {
      resultWasDisplayed = false;
      await acknowledgeResult();
      manualPage.value = publication.value?.online ? 'update' : 'form';
    } else if (view.value === 'failure-detail') {
      manualPage.value = publication.value?.online ? 'update' : 'form';
    }
    return;
  }
  if (result.errorCode === ApiErrorCode.PUBLICATION_VERSION_ALREADY_ONLINE) {
    void fetchVersions({ preserveSelection: true });
    return;
  }
  if (result.errorCode === ApiErrorCode.PUBLICATION_NO_VERSION) {
    void fetchVersions({ preserveSelection: false });
    return;
  }
  if (result.transientMessage) {
    Message({ theme: 'warning', message: result.transientMessage });
  }
};

const submitSelectedVersion = () => {
  if (!selectedVersionId.value) return;
  void submitDeployment(selectedVersionId.value);
};

const confirmInterrupt = async () => {
  const result = await interruptPublish();
  inlineConfirm.value = null;
  if (result.transientMessage) {
    Message({ theme: 'warning', message: result.transientMessage });
  }
};

const confirmUnpublish = async () => {
  const result = await unpublish();
  inlineConfirm.value = null;
  if (result.ok) {
    manualPage.value = null;
  } else if (result.transientMessage) {
    Message({ theme: 'warning', message: result.transientMessage });
  }
};

const retryFailedAction = () => {
  if (publication.value?.last_failure?.kind === 'unpublish') {
    void confirmUnpublish();
    return;
  }
  void submitDeployment(publication.value?.last_failure?.version_id || undefined);
};

const republishFromResult = () => {
  manualPage.value = 'form';
  resultWasDisplayed = false;
  clearActionError();
  void acknowledgeResult();
  void fetchVersions({ preserveSelection: false });
};

const copyText = async (text: string) => {
  if (window.isSecureContext && navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const area = document.createElement('textarea');
  area.value = text;
  area.style.cssText = 'position:fixed;opacity:0;pointer-events:none;';
  document.body.appendChild(area);
  area.select();
  const copied = document.execCommand('copy');
  area.remove();
  if (!copied) throw new Error('copy failed');
};

const copyOnlineUrl = async () => {
  const url = publication.value?.online?.url;
  if (!url) return;
  try {
    await copyText(url);
    copyDone.value = true;
    window.clearTimeout(copyResetTimer);
    copyResetTimer = window.setTimeout(() => {
      copyDone.value = false;
    }, 1600);
    Message({ theme: 'success', message: '已复制访问地址', delay: 1200 });
  } catch {
    Message({ theme: 'error', message: '复制失败，请手动复制访问地址' });
  }
};

const handlePopoverShow = () => {
  manualPage.value = null;
  inlineConfirm.value = null;
  clearActionError();
  resultWasDisplayed = isPublicationResultView(view.value);
  onAfterShow();
  void pull(true, { force: true });
  void fetchVersions({ preserveSelection: false });
};

const handlePopoverHidden = () => {
  onAfterHidden();
  manualPage.value = null;
  inlineConfirm.value = null;
  clearActionError();
  if (resultWasDisplayed) void acknowledgeResult();
  resultWasDisplayed = false;
};

watch(projectId, () => {
  appName.value = '';
  appNameTouched = false;
  manualPage.value = null;
  inlineConfirm.value = null;
  resultWasDisplayed = false;
  lastNotifiedFingerprint = '';
});

watch(view, () => {
  inlineConfirm.value = null;
});

watch(() => publication.value?.task, (task) => {
  if (task) {
    manualPage.value = null;
    lastNotifiedFingerprint = '';
  }
});

// 每轮对话结束或异步回写完成后可能产生新的代码检查点，强制刷新发布状态与版本列表。
// 同一轮内多个完成事件若撞上在途 GET，会在 usePublication 内部自动合并为一次新查询。
watch(projectStatus, (next, prev) => {
  if (prev && prev !== 'idle' && next === 'idle' && projectId.value) {
    void pull(true, { preserveActionError: true, force: true });
    if (visible.value) void fetchVersions({ preserveSelection: true });
  }
});

watch(replicationPending, (pending, prev) => {
  if (prev && !pending && projectId.value) {
    void pull(true, { preserveActionError: true, force: true });
    if (visible.value) void fetchVersions({ preserveSelection: true });
  }
});

watch(() => publication.value?.default_app_name, (name) => {
  if (!appNameTouched) appName.value = name || '';
}, { immediate: true });

// 名称只在首次发布、面板开着时才需要检查：打开时立即问一次，改名时等用户停下来再问。
watch([visible, isFirstPublication], ([isVisible, isFirst]) => {
  if (isVisible && isFirst) appNameValidation.validate(appName.value, true);
});

watch(appName, (name) => {
  // 点推荐时已经对这个名字立即发起检查；这里再防抖一次会把那次检查取消掉。
  if (appNameValidation.isPending(name)) return;
  if (visible.value && isFirstPublication.value) appNameValidation.validate(name);
});

// 发布时开发者中心报了重名：直接按重名展示，名称输入框会随之进入编辑。
watch(conflictedAppName, (name) => {
  if (name) appNameValidation.markTaken(name);
});

watch(
  [visible, view],
  ([isVisible, currentView]) => {
    if (isVisible && isPublicationResultView(currentView)) {
      resultWasDisplayed = true;
    }
  },
);

watch(publication, (value) => {
  emit('change', value);
}, { immediate: true });

defineExpose({
  open: () => {
    if (!visible.value) open();
  },
});

onScopeDispose(() => window.clearTimeout(copyResetTimer));
</script>

<style lang="postcss" scoped>
.publish-trigger {
  position: relative;
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  gap: 6px;
  height: 32px;
  padding: 0 14px;
  color: var(--accent);
  font-size: 13px;
  font-weight: 600;
  white-space: nowrap;
  background: transparent;
  border: 1px solid var(--accent);
  border-radius: 8px;
  cursor: pointer;
  transition: background-color 120ms ease, border-color 120ms ease, color 120ms ease;
}

.publish-trigger:hover,
.publish-trigger.is-open {
  color: var(--check);
  background: var(--accent-soft);
  border-color: var(--check);
}

.publish-trigger.is-online,
.publish-trigger.is-busy {
  color: var(--ink);
  border-color: #d6dce6;
}

.publish-trigger.is-online:hover,
.publish-trigger.is-busy:hover,
.publish-trigger.is-online.is-open,
.publish-trigger.is-busy.is-open {
  color: var(--ink);
  background: var(--subtle-bg);
  border-color: var(--accent-focus);
}

.publish-trigger :deep(.app-icon) {
  font-size: 14px;
}

.publish-trigger__dot {
  width: 7px;
  height: 7px;
  background: var(--publish);
  border-radius: 50%;
  box-shadow: 0 0 0 3px var(--publish-soft);
}

.publish-trigger.has-failure::after {
  position: absolute;
  top: -3px;
  right: -3px;
  width: 8px;
  height: 8px;
  content: "";
  background: var(--danger);
  border: 2px solid #fff;
  border-radius: 50%;
}

.publish-panel {
  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  gap: 12px;
  width: 360px;
  padding: 14px 16px 16px;
  color: var(--ink);
  font-size: 13px;
  background: #fff;
  border-radius: 12px;
}

:global(.publish-demo-popover),
:global(.publish-demo-popover.bk-popover),
:global(.publish-demo-popover .bk-pop2-content) {
  padding: 0 !important;
  border-radius: 12px;
}

:global(.publish-demo-popover) {
  box-shadow: 0 12px 32px rgba(16, 22, 34, 0.14), 0 0 0 1px rgba(16, 22, 34, 0.05);
}

:global(.publish-help-tooltip) {
  box-sizing: border-box;
  max-width: 248px;
  line-height: 1.6;
  white-space: normal;
  word-break: break-word;
}

.publish-panel__head {
  display: flex;
  align-items: center;
  gap: 4px;
  min-height: 24px;
}

.publish-panel__head h3 {
  flex: 1;
  margin: 0;
  font-size: 14px;
  font-weight: 600;
}

.publish-panel__back,
.publish-panel__help {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  padding: 0;
  color: var(--faint);
  font-size: 15px;
  background: transparent;
  border: 0;
  border-radius: 6px;
}

.publish-panel__back {
  margin-left: -6px;
  color: var(--muted);
  cursor: pointer;
}

.publish-panel__back:hover {
  color: var(--ink);
  background: var(--hover-bg);
}

.publish-panel__help {
  margin-right: -4px;
  cursor: help;
}

.publish-panel__help:hover {
  color: var(--muted);
}

.publish-panel__desc {
  margin: -6px 0 0;
  color: var(--muted);
  font-size: 12px;
}

.publish-panel__field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.publish-panel__field-label {
  font-size: 12px;
  font-weight: 600;
}

.publish-panel__hint {
  margin: 0;
  color: var(--faint);
  font-size: 12px;
  line-height: 1.5;
  word-break: break-word;
}

.publish-panel__hint-id {
  color: var(--muted);
  font-family: var(--font-mono);
}

.publish-panel__error {
  margin: 0;
  padding: 8px 10px;
  color: #8a2b2b;
  font-size: 12px;
  line-height: 1.5;
  background: var(--danger-soft);
  border-radius: 8px;
}

.publish-panel__primary,
.publish-panel__secondary {
  width: 100%;
  height: 34px;
  font-size: 13px;
  font-weight: 600;
  border: 0;
  border-radius: 8px;
  cursor: pointer;
  transition: background-color 120ms ease;
}

.publish-panel__primary {
  color: #fff;
  background: var(--accent);
}

.publish-panel__primary:hover:not(:disabled) {
  background: var(--check);
}

.publish-panel__primary:disabled,
.publish-panel__secondary:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

.publish-panel__secondary {
  color: var(--ink);
  font-weight: 500;
  background: #f3f4f7;
}

.publish-panel__secondary:hover:not(:disabled) {
  background: #e8eaef;
}

.publish-panel__button-wrap {
  display: flex;
}

.publish-panel__button-wrap.is-disabled {
  cursor: not-allowed;
}

.publish-panel__button-wrap button:disabled {
  pointer-events: none;
}

.publish-panel__actions {
  display: flex;
  gap: 8px;
}

.publish-panel__status {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 12px 4px 4px;
  text-align: center;
}

.publish-panel__status h4 {
  margin: 0;
  font-size: 15px;
  font-weight: 600;
}

.publish-panel__status p {
  max-width: 280px;
  margin: 0;
  color: var(--muted);
  font-size: 12px;
}

.publish-panel__spinner {
  display: inline-block;
  flex-shrink: 0;
  box-sizing: border-box;
  width: 36px;
  height: 36px;
  margin-bottom: 6px;
  color: var(--accent);
  border: 3px solid currentColor;
  border-right-color: transparent;
  border-radius: 50%;
  animation: publish-spin 0.8s linear infinite;
}

.publish-panel__spinner.is-small {
  width: 12px;
  height: 12px;
  margin: 0;
  border-width: 2px;
}

.publish-panel__status-mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 44px;
  height: 44px;
  margin-bottom: 4px;
  color: var(--danger);
  font-size: 22px;
  background: var(--danger-soft);
  border-radius: 50%;
}

.publish-panel__status-mark.is-success {
  color: #14a568;
  background: #e4faf0;
}

.publish-panel__status-mark :deep(svg) {
  stroke-width: 2.6;
}

.publish-panel__status-note {
  color: var(--muted);
}

.publish-panel__failure-message {
  box-sizing: border-box;
  width: 100%;
  max-width: none !important;
  margin-top: 4px !important;
  padding: 8px 10px;
  color: #8a2b2b !important;
  font-family: var(--font-mono);
  line-height: 1.6;
  text-align: left;
  word-break: break-word;
  background: var(--danger-soft);
  border-radius: 8px;
}

.publish-panel__link {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  margin-top: 2px;
  color: var(--accent);
  font-size: 12px;
  text-decoration: none;
  border-radius: 4px;
}

.publish-panel__link:hover {
  text-decoration: underline;
  text-underline-offset: 3px;
}

.publish-panel__link :deep(.app-icon) {
  font-size: 11px;
}

.publish-panel__banner {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  background: #effaf3;
  border: 1px solid #cdeedb;
  border-radius: 10px;
  animation: publish-pop 0.3s ease-out;
}

.publish-panel__banner > span {
  display: inline-flex;
  flex: 0 0 30px;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  color: #fff;
  font-size: 16px;
  background: #14a568;
  border-radius: 50%;
}

.publish-panel__banner > span :deep(svg) {
  stroke-width: 3;
}

.publish-panel__banner strong {
  color: #146c43;
  font-size: 13px;
  font-weight: 600;
}

.publish-panel__banner p {
  margin: 1px 0 0;
  color: #3f7a5c;
  font-size: 12px;
}

.publish-trigger:focus-visible,
.publish-panel button:focus-visible,
.publish-panel a:focus-visible {
  outline: 2px solid var(--accent-focus);
  outline-offset: 2px;
}

@keyframes publish-spin {
  to { transform: rotate(360deg); }
}

@keyframes publish-pop {
  from {
    opacity: 0;
    transform: translateY(-4px);
  }

  to {
    opacity: 1;
    transform: none;
  }
}

@media (prefers-reduced-motion: reduce) {
  .publish-panel__spinner,
  .publish-panel__banner {
    animation: none;
  }
}
</style>
