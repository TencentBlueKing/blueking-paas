import http, { resolveApiUrl } from './fetch';
import type { IFetchConfig } from './fetch';
import RequestError from './fetch/request-error';
import type {
  AuthenticatedUserResponse,
  ConversationAttachment,
  ConversationHistoryResponse,
  ConversationResponse,
  GitRepositoryResponse,
  ListConversationsQuery,
  ListHistoryQuery,
  ListUiEventsQuery,
  ModelCatalogResponse,
  MysqlAddonResponse,
  PagedConversationResponse,
  PagedProjectResponse,
  PageQuery,
  PreviewResponse,
  PreviewStartResponse,
  PublicationAppNameValidationRet,
  PublicationPublishRequest,
  PublicationResponse,
  ProjectFromPromptRequest,
  ProjectFromPromptResponse,
  ProjectIntRenamingResponse,
  ProjectRenameRequest,
  ProjectResponse,
  ProjectVersionResponse,
  PromptCommand,
  QueuedPrompt,
  RunStopResponse,
  RuntimeStateResponse,
  StartRunRequest,
  UiEventPageResponse,
} from './types';

export type {
  AgUiEvent,
  AnonymousUserResponse,
  AskUserAnswerInput,
  AskUserOption,
  AskUserQuestion,
  AskUserResponseInput,
  AuthenticatedUserResponse,
  ConversationAttachment,
  ConversationHistoryRecord,
  ConversationHistoryResponse,
  ConversationResponse,
  DevServerStatus,
  ErrorResponse,
  GitCommitIdentity,
  GitRepositoryResponse,
  GitRepositoryStatus,
  ListConversationsQuery,
  ListHistoryQuery,
  ListUiEventsQuery,
  ModelCatalogItem,
  ModelCatalogResponse,
  ModelCatalogSource,
  MysqlAddonResponse,
  MysqlConnectionResponse,
  MysqlConnectionStatus,
  MysqlPreviewStatus,
  MysqlProdStatus,
  PagedConversationResponse,
  PagedProjectResponse,
  PagedResponse,
  PageQuery,
  PendingQuestion,
  PreviewResponse,
  PreviewStartResponse,
  PublicationAppNameValidationRet,
  PublicationDevCenterLinks,
  PublicationFailure,
  PublicationOnlineVersion,
  PublicationPublishRequest,
  PublicationResponse,
  PublicationTask,
  PublicationTaskKind,
  PublicationTaskStage,
  PublicationUnseenResult,
  ProjectFromPromptRequest,
  ProjectFromPromptResponse,
  ProjectIntRenamingResponse,
  ProjectRenameRequest,
  ProjectResponse,
  ProjectVersionResponse,
  ProjectVersionSummaryStatus,
  QueuedPrompt,
  RunStopResponse,
  RuntimeStateResponse,
  StartRunRequest,
  UiEventPageResponse,
  UserInfoResponse,
  UserMessageRecord,
} from './types';

// 业务 API 前缀，不含 SITE_URL。绝对 BK_API_URL 只给本地 webpack 代理用
const apiPrefix = '/api-svc/api';

const createRequestError = async (response: Response, fallback: string) => {
  let detail = response.statusText || fallback;
  let data: any = null;
  try {
    data = await response.json();
    detail = data.detail || data.message || detail;
  } catch {
    // 非 JSON 错误保持 HTTP 状态文案。
  }
  return new RequestError(data?.code ?? response.status, detail, data);
};

export const getUserInfo = (): Promise<AuthenticatedUserResponse> => (
  http.get(`${apiPrefix}/accounts/userinfo/`, {}, { globalError: false })
);

/** 当前用户可用的模型目录。失败时由调用方降级到沙箱默认模型，不弹全局错误。 */
export const listModels = (): Promise<ModelCatalogResponse> => (
  http.get(`${apiPrefix}/models/`, {}, { globalError: false })
);

export const listProjects = (query: PageQuery = {}): Promise<PagedProjectResponse> => (
  http.get(`${apiPrefix}/projects/`, query)
);

/** 用用户的第一句话创建项目及承接首轮消息的会话。 */
export const createProjectFromPrompt = (
  payload: ProjectFromPromptRequest,
): Promise<ProjectFromPromptResponse> => (
  http.post(`${apiPrefix}/projects/-/create-from-prompt/`, payload, { globalError: false })
);

/** 查询从第一句话创建项目后触发的后台智能命名任务。 */
export const getProjectIntRenaming = (
  projectId: string,
): Promise<ProjectIntRenamingResponse> => (
  http.get(
    `${apiPrefix}/projects/${projectId}/int-renaming/`,
    {},
    { globalError: false },
  )
);

/** 修改当前用户自己的项目名称；名称不要求唯一。 */
export const renameProject = (
  projectId: string,
  payload: ProjectRenameRequest,
): Promise<ProjectResponse> => (
  http.post(`${apiPrefix}/projects/${projectId}/rename/`, payload, { globalError: false })
);

/** 删除项目。无请求体；成功后列表不再返回该项目。失败文案由确认框展示。 */
export const deleteProject = (projectId: string): Promise<void> => (
  http.delete(`${apiPrefix}/projects/${projectId}/`, {}, { globalError: false })
);

/** 项目在开发者中心的发布状态；任务进行中时由调用方每 6 秒轮询。 */
export const getPublication = (projectId: string): Promise<PublicationResponse> => (
  http.get(`${apiPrefix}/projects/${projectId}/publication/`, {}, { globalError: false })
);

/** 项目最近可发布的版本列表（跨会话按登记时间倒序，不含中断项）。 */
export const listProjectVersions = (projectId: string): Promise<ProjectVersionResponse[]> => (
  http.get(`${apiPrefix}/projects/${projectId}/versions/`, {}, { globalError: false })
);

/** 发布指定版本或最新可用版本。已发布项目调用同一接口即为更新版本。 */
export const publishProject = (
  projectId: string,
  payload: PublicationPublishRequest = {},
): Promise<PublicationResponse> => (
  http.post(
    `${apiPrefix}/projects/${projectId}/publication/publish/`,
    payload,
    { globalError: false },
  )
);

/** 中断进行中的发布或更新版本；不传请求体，202 返回完整状态快照。 */
export const interruptPublication = (projectId: string): Promise<PublicationResponse> => (
  http.post(
    `${apiPrefix}/projects/${projectId}/publication/interrupt/`,
    undefined,
    { globalError: false },
  )
);

/** 下架线上版本；不传请求体，202 返回完整状态快照。 */
export const unpublishProject = (projectId: string): Promise<PublicationResponse> => (
  http.post(
    `${apiPrefix}/projects/${projectId}/publication/unpublish/`,
    undefined,
    { globalError: false },
  )
);

/** 首次发布前检查蓝鲸应用名能否使用；只是提示，发布时后端会再校验一次。 */
export const validatePublicationAppName = (
  projectId: string,
  name: string,
  signal?: AbortSignal,
): Promise<PublicationAppNameValidationRet> => (
  http.get(
    `${apiPrefix}/projects/${projectId}/publication/app-name-validate/`,
    { name },
    { globalError: false, signal },
  )
);

/** 结果页展示并关闭后确认已读，之后不会再次展示一次性结果。 */
export const clearPublicationUnseenResult = (projectId: string): Promise<void> => (
  http.delete(
    `${apiPrefix}/projects/${projectId}/publication/unseen-result/`,
    {},
    { globalError: false },
  )
);

/**
 * 项目的 Git 仓库状态，其中 `archive_url` 是源码下载地址。项目尚未建仓时 404。
 */
export const getGitRepository = (projectId: string): Promise<GitRepositoryResponse> => (
  http.get(`${apiPrefix}/projects/${projectId}/git-repository/`, {}, { globalError: false })
);

/**
 * 查询项目 MySQL 增强服务的开通状态与预览 / 正式环境连接信息。
 *
 * 只读接口，不会申请或释放实例。由数据库页签在打开时查询，并在 `preview.status === 'requesting'`
 * 时轮询，因此关闭全局报错，错误交给页签自行展示重试入口。
 */
export const getProjectMysqlAddon = (projectId: string): Promise<MysqlAddonResponse> => (
  http.get(`${apiPrefix}/projects/${projectId}/addons/mysql/`, {}, { globalError: false })
);

export const listConversations = (
  projectId: string,
  query: ListConversationsQuery = {},
): Promise<PagedConversationResponse> => (
  http.get(`${apiPrefix}/projects/${projectId}/conversations/`, query)
);

export const createConversation = (projectId: string): Promise<RuntimeStateResponse> => (
  http.post(`${apiPrefix}/projects/${projectId}/conversations/`)
);

export const getConversation = (
  projectId: string,
  number: number,
  config: IFetchConfig = {},
): Promise<RuntimeStateResponse> => (
  http.get(`${apiPrefix}/projects/${projectId}/conversations/${number}/`, {}, config)
);

/**
 * 这个会话的工作区应用该去哪儿打开，以及此刻打不打得开。
 *
 * 会话一创建就可以问。`origin` 末尾带斜杠；`direct` 为 false 时先折回当前页面再当 iframe 的
 * src，为 true 时原样使用。能不能看只看 `dev_server_status`。Runtime 联系不上时仍是 200，
 * 地址照常返回，所以这里关掉全局报错：
 * 预览面板会每 5 秒打一次，一句 toast 不该跟着响。
 */
export const getConversationPreview = (
  projectId: string,
  number: number,
): Promise<PreviewResponse> => (
  http.get(
    `${apiPrefix}/projects/${projectId}/conversations/${number}/preview/`,
    {},
    { globalError: false },
  )
);

/**
 * 把会话的工作区应用拉起来，不等就绪就返回。
 *
 * 进入已有代码的项目时用：没有一轮对话，模型不会去拉起应用，预览会一直空着。会按需拉起 Agent
 * Runtime 并恢复工作区，可能要几秒到几十秒。应用已在跑就不动它，重复调用安全。是否起来了照常看
 * `getConversationPreview` 的 `dev_server_status`。失败不影响对话，所以关掉全局报错。
 */
export const startConversationPreview = (
  projectId: string,
  number: number,
): Promise<PreviewStartResponse> => (
  http.post(
    `${apiPrefix}/projects/${projectId}/conversations/${number}/preview/start/`,
    {},
    { globalError: false },
  )
);

export const closeConversation = (
  projectId: string,
  number: number,
): Promise<ConversationResponse> => (
  http.post(`${apiPrefix}/projects/${projectId}/conversations/${number}/close/`)
);

/** 拉取已入库的 AG-UI 事件，用于 SSE 意外中断后从 `since` 处追赶；完整历史请用 `listHistory` */
export const listUiEvents = (
  projectId: string,
  number: number,
  query: ListUiEventsQuery = {},
  config: IFetchConfig = {},
): Promise<UiEventPageResponse> => (
  http.get(`${apiPrefix}/projects/${projectId}/conversations/${number}/ui-events/`, query, config)
);

/**
 * 拉取一页展示历史（用户输入 + AG-UI 事件）。
 *
 * 不带游标时给的是**最新**的若干轮，往更早翻就一直用上一页的 `next_cursor`，直到它为 null。
 */
export const listHistory = (
  projectId: string,
  number: number,
  query: ListHistoryQuery = {},
): Promise<ConversationHistoryResponse> => (
  http.get(`${apiPrefix}/projects/${projectId}/conversations/${number}/history/`, query)
);

/** 原始单个附件。FormData 的 boundary 必须由浏览器生成，不能复用 JSON 请求封装。 */
export const uploadConversationAttachment = async (
  projectId: string,
  number: number,
  file: File,
  signal?: AbortSignal,
): Promise<ConversationAttachment> => {
  const formData = new FormData();
  formData.append('file', file, file.name);
  const response = await fetch(resolveApiUrl(
    `${apiPrefix}/projects/${projectId}/conversations/${number}/attachments/`,
  ), {
    method: 'POST',
    credentials: 'include',
    headers: {
      Accept: 'application/json',
      'X-Requested-With': 'fetch',
    },
    body: formData,
    signal,
  });
  if (!response.ok) throw await createRequestError(response, '文件上传失败');
  return response.json();
};

export const buildConversationAttachmentUrl = (
  projectId: string,
  number: number,
  attachmentId: string,
) => `${apiPrefix}/projects/${projectId}/conversations/${number}/attachments/${encodeURIComponent(attachmentId)}/content/`;

export const changeConversationPrompt = (
  projectId: string,
  number: number,
  runId: string,
  payload: PromptCommand,
): Promise<QueuedPrompt[]> => http.post(
  `${apiPrefix}/projects/${projectId}/conversations/${number}/runs/${encodeURIComponent(runId)}/prompts/`,
  payload,
  { globalError: false },
);

/**
 * 请求停止正在跑的那一轮，不等它收尾就返回。
 *
 * 被停下的一轮照常收尾：SSE 以 `RUN_FINISHED` 结束，会话状态的 `running` 变回 false。这一轮已经
 * 结束时回 409 `RUN_NOT_RUNNING`，由调用方决定怎么处理，所以关掉全局报错。
 */
export const stopConversationRun = (
  projectId: string,
  number: number,
  runId: string,
): Promise<RunStopResponse> => (
  http.post(
    `${apiPrefix}/projects/${projectId}/conversations/${number}/runs/${encodeURIComponent(runId)}/stop/`,
    {},
    { globalError: false },
  )
);

/**
 * 附着到正在跑的那一轮对话，返回从本轮首条事件起的 AG-UI SSE Response。
 *
 * 用于刷新页面或重新打开会话时接回实时流；这一轮已结束时回 409 `RUN_NOT_RUNNING`，
 * 由调用方回退到历史与轮询补齐。
 */
export const streamConversationRun = async (
  projectId: string,
  number: number,
  runId: string,
  signal?: AbortSignal,
): Promise<Response> => {
  const response = await fetch(resolveApiUrl(
    `${apiPrefix}/projects/${projectId}/conversations/${number}/runs/${encodeURIComponent(runId)}/stream/`,
  ), {
    method: 'GET',
    credentials: 'include',
    headers: {
      Accept: 'text/event-stream',
    },
    signal,
  });

  if (!response.ok) {
    throw await createRequestError(response, '连接对话事件流失败');
  }

  return response;
};

/** 发起一轮对话，返回 AG-UI SSE Response，调用方自行读流 */
export const startConversationRun = async (
  projectId: string,
  number: number,
  payload: StartRunRequest,
  signal?: AbortSignal,
): Promise<Response> => {
  const response = await fetch(resolveApiUrl(
    `${apiPrefix}/projects/${projectId}/conversations/${number}/runs/`,
  ), {
    method: 'POST',
    credentials: 'include',
    headers: {
      Accept: 'text/event-stream',
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(payload),
    signal,
  });

  if (!response.ok) {
    throw await createRequestError(response, '发起对话失败');
  }

  return response;
};
