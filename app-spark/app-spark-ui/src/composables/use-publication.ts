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
  createPublishRequest,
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
  /** 触发拒绝的特定业务错误码，供面板执行联动（如刷新版本列表）。 */
  errorCode?: string;
}

export interface DeployPublicationOptions {
  appName?: string;
  /** 可选，传了则原样透传给后端发布该版本；不传则由后端发布最新版。 */
  versionId?: string;
}

export interface UsePublicationOptions {
  onSettlement?: (settlement: PublicationSettlement) => void;
}

interface ApplyResponseOptions {
  preserveActionError?: boolean;
  /** POST 202 当场返回 task=null + unseen_result（如提交即失败）时，允许无前置任务也结算一次。 */
  settleUnseenWithoutPrevTask?: boolean;
  /** 中断 POST 202 在途期间若并发 GET 已清空本地 task，用发起前基线补一次中断归因。 */
  fallbackPrevForSettlement?: PublicationResponse | null;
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
  // 在途 GET 期间收到的多次强制刷新（如对话结束 + 回写完成）合并为一次紧随其后的新 GET。
  let queuedForcedPull: Promise<PublicationResponse | null> | null = null;
  let queuedPreserveActionError = true;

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
    applyOptions: ApplyResponseOptions = {},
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

    let settlement = resolveTaskSettlement(
      projectId.value,
      prev,
      data,
      interruptIntent.value,
    );

    // 竞态补偿：中断 POST 在途期间若有并发 GET 先观察到 task=null，此时本地尚无已受理意图。
    // POST 确认受理后用发起前基线补判一次；只补发 interrupted，避免对并发 GET 已结算的真实结果重复通知。
    if (!settlement && !prev?.task && applyOptions.fallbackPrevForSettlement?.task) {
      const fallback = resolveTaskSettlement(
        projectId.value,
        applyOptions.fallbackPrevForSettlement,
        data,
        interruptIntent.value,
      );
      if (fallback?.type === 'interrupted') settlement = fallback;
    }

    // 202 立即失败快照（如提交下架当场失败）没有经过运行态，统一由这里唯一出口结算一次。
    if (!settlement && applyOptions.settleUnseenWithoutPrevTask && data.unseen_result) {
      const fingerprint = getUnseenResultFingerprint(data);
      if (fingerprint) {
        settlement = {
          type: 'result',
          unseen: data.unseen_result,
          fingerprint,
        };
      }
    }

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
      if (queuedForcedPull) {
        if (!pullOptions.preserveActionError) queuedPreserveActionError = false;
        return queuedForcedPull;
      }
      const pendingGeneration = generation;
      queuedPreserveActionError = Boolean(pullOptions.preserveActionError);
      const nextPull = pullPromise.then(() => {
        if (queuedForcedPull === nextPull) queuedForcedPull = null;
        if (pendingGeneration !== generation || projectId.value !== id || !pageVisible.value) {
          return null;
        }
        return pull(true, { preserveActionError: queuedPreserveActionError });
      });
      queuedForcedPull = nextPull;
      return nextPull;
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

  /** 统一写操作的请求序号屏障、状态复位与错误分流，避免三个动作各自维护一份样板代码。 */
  const runPublicationAction = async (
    action: Exclude<PublicationSubmittingAction, null>,
    config: {
      fallbackError: string;
      syncErrorCodes: readonly string[];
      run: () => Promise<PublicationResponse>;
      onSuccess: (
        data: PublicationResponse,
        requestGeneration: number,
        responseSequence: number,
        id: string,
      ) => Promise<boolean> | boolean;
      onError?: (error: unknown, detail: string) => boolean | string;
      beforeSubmit?: () => void;
      onErrorCleanup?: () => void;
    },
  ): Promise<PublicationActionResult> => {
    const id = projectId.value;
    const requestGeneration = generation;
    const barrierSequence = ++requestSequence;
    // 这一刻之后，发得更早的状态查询即使晚回来，也不能把本次写操作的新快照覆盖掉。
    appliedSequence = barrierSequence;
    actionError.value = '';
    submittingAction.value = action;
    stopPolling();
    config.beforeSubmit?.();

    try {
      const data = await config.run();
      // POST 进行期间可能因面板打开或页面恢复触发了 GET。写操作响应是本次动作的权威结果，
      // 在返回时重新取序号，确保中途发出的旧快照不能覆盖新状态。
      if (requestGeneration !== generation || projectId.value !== id) return { ok: false };
      const responseSequence = ++requestSequence;
      const ok = await config.onSuccess(data, requestGeneration, responseSequence, id);
      return { ok };
    } catch (error) {
      if (requestGeneration !== generation) return { ok: false };
      config.onErrorCleanup?.();
      const detail = readableErrorMessage(error, config.fallbackError);
      if (config.syncErrorCodes.some(code => isApiError(error, code))) {
        await refreshAfterActionError(requestGeneration, id, false);
        return { ok: false, transientMessage: detail };
      }
      if (isStopPollingError(error)) {
        stopPolling();
        actionError.value = detail;
        return { ok: false };
      }
      const handled = config.onError?.(error, detail);
      if (!handled) {
        actionError.value = detail;
        void refreshAfterActionError(requestGeneration, id, true);
      }
      schedulePolling();
      return {
        ok: false,
        errorCode: typeof handled === 'string' ? handled : undefined,
      };
    } finally {
      if (requestGeneration === generation && submittingAction.value === action) {
        submittingAction.value = null;
      }
    }
  };

  const deploy = async (
    deployOptions: DeployPublicationOptions = {},
  ): Promise<PublicationActionResult> => {
    const id = projectId.value;
    const current = publication.value;
    const versionId = deployOptions.versionId;
    if (!id || !current || current.task || submitting.value) {
      return { ok: false };
    }
    if (!versionId && !current.latest_version_id) {
      return { ok: false };
    }

    const name = deployOptions.appName?.trim();
    const requestGeneration = generation;
    return runPublicationAction('publish', {
      fallbackError: '发布失败，请稍后重试',
      syncErrorCodes: [ApiErrorCode.PUBLICATION_TASK_IN_PROGRESS],
      beforeSubmit: () => {
        conflictedAppName.value = null;
      },
      run: () => publishProject(id, createPublishRequest(current, {
        appName: name,
        versionId,
      })),
      onSuccess: async (data, reqGeneration, responseSequence, targetId) => {
        if (!applyResponse(data, reqGeneration, responseSequence)) return false;

        // 等掉 POST 之前已经在路上的 GET，再主动取一次完整快照。这样即使发布响应与「确认已读」
        // 同时发生，任务状态和后续轮询也会按服务端最新结果恢复。
        if (pullPromise) await pullPromise;
        if (
          reqGeneration === generation
          && projectId.value === targetId
          && pageVisible.value
        ) {
          await pull(true);
        }
        return true;
      },
      onError: (error, detail) => {
        if (isApiError(error, ApiErrorCode.PUBLICATION_VERSION_NOT_FOUND)) {
          // 指定版本已不在当前列表中：展示错误，绝不改发最新版，交由上层刷新版本列表重选。
          actionError.value = detail;
          void refreshAfterActionError(requestGeneration, id, true);
          return ApiErrorCode.PUBLICATION_VERSION_NOT_FOUND;
        }
        if (isApiError(error, ApiErrorCode.PUBLICATION_VERSION_ALREADY_ONLINE)) {
          // 选中的已是线上版本：不建任务，展示提示并同步最新状态。
          actionError.value = detail;
          void refreshAfterActionError(requestGeneration, id, true);
          return ApiErrorCode.PUBLICATION_VERSION_ALREADY_ONLINE;
        }
        if (isApiError(error, ApiErrorCode.PUBLICATION_NO_VERSION)) {
          if (publication.value) {
            publication.value = { ...publication.value, latest_version_id: null };
          }
          actionError.value = detail;
          return ApiErrorCode.PUBLICATION_NO_VERSION;
        }
        if (isApiError(error, ApiErrorCode.PUBLICATION_APP_NAME_CONFLICT) && name) {
          // 重名时后端没有建任务，用户改个名字再发即可，提示交给名称输入框。
          conflictedAppName.value = name;
          return ApiErrorCode.PUBLICATION_APP_NAME_CONFLICT;
        }
        return false;
      },
    });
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

    return runPublicationAction('interrupt', {
      fallbackError: '中断发布失败，请稍后重试',
      syncErrorCodes: [ApiErrorCode.PUBLICATION_NOT_INTERRUPTIBLE],
      run: () => interruptPublication(id),
      onSuccess: (data, requestGeneration, responseSequence) => {
        intent.accepted = true;
        interruptIntent.value = intent;
        applyResponse(data, requestGeneration, responseSequence, {
          fallbackPrevForSettlement: current,
        });
        return true;
      },
      onErrorCleanup: () => {
        if (interruptIntent.value === intent) interruptIntent.value = null;
      },
    });
  };

  const unpublish = async (): Promise<PublicationActionResult> => {
    const id = projectId.value;
    const current = publication.value;
    if (!id || !current?.online || current.task || submitting.value) {
      return { ok: false };
    }

    return runPublicationAction('unpublish', {
      fallbackError: '下架失败，请稍后重试',
      syncErrorCodes: [
        ApiErrorCode.PUBLICATION_NOT_ONLINE,
        ApiErrorCode.PUBLICATION_TASK_IN_PROGRESS,
      ],
      run: () => unpublishProject(id),
      onSuccess: (data, requestGeneration, responseSequence) => {
        applyResponse(data, requestGeneration, responseSequence, {
          settleUnseenWithoutPrevTask: true,
        });
        return true;
      },
    });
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
    queuedForcedPull = null;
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
    deploy,
    interruptPublish,
    unpublish,
    acknowledgeResult,
    clearActionError: () => {
      actionError.value = '';
    },
  };
};
