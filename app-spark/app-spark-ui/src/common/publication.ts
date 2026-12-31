import type {
  ProjectVersionResponse,
  PublicationDevCenterLinks,
  PublicationFailure,
  PublicationOnlineVersion,
  PublicationPublishRequest,
  PublicationResponse,
  PublicationTask,
  PublicationUnseenResult,
} from '../http/types';

export type PublicationView =
  | 'loading'
  | 'load-error'
  | 'form'
  | 'update'
  | 'publishing'
  | 'unpublishing'
  | 'success'
  | 'unpublished'
  | 'online'
  | 'failed'
  | 'failure-detail';

export type PublicationManualPage = 'failure' | 'form' | 'update' | null;

export interface PublicationInterruptIntent {
  projectId: string;
  taskKey: string;
  accepted: boolean;
  onlineVersionId: string | null;
  onlinePublishedAt: string | null;
  lastFailureKey: string | null;
}

export type PublicationSettlement =
  | { type: 'interrupted' }
  | { type: 'result'; unseen: PublicationUnseenResult; fingerprint: string };

export interface PublicationNotice {
  theme: 'success' | 'error';
  message: string;
}

/**
 * 组装发布请求体。
 *
 * - 传入非空 `versionId` 时原样透传（原始 Git tag，不做改写）；不传时省略该字段，由后端发布最新版。
 * - `app_name` 仅在首次发布（`app_code === null`）时生效。
 */
export const createPublishRequest = (
  publication: PublicationResponse,
  options: { appName?: string; versionId?: string } = {},
): PublicationPublishRequest => {
  const payload: PublicationPublishRequest = {};
  if (options.versionId) payload.version_id = options.versionId;
  const name = options.appName?.trim();
  if (publication.app_code === null && name) payload.app_name = name;
  return payload;
};

/** 默认选中 `is_latest === true` 的版本；若无显式标记则兜底取第一项。 */
export const pickDefaultProjectVersionId = (
  versions: readonly ProjectVersionResponse[],
): string => (
  versions.find(item => item.is_latest)?.version_id ?? versions[0]?.version_id ?? ''
);

/** 刷新版本列表后收敛选中项：允许保留时优先保留用户已选且仍在列表中的版本，否则回到默认最新版。 */
export const resolveSelectedProjectVersionId = (
  versions: readonly ProjectVersionResponse[],
  currentVersionId: string,
  options: { preserveSelection?: boolean } = {},
): string => {
  if (
    options.preserveSelection
    && currentVersionId
    && versions.some(item => item.version_id === currentVersionId)
  ) {
    return currentVersionId;
  }
  return pickDefaultProjectVersionId(versions);
};

/** 展示版本变更说明文案；摘要未就绪或不可用时返回柔和占位文案，不影响选择与发布。 */
export const formatVersionSummary = (
  version: Pick<ProjectVersionResponse, 'summary' | 'summary_status'>,
): { text: string; muted: boolean } => {
  if (version.summary_status === 'ready' && version.summary.trim()) {
    return { text: version.summary.trim(), muted: false };
  }
  if (version.summary_status === 'generating') {
    return { text: '变更说明生成中…', muted: true };
  }
  return { text: '暂无变更说明', muted: true };
};

/** 已有线上版本且工作区出现了不同的新检查点时，才需要开放「更新版本」。 */
export const hasNewPublicationVersion = (publication: PublicationResponse | null): boolean => (
  Boolean(
    publication?.online
    && publication.latest_version_id
    && publication.latest_version_id !== publication.online.version_id,
  )
);

/** 兼容线上旧字段，并统一给发布面板提供开发者中心链接。 */
export const getPublicationLinks = (
  publication: PublicationResponse | null,
): PublicationDevCenterLinks | null => (
  publication?.dev_center_links ?? publication?.bkpaas_links ?? null
);

/** 用任务类型、目标版本与发起时间唯一标识一次后台任务。 */
export const getPublicationTaskKey = (task: PublicationTask | null | undefined): string | null => (
  task ? `${task.kind}:${task.version_id}:${task.started_at}` : null
);

/** 用失败记录自身字段构造指纹，区分历史失败与本次任务产生的新失败。 */
export const getPublicationFailureKey = (
  failure: PublicationFailure | null | undefined,
): string | null => (
  failure ? `${failure.kind}:${failure.version_id}:${failure.failed_at ?? ''}:${failure.error}` : null
);

/** 发起中断前记下基线快照；accepted 仅在 POST interrupt/ 返回 202 后置为 true。 */
export const createInterruptIntent = (
  projectId: string,
  publication: PublicationResponse,
): PublicationInterruptIntent | null => {
  if (!projectId || publication.task?.kind !== 'publish') return null;
  const taskKey = getPublicationTaskKey(publication.task);
  if (!taskKey) return null;
  return {
    projectId,
    taskKey,
    accepted: false,
    onlineVersionId: publication.online?.version_id ?? null,
    onlinePublishedAt: publication.online?.published_at ?? null,
    lastFailureKey: getPublicationFailureKey(publication.last_failure),
  };
};

const isSameOnlineVersion = (
  online: PublicationOnlineVersion | null,
  intent: PublicationInterruptIntent,
): boolean => (
  (online?.version_id ?? null) === intent.onlineVersionId
  && (online?.published_at ?? null) === intent.onlinePublishedAt
);

/** 构造一次未读结果的去重指纹，避免浮层关闭期间重复弹提醒。 */
export const getUnseenResultFingerprint = (
  publication: PublicationResponse,
): string | null => {
  const unseen = publication.unseen_result;
  if (!unseen) return null;
  if (unseen.status === 'failed') {
    const failureKey = getPublicationFailureKey(publication.last_failure);
    return `${unseen.kind}:failed:${failureKey ?? ''}`;
  }
  if (unseen.kind === 'publish') {
    return `publish:successful:${publication.online?.version_id ?? ''}:${publication.online?.published_at ?? ''}`;
  }
  return `unpublish:successful:${publication.app_code ?? ''}:${publication.latest_version_id ?? ''}`;
};

/**
 * 任务从进行中落到 task === null 时，统一归因本次终态。
 *
 * 后端不返回独立的 interrupted 终态：只有在当前会话已受理本次发布的中断、且线上版本未变、
 * 无新增失败且无 unseen_result 时，才认定为中断生效；若发布抢先成功或失败，按真实结果展示。
 */
export const resolveTaskSettlement = (
  projectId: string,
  prev: PublicationResponse | null,
  next: PublicationResponse,
  interruptIntent: PublicationInterruptIntent | null,
): PublicationSettlement | null => {
  if (!prev?.task || next.task) return null;
  const prevTaskKey = getPublicationTaskKey(prev.task);
  const fingerprint = getUnseenResultFingerprint(next);

  const matchedAcceptedInterrupt = Boolean(
    interruptIntent
    && interruptIntent.accepted
    && interruptIntent.projectId === projectId
    && interruptIntent.taskKey === prevTaskKey,
  );

  if (matchedAcceptedInterrupt && interruptIntent) {
    if (next.unseen_result && fingerprint) {
      return { type: 'result', unseen: next.unseen_result, fingerprint };
    }
    if (!isSameOnlineVersion(next.online, interruptIntent)) return null;
    if (getPublicationFailureKey(next.last_failure) !== interruptIntent.lastFailureKey) return null;
    return { type: 'interrupted' };
  }

  if (next.unseen_result && fingerprint) {
    return { type: 'result', unseen: next.unseen_result, fingerprint };
  }
  return null;
};

/** 工具栏按钮文案：优先按 task.kind 区分发布中与下架中。 */
export const getPublicationTriggerLabel = (publication: PublicationResponse | null): string => {
  if (publication?.task?.kind === 'unpublish') return '下架中…';
  if (publication?.task) return '发布中…';
  if (publication?.online) return '已发布';
  return '发布';
};

/**
 * 计算发布浮层当前视图。
 *
 * 先看 task.kind，再看 unseen_result.kind + status（下架成功时 online 为空，不能因此跳过结果页），
 * 再看用户主动切入的子页面，最后才按 online 是否存在落回已发布或表单页。
 */
export const resolvePublicationView = (
  publication: PublicationResponse | null,
  options: {
    loading: boolean;
    loadError: string;
    manualPage: PublicationManualPage;
  },
): PublicationView => {
  if (!publication) return options.loadError && !options.loading ? 'load-error' : 'loading';
  if (publication.task) {
    return publication.task.kind === 'unpublish' ? 'unpublishing' : 'publishing';
  }
  if (options.manualPage === 'form' && !publication.online) return 'form';
  if (publication.unseen_result) {
    if (
      publication.unseen_result.kind === 'unpublish'
      && publication.unseen_result.status === 'successful'
    ) {
      return 'unpublished';
    }
    if (
      publication.unseen_result.kind === 'publish'
      && publication.unseen_result.status === 'successful'
      && publication.online
    ) {
      return 'success';
    }
    if (publication.unseen_result.status === 'failed' && publication.last_failure) {
      return 'failed';
    }
  }
  if (options.manualPage === 'failure' && publication.last_failure) return 'failure-detail';
  if (publication.online) {
    return options.manualPage === 'update' ? 'update' : 'online';
  }
  return 'form';
};

/** 当前视图是否实际展示了未读任务结果页，仅此时才应在关闭浮层后确认已读。 */
export const isPublicationResultView = (view: PublicationView): boolean => (
  view === 'success' || view === 'failed' || view === 'unpublished'
);

/** 失败提示条前缀：先看 kind，不能用 is_update 把下架失败误判为更新版本失败。 */
export const getFailureBarLabel = (failure: PublicationFailure): string => {
  if (failure.kind === 'unpublish') return '最近一次下架';
  return failure.is_update ? '最近一次更新版本' : '上次发布';
};

/** 失败结果页与失败详情页的标题和说明文案。 */
export const getFailureViewCopy = (
  failure: PublicationFailure | null,
  hasOnline: boolean,
): { title: string; note: string } => {
  if (!failure) return { title: '发布失败', note: '' };
  if (failure.kind === 'unpublish') {
    return {
      title: '下架失败',
      note: hasOnline ? '项目仍在线上，其他人可以继续访问' : '',
    };
  }
  if (failure.is_update) {
    return {
      title: '更新版本失败',
      note: hasOnline ? '线上旧版本仍可正常访问' : '',
    };
  }
  return { title: '发布失败', note: '' };
};

/** 中断发布的行内二次确认文案：更新版本时明确带出当前线上版本。 */
export const getInterruptConfirmText = (
  task: PublicationTask | null | undefined,
  online: PublicationOnlineVersion | null | undefined,
): string => {
  if (task?.is_update && online?.version_id) {
    return `确认中断本次发布？线上会继续保持 ${online.version_id}。`;
  }
  return '确认中断本次发布？';
};

/** 浮层关闭期间任务结束时的一次性提示文案与主题。 */
export const getBackgroundFinishNotice = (unseen: PublicationUnseenResult): PublicationNotice => {
  if (unseen.kind === 'unpublish') {
    return unseen.status === 'successful'
      ? { theme: 'success', message: '下架成功' }
      : { theme: 'error', message: '下架失败，打开发布面板查看原因' };
  }
  return unseen.status === 'successful'
    ? { theme: 'success', message: '发布成功，点击「已发布」查看访问地址' }
    : { theme: 'error', message: '发布失败，打开发布面板查看原因' };
};
