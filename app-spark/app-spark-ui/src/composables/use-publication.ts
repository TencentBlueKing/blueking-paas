import { computed, onScopeDispose, ref, watch } from 'vue';
import type { Ref } from 'vue';
import {
  clearPublicationUnseenResult,
  getPublication,
  interruptPublication,
  publishProject,
  unpublishProject,
} from '@/http/api';
import type { PublicationResponse } from '@/http/types';
import { ApiErrorCode, isApiError } from '@/http/error-codes';
import RequestError from '@/http/fetch/request-error';
import {
  createInterruptIntent,
  createLatestPublishRequest,
  getPublicationTaskKey,
  getUnseenResultFingerprint,
  hasNewPublicationVersion,
  resolveTaskSettlement,
} from '@/common/publication';
import type {
  PublicationInterruptIntent,
  PublicationSettlement,
} from '@/common/publication';
import { usePageVisibility } from './use-page-visibility';

const POLL_INTERVAL_MS = 6000;

const readableErrorMessage = (error: unknown, fallback: string) => {
  if (!(error instanceof Error)) return fallback;
  const message = error.message.trim();
  if (!message || error instanceof SyntaxError || /is not valid JSON|Unexpected token/i.test(message)) {
    return fallback;
  }
  return message;
};

export type PublicationSubmittingAction = 'publish' | 'interrupt' | 'unpublish' | null;

export interface PublicationActionResult {
  ok: boolean;
  /** 面板因状态刷新已切换页面时，用一次性轻提示向用户解释被拒绝原因。 */
  transientMessage?: string;
}

export interface UsePublicationOptions {
  onSettlement?: (settlement: PublicationSettlement) => void;
}

const isStopPollingError = (error: unknown): boolean => (
  isApiError(error, ApiErrorCode.RESOURCE_NOT_FOUND)
  || isApiError(error, ApiErrorCode.AUTHENTICATION_REQUIRED)
  || (error instanceof RequestError && (error.code === 404 || error.code === 401))
);

/**
 * 当前项目的真实发布状态。
 *
 * 进入项目先查询一次；后端返回 task 后每 6 秒继续查询，面板关闭也不停，确保工具栏按钮能及时从
 * 「发布中 / 下架中」切换为结果。页面进入后台时暂停，恢复后先查询最新状态再决定是否继续。每个请求带
 * 顺序号，较早发出的 GET 即使比 POST 晚回来，也不能覆盖新任务。
 */
export const usePublication = (
  projectId: Ref<string>,
  options: UsePublicationOptions = {},
) => {
  const pageVisible = usePageVisibility();
  const publication = ref<PublicationResponse | null>(null);
  const loading = ref(false);
  const refreshing = ref(false);
  const submittingAction = ref<PublicationSubmittingAction>(null);
  const submitting = computed(() => submittingAction.value !== null);
  const loadError = ref('');
  const actionError = ref('');
  // 首次发布时被开发者中心判为重名的名称；面板据此回到改名状态，不当成一般的发布失败展示。
  const conflictedAppName = ref<string | null>(null);
  // 仅在当前页面会话内、针对当前项目本次发布任务保存本地中断意图；切项目、换任务或刷新即失效。
  const interruptIntent = ref<PublicationInterruptIntent | null>(null);

  let timer: ReturnType<typeof setTimeout> | null = null;
  let generation = 0;
  let requestSequence = 0;
  let appliedSequence = 0;
  let pullPromise: Promise<PublicationResponse | null> | null = null;

  const stopPolling = () => {
    if (timer == null) return;
    clearTimeout(timer);
    timer = null;
  };

  const schedulePolling = () => {
    stopPolling();
    if (!pageVisible.value || !publication.value?.task || !projectId.value) return;
    timer = setTimeout(() => {
      timer = null;
      void pull(true, { preserveActionError: true });
    }, POLL_INTERVAL_MS);
  };

  const applyResponse = (
    data: PublicationResponse,
    requestGeneration: number,
    sequence: number,
    applyOptions: { preserveActionError?: boolean } = {},
  ) => {
    if (requestGeneration !== generation || sequence < appliedSequence) return false;
    appliedSequence = sequence;
    const prev = publication.value;
    const prevTaskKey = getPublicationTaskKey(prev?.task);
    const nextTaskKey = getPublicationTaskKey(data.task);

    publication.value = data;
    loadError.value = '';
    if (!(applyOptions.preserveActionError && prevTaskKey === nextTaskKey)) {
      actionError.value = '';
    }

    if (data.task) {
      if (
        interruptIntent.value
        && (
          interruptIntent.value.projectId !== projectId.value
          || interruptIntent.value.taskKey !== nextTaskKey
        )
      ) {
        interruptIntent.value = null;
      }
      schedulePolling();
      return true;
    }

    const settlement = resolveTaskSettlement(
      projectId.value,
      prev,
      data,
      interruptIntent.value,
    );
    interruptIntent.value = null;
    schedulePolling();
    if (settlement) options.onSettlement?.(settlement);
    return true;
  };

  async function pull(
    silent = false,
    pullOptions: { preserveActionError?: boolean; force?: boolean } = {},
  ): Promise<PublicationResponse | null> {
    const id = projectId.value;
    if (!id || !pageVisible.value) return null;
    if (pullPromise) {
      if (!pullOptions.force) return pullPromise;
      const pendingGeneration = generation;
      await pullPromise;
      if (pendingGeneration !== generation || projectId.value !== id || !pageVisible.value) {
        return null;
      }
      if (pullPromise) return pullPromise;
    }

    const requestGeneration = generation;
    const sequence = ++requestSequence;
    if (!silent && !publication.value) loading.value = true;
    else refreshing.value = true;

    const promise = getPublication(id)
      .then((data) => {
        applyResponse(data, requestGeneration, sequence, pullOptions);
        return data;
      })
      .catch((error) => {
        if (requestGeneration !== generation) return null;
        loadError.value = readableErrorMessage(error, '获取发布状态失败');
        if (isStopPollingError(error)) {
          stopPolling();
        } else {
          // 任务可能仍在后端继续，临时网络失败不能让轮询永久停止。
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

  const refreshAfterActionError = async (
    requestGeneration: number,
    id: string,
    preserveActionError: boolean,
  ) => {
    if (pullPromise) await pullPromise;
    if (requestGeneration !== generation || projectId.value !== id || !pageVisible.value) return;
    await pull(true, { preserveActionError });
  };

  const deployLatest = async (appName?: string): Promise<PublicationActionResult> => {
    const id = projectId.value;
    const current = publication.value;
    if (!id || !current?.latest_version_id || current.task || submitting.value) {
      return { ok: false };
    }

    const requestGeneration = generation;
    const barrierSequence = ++requestSequence;
    // 这一刻之后，发得更早的状态查询即使晚回来，也不能把即将开始的任务覆盖掉。
    appliedSequence = barrierSequence;
    const name = appName?.trim();
    actionError.value = '';
    conflictedAppName.value = null;
    submittingAction.value = 'publish';
    stopPolling();

    try {
      const data = await publishProject(
        id,
        createLatestPublishRequest(current, name),
      );
      // POST 进行期间可能因面板打开或页面恢复触发了 GET。发布响应是本次操作的权威结果，
      // 在返回时重新取序号，确保这些中途发出的旧快照不能盖掉已经创建好的任务。
      if (requestGeneration !== generation || projectId.value !== id) return { ok: false };
      const responseSequence = ++requestSequence;
      if (!applyResponse(data, requestGeneration, responseSequence)) return { ok: false };

      // 等掉 POST 之前已经在路上的 GET，再主动取一次完整快照。这样即使发布响应与「确认已读」
      // 同时发生，任务状态和后续轮询也会按服务端最新结果恢复。
      if (pullPromise) await pullPromise;
      if (
        requestGeneration === generation
        && projectId.value === id
        && pageVisible.value
      ) {
        await pull(true);
      }
      return { ok: true };
    } catch (error) {
      if (requestGeneration !== generation) return { ok: false };
      const detail = readableErrorMessage(error, '发布失败，请稍后重试');
      if (isApiError(error, ApiErrorCode.PUBLICATION_TASK_IN_PROGRESS)) {
        await refreshAfterActionError(requestGeneration, id, false);
        return { ok: false, transientMessage: detail };
      }
      if (isStopPollingError(error)) {
        stopPolling();
        actionError.value = detail;
        return { ok: false };
      }
      if (isApiError(error, ApiErrorCode.PUBLICATION_NO_VERSION) && publication.value) {
        publication.value = { ...publication.value, latest_version_id: null };
      } else if (isApiError(error, ApiErrorCode.PUBLICATION_APP_NAME_CONFLICT) && name) {
        // 重名时后端没有建任务，用户改个名字再发即可，提示交给名称输入框。
        conflictedAppName.value = name;
      } else {
        actionError.value = detail;
        void refreshAfterActionError(requestGeneration, id, true);
      }
      schedulePolling();
      return { ok: false };
    } finally {
      if (requestGeneration === generation && submittingAction.value === 'publish') {
        submittingAction.value = null;
      }
    }
  };

  const interruptPublish = async (): Promise<PublicationActionResult> => {
    const id = projectId.value;
    const current = publication.value;
    if (
      !id
      || current?.task?.kind !== 'publish'
      || submitting.value
      || interruptPending.value
    ) {
      return { ok: false };
    }

    const intent = createInterruptIntent(id, current);
    if (!intent) return { ok: false };

    const requestGeneration = generation;
    const barrierSequence = ++requestSequence;
    appliedSequence = barrierSequence;
    actionError.value = '';
    submittingAction.value = 'interrupt';
    stopPolling();

    try {
      const data = await interruptPublication(id);
      if (requestGeneration !== generation || projectId.value !== id) return { ok: false };
      intent.accepted = true;
      interruptIntent.value = intent;
      const responseSequence = ++requestSequence;
      applyResponse(data, requestGeneration, responseSequence);
      return { ok: true };
    } catch (error) {
      if (requestGeneration !== generation) return { ok: false };
      if (interruptIntent.value === intent) interruptIntent.value = null;
      const detail = readableErrorMessage(error, '中断发布失败，请稍后重试');
      if (isApiError(error, ApiErrorCode.PUBLICATION_NOT_INTERRUPTIBLE)) {
        await refreshAfterActionError(requestGeneration, id, false);
        return { ok: false, transientMessage: detail };
      }
      if (isStopPollingError(error)) {
        stopPolling();
        actionError.value = detail;
        return { ok: false };
      }
      // 409 PUBLICATION_INTERRUPT_CONFLICT 或 5xx / 网络异常：展示原因、恢复可操作态、同步状态并继续轮询。
      actionError.value = detail;
      schedulePolling();
      void refreshAfterActionError(requestGeneration, id, true);
      return { ok: false };
    } finally {
      if (requestGeneration === generation && submittingAction.value === 'interrupt') {
        submittingAction.value = null;
      }
    }
  };

  const unpublish = async (): Promise<PublicationActionResult> => {
    const id = projectId.value;
    const current = publication.value;
    if (!id || !current?.online || current.task || submitting.value) {
      return { ok: false };
    }

    const requestGeneration = generation;
    const barrierSequence = ++requestSequence;
    appliedSequence = barrierSequence;
    actionError.value = '';
    submittingAction.value = 'unpublish';
    stopPolling();

    try {
      const data = await unpublishProject(id);
      if (requestGeneration !== generation || projectId.value !== id) return { ok: false };
      const responseSequence = ++requestSequence;
      const applied = applyResponse(data, requestGeneration, responseSequence);
      // 若下架提交当场失败，后端仍可能返回 202 + task=null + last_failure + unseen_result。
      // 此时 prev.task 为空，补发一次 result 结算以便浮层已关闭时也能提醒用户。
      if (applied && !data.task && data.unseen_result) {
        const fingerprint = getUnseenResultFingerprint(data);
        if (fingerprint) {
          options.onSettlement?.({
            type: 'result',
            unseen: data.unseen_result,
            fingerprint,
          });
        }
      }
      return { ok: true };
    } catch (error) {
      if (requestGeneration !== generation) return { ok: false };
      const detail = readableErrorMessage(error, '下架失败，请稍后重试');
      if (
        isApiError(error, ApiErrorCode.PUBLICATION_NOT_ONLINE)
        || isApiError(error, ApiErrorCode.PUBLICATION_TASK_IN_PROGRESS)
      ) {
        await refreshAfterActionError(requestGeneration, id, false);
        return { ok: false, transientMessage: detail };
      }
      if (isStopPollingError(error)) {
        stopPolling();
        actionError.value = detail;
        return { ok: false };
      }
      actionError.value = detail;
      void refreshAfterActionError(requestGeneration, id, true);
      return { ok: false };
    } finally {
      if (requestGeneration === generation && submittingAction.value === 'unpublish') {
        submittingAction.value = null;
      }
    }
  };

  const acknowledgeResult = async () => {
    const id = projectId.value;
    const current = publication.value;
    if (!id || !current?.unseen_result) return;
    const requestGeneration = generation;
    try {
      await clearPublicationUnseenResult(id);
      if (
        requestGeneration === generation
        && projectId.value === id
        && publication.value?.unseen_result
      ) {
        publication.value = { ...publication.value, unseen_result: null };
      }
    } catch (error) {
      // 关闭结果页不应被错误提示打断；保留 unseen_result，下次打开仍可看到并再次确认。
      console.error('[project] 确认发布结果已读失败', error);
    }
  };

  watch(projectId, (id) => {
    generation += 1;
    requestSequence = 0;
    appliedSequence = 0;
    pullPromise = null;
    stopPolling();
    publication.value = null;
    loadError.value = '';
    actionError.value = '';
    conflictedAppName.value = null;
    interruptIntent.value = null;
    loading.value = Boolean(id);
    refreshing.value = false;
    submittingAction.value = null;
    if (id) void pull();
  }, { immediate: true });

  watch(pageVisible, (visible) => {
    stopPolling();
    if (!visible || !projectId.value) return;
    const id = projectId.value;
    const pending = pullPromise;
    void Promise.resolve(pending).then(() => {
      if (pageVisible.value && projectId.value === id) {
        void pull(true, { preserveActionError: true });
      }
    });
  });

  onScopeDispose(() => {
    generation += 1;
    stopPolling();
  });

  const isFirstPublication = computed(() => publication.value?.app_code === null);
  const hasNewVersion = computed(() => hasNewPublicationVersion(publication.value));
  const interruptPending = computed(() => {
    const intent = interruptIntent.value;
    const taskKey = getPublicationTaskKey(publication.value?.task);
    return Boolean(
      intent?.accepted
      && intent.projectId === projectId.value
      && taskKey
      && intent.taskKey === taskKey,
    );
  });

  return {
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
    hasNewVersion,
    pull,
    deployLatest,
    interruptPublish,
    unpublish,
    acknowledgeResult,
    clearActionError: () => {
      actionError.value = '';
    },
  };
};
