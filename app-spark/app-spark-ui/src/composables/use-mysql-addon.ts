import { computed, onScopeDispose, ref, watch } from 'vue';
import type { Ref } from 'vue';
import { shouldPollMysqlAddon } from '@/common/mysql-addon';
import { getProjectMysqlAddon } from '@/http/api';
import { ApiErrorCode, isApiError } from '@/http/error-codes';
import RequestError from '@/http/fetch/request-error';
import type { MysqlAddonResponse } from '@/http/types';
import { usePageVisibility } from './use-page-visibility';

export const MYSQL_POLL_INTERVAL_MS = 3000;

const readableErrorMessage = (error: unknown, fallback: string) => {
  if (!(error instanceof Error)) return fallback;
  const message = error.message.trim();
  if (!message || error instanceof SyntaxError || /is not valid JSON|Unexpected token/i.test(message)) {
    return fallback;
  }
  return message;
};

const isStopPollingError = (error: unknown): boolean => (
  isApiError(error, ApiErrorCode.RESOURCE_NOT_FOUND)
  || isApiError(error, ApiErrorCode.AUTHENTICATION_REQUIRED)
  || (error instanceof RequestError && (error.code === 404 || error.code === 401))
);

/**
 * 查询当前项目的 MySQL 增强服务状态（只读，不开通或释放实例）。
 *
 * 仅在数据库页签打开时请求；当 `preview.status === 'requesting'` 或刚从引导页触发建库对话时
 * 每 3 秒轮询一次，切回预览页签或页面切到后台自动暂停，回来后立刻补查一次。
 */
export const useMysqlAddon = (
  projectId: Ref<string>,
  active: Ref<boolean>,
  options: { pollIntervalMs?: number } = {},
) => {
  const pollIntervalMs = options.pollIntervalMs ?? MYSQL_POLL_INTERVAL_MS;
  const pageVisible = usePageVisibility();
  const addon = ref<MysqlAddonResponse | null>(null);
  const loading = ref(false);
  const refreshing = ref(false);
  const loadError = ref('');
  const awaitingCreation = ref(false);

  let timer: ReturnType<typeof setTimeout> | null = null;
  let generation = 0;
  // 同一 generation 内至多有一个在途 GET；期间收到的强制刷新合并为一次紧随其后的补查。
  let pullPromise: Promise<MysqlAddonResponse | null> | null = null;
  let queuedForcedPull: Promise<MysqlAddonResponse | null> | null = null;

  const stopPolling = () => {
    if (timer == null) return;
    clearTimeout(timer);
    timer = null;
  };

  const canPoll = () => Boolean(
    active.value
    && pageVisible.value
    && projectId.value
    && shouldPollMysqlAddon(addon.value, awaitingCreation.value),
  );

  const schedulePolling = () => {
    stopPolling();
    if (!canPoll()) return;
    timer = setTimeout(() => {
      timer = null;
      void pull(true);
    }, pollIntervalMs);
  };

  const applyResponse = (data: MysqlAddonResponse, requestGeneration: number) => {
    if (requestGeneration !== generation) return false;
    addon.value = data;
    loadError.value = '';
    if (data.preview.status === 'active' || data.preview.status === 'unavailable') {
      awaitingCreation.value = false;
    }
    schedulePolling();
    return true;
  };

  async function pull(
    silent = false,
    pullOptions: { force?: boolean } = {},
  ): Promise<MysqlAddonResponse | null> {
    const id = projectId.value;
    if (!id || !pageVisible.value) return null;
    if (pullPromise) {
      if (!pullOptions.force) return pullPromise;
      if (queuedForcedPull) return queuedForcedPull;
      const pendingGeneration = generation;
      const nextPull = pullPromise.then(() => {
        if (queuedForcedPull === nextPull) queuedForcedPull = null;
        if (pendingGeneration !== generation || projectId.value !== id || !pageVisible.value) {
          return null;
        }
        return pull(true);
      });
      queuedForcedPull = nextPull;
      return nextPull;
    }

    const requestGeneration = generation;
    if (!silent && !addon.value) loading.value = true;
    else refreshing.value = true;

    const promise = getProjectMysqlAddon(id)
      .then((data) => (applyResponse(data, requestGeneration) ? data : null))
      .catch((error) => {
        if (requestGeneration !== generation) return null;
        loadError.value = readableErrorMessage(error, '获取数据库状态失败');
        if (isStopPollingError(error)) {
          awaitingCreation.value = false;
          stopPolling();
        } else {
          schedulePolling();
        }
        return null;
      })
      .finally(() => {
        if (requestGeneration === generation) {
          loading.value = false;
          refreshing.value = false;
        }
        if (pullPromise === promise) pullPromise = null;
      });

    pullPromise = promise;
    return promise;
  }

  const markCreationRequested = () => {
    awaitingCreation.value = true;
    schedulePolling();
  };

  const clearCreationRequested = () => {
    awaitingCreation.value = false;
    schedulePolling();
  };

  const refresh = () => pull(Boolean(addon.value), { force: true });

  /**
   * 对话一轮回复结束后同步一次最新数据库状态。
   *
   * 仅当本次刷新成功拿到最新响应且 `preview.status !== 'requesting'` 时，才解除建库等待标记；
   * 若本次刷新因临时异常失败（返回 `null`），保留等待状态由轮询继续兜底，避免依据旧快照提前放开创建按钮。
   */
  const syncAfterChatTurn = async (): Promise<MysqlAddonResponse | null> => {
    const latest = await refresh();
    if (latest && latest.preview.status !== 'requesting') {
      clearCreationRequested();
    }
    return latest;
  };

  watch(projectId, (id) => {
    generation += 1;
    pullPromise = null;
    queuedForcedPull = null;
    stopPolling();
    addon.value = null;
    loadError.value = '';
    awaitingCreation.value = false;
    loading.value = Boolean(id && active.value);
    refreshing.value = false;
    if (id && active.value) void pull();
  }, { immediate: true });

  watch(active, (isActive) => {
    stopPolling();
    if (!isActive || !projectId.value) return;
    void pull(Boolean(addon.value), { force: true });
  });

  watch(pageVisible, (visible) => {
    stopPolling();
    if (!visible || !active.value || !projectId.value) return;
    void pull(true, { force: true });
  });

  onScopeDispose(() => {
    generation += 1;
    stopPolling();
  });

  const polling = computed(() => shouldPollMysqlAddon(addon.value, awaitingCreation.value));

  return {
    addon,
    loading,
    refreshing,
    loadError,
    awaitingCreation,
    polling,
    pull,
    refresh,
    syncAfterChatTurn,
    markCreationRequested,
    clearCreationRequested,
  };
};
