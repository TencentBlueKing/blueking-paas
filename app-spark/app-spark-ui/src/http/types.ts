/** 分页查询 */
export interface PageQuery {
  page?: number;
  page_size?: number | null;
}

export interface PagedResponse<T> {
  items: T[];
  count: number;
}

export interface ErrorResponse {
  detail: string;
}

/** GET /accounts/userinfo/ 已登录 */
export interface AuthenticatedUserResponse {
  authenticated: true;
  username: string;
  display_name: string;
  tenant_id: string | null;
}

/** GET /accounts/userinfo/ 未登录（401） */
export interface AnonymousUserResponse {
  authenticated: false;
  login_url: string;
}

export type UserInfoResponse = AuthenticatedUserResponse | AnonymousUserResponse;

export interface ProjectRenameRequest {
  /** 不要求唯一，1-20 个字符 */
  name: string;
}

export interface ProjectResponse {
  id: string;
  name: string;
  created_at: string;
  updated_at: string;
}

export interface ProjectFromPromptRequest {
  content: string;
  model_id?: string;
}

export interface ProjectFromPromptResponse {
  project: ProjectResponse;
  conversation: ConversationResponse;
}

export interface ProjectIntRenamingResponse {
  status: 'pending' | 'completed' | 'failed';
  name: string | null;
  completed_at: string | null;
  error_at: string | null;
  error_msg: string;
}

export type PagedProjectResponse = PagedResponse<ProjectResponse>;

export interface PublicationOnlineVersion {
  version_id: string;
  url: string;
  published_at: string | null;
}

export type PublicationTaskKind = 'publish' | 'unpublish';

export type PublicationTaskStage = 'binding' | 'packaging' | 'uploading' | 'deploying' | 'archiving';

export interface PublicationTask {
  kind: PublicationTaskKind;
  version_id: string;
  is_update: boolean;
  stage: PublicationTaskStage;
  started_at: string;
}

export interface PublicationFailure {
  kind: PublicationTaskKind;
  version_id: string;
  is_update: boolean;
  error: string;
  failed_at: string | null;
  detail_url: string | null;
}

export interface PublicationUnseenResult {
  kind: PublicationTaskKind;
  status: 'successful' | 'failed';
}

export interface PublicationDevCenterLinks {
  logs: string;
  deployments: string;
  env_vars: string;
  members: string;
}

export interface PublicationResponse {
  online: PublicationOnlineVersion | null;
  task: PublicationTask | null;
  last_failure: PublicationFailure | null;
  unseen_result: PublicationUnseenResult | null;
  app_code: string | null;
  default_app_name: string | null;
  /** 当前接口契约字段；部分已部署环境仍返回旧字段 bkpaas_links。 */
  dev_center_links?: PublicationDevCenterLinks | null;
  bkpaas_links?: PublicationDevCenterLinks | null;
  latest_version_id: string | null;
}

export type ProjectVersionSummaryStatus = 'generating' | 'ready' | 'unavailable';

/** GET /projects/{id}/versions/ 项目最近可发布的检查点版本。 */
export interface ProjectVersionResponse {
  /** 原始 Git tag，发布时原样传回；旧版本可能带路径，版本号不按浏览器时区解析。 */
  version_id: string;
  /** 检查点登记时间（ISO 8601）。 */
  saved_at: string;
  /** 来源会话序号。 */
  conversation_number: number;
  /** 变更说明，未生成时为空字符串。 */
  summary: string;
  /** 摘要状态：generating / ready / unavailable，未就绪不影响选择与发布。 */
  summary_status: ProjectVersionSummaryStatus;
  /** 不指定版本时会发布的最新版本。 */
  is_latest: boolean;
  /** 当前正在提供线上服务的版本。 */
  is_online: boolean;
}

export interface PublicationPublishRequest {
  /** 可选，传了就发布该版本（原样传 Git tag）；不传仍发布最新版。 */
  version_id?: string;
  app_name?: string;
}

/** 首次发布时某个蓝鲸应用名能否使用。 */
export interface PublicationAppNameValidationRet {
  /** 按开发者中心规则过滤、截断后实际会用的名称；什么也不剩时为空字符串。 */
  name: string;
  is_available: boolean;
  /** 开发者中心的错误码。`unique` 表示已被占用；其余原样传来。能用时为 null。 */
  problem: string | null;
  message: string | null;
}

/** Agent 提交代码时用的机器身份，不是终端用户。 */
export interface GitCommitIdentity {
  author_name: string;
  author_email: string;
}

/** 建仓进度：`pending` 等待初始化，`ready` 初始化完成，`failed` 初始化失败。 */
export type GitRepositoryStatus = 'pending' | 'ready' | 'failed';

/** GET /projects/{id}/git-repository/ 仓库状态，不含凭据明文。 */
export interface GitRepositoryResponse {
  owner: string;
  name: string;
  default_branch: string;
  status: GitRepositoryStatus;
  status_detail: string;
  clone_url: string;
  created_at: string;
  updated_at: string;
  commit: GitCommitIdentity;
  /**
   * 下载已保存源码（zip）的地址；远端仓库还没建起来时为 null。
   *
   * 可能是站内路径（含后端 `FORCE_SCRIPT_NAME` 前缀），也可能是带协议的绝对地址，交给
   * `resolveApiUrl` 分辨即可。
   *
   * 下到的是 Agent **最后一次成功保存**的那一版，不是运行中 Runtime 工作区的实时状态；文件名里
   * 带 commit 短 SHA，据此可分辨拿到的是哪一版。
   */
  archive_url: string | null;
}

export interface ListConversationsQuery extends PageQuery {
  is_live?: boolean | null;
}

export interface ConversationResponse {
  number: number;
  conversation_id: string;
  is_live: boolean;
  created_at: string;
  closed_at: string | null;
}

export type PagedConversationResponse = PagedResponse<ConversationResponse>;

export interface AskUserOption {
  label: string;
  description?: string;
}

export interface AskUserQuestion {
  question: string;
  header: string;
  options: AskUserOption[];
  multi_select: boolean;
}

export interface PendingQuestion {
  tool_call_id: string;
  questions: AskUserQuestion[];
}

export interface AskUserAnswerInput {
  header: string;
  selected: string[];
  custom_answer?: string | null;
}

export interface AskUserResponseInput {
  tool_call_id: string;
  answers: AskUserAnswerInput[];
  cancelled?: boolean;
}

export type DeliveryHint = 'sending' | 'unconfirmed';

export const PromptPriority = { WHEN_IDLE: 'when_idle', ASAP: 'asap' } as const;
export type PromptPriority = typeof PromptPriority[keyof typeof PromptPriority];

export const PromptEditAction = { PROMOTE: 'promote', REMOVE: 'remove' } as const;
export type PromptEditAction = typeof PromptEditAction[keyof typeof PromptEditAction];

export interface QueuedPromptAttachment {
  id: string;
  filename: string;
  mime_type: string;
  size: number;
  url?: string;
}

export interface QueuedPrompt {
  id: string;
  content: string;
  priority: PromptPriority;
  attachments?: QueuedPromptAttachment[];
}

export type PromptCommand =
  | { content: string; priority: PromptPriority; attachment_ids?: string[] }
  | { id: string; action: PromptEditAction };

export interface RuntimeStateResponse {
  number: number;
  conversation_id: string;
  is_live: boolean;
  closed_at: string | null;
  model: string | null;
  context_version: number;
  log_seq: number;
  ui_event_seq: number;
  running: boolean;
  /**
   * 活跃 Runtime 报的 dev server 状态。没有 origin：预览地址以
   * `GET .../conversations/{number}/preview/` 为准。
   */
  dev_server_status: DevServerStatus | null;
  replication_pending: boolean;
  /**
   * 下一轮能不能直接用现有的运行环境。为 false 时（首次对话、空闲回收后、Agent 不可用、
   * 到了最长存活期）下一轮要先花几十秒准备运行环境。
   */
  runtime_ready: boolean;
  /**
   * 正在跑的那一轮的 run ID，停止接口用它点名；没有在跑的一轮时为 null。
   * 刷新过页面就没有 SSE 里的 runId 了，只能从这里拿。
   */
  run_id?: string | null;
  /** 仅当前 Runtime 正在执行的这一轮有队列。 */
  queued_prompts?: QueuedPrompt[];
  /** 上一轮通过 ask_user_question 暂停后挂起、等待用户回答的问题列表。 */
  pending_questions?: PendingQuestion[];
  /** 最新一条后台预写消息的只读发送提示：`sending` 表示等待发送中，`unconfirmed` 表示超过等待窗口未确认。 */
  delivery_hint?: DeliveryHint | null;
}

/**
 * 工作区应用此刻能不能服务，和「有没有预览地址」是两回事。
 *
 * 四个字符串把「进程还在」和「端口已经能应答」拆开。只有 `ready` 才能把 origin 挂上 iframe；
 * `starting` 是还在等端口，不是失败。`null` 表示没有 Runtime，或有但问不到。
 */
export type DevServerStatus = 'not_started' | 'starting' | 'ready' | 'stopped';

/** GET .../conversations/{number}/preview/ */
export interface PreviewResponse {
  /**
   * 末尾带斜杠，ready 之后作为 iframe 的 src。
   * direct 为 false 时是 API 上的 /preview/app/ 路径；为 true 时是沙箱暴露的主机，沙箱重建后会变。
   */
  origin: string;
  direct: boolean;
  dev_server_status: DevServerStatus | null;
}

/** POST .../conversations/{number}/preview/start/ */
export interface PreviewStartResponse {
  /**
   * starting：已在拉起，或本来就在跑；no_project：工作区里还没有可启动的项目，不是错误。
   */
  outcome: 'starting' | 'no_project';
}

/** POST .../conversations/{number}/runs/{run_id}/stop/，202：停止请求已交给 Runtime */
export interface RunStopResponse {
  run_id: string;
}

export type ModelCatalogSource = 'bkaidev' | 'direct';

export interface ModelCatalogItem {
  id: string;
  name: string;
  context_window: number | null;
  supports_vision: boolean;
}

export interface ModelCatalogResponse {
  source: ModelCatalogSource;
  /** 平台是否允许用户在会话中切换模型 */
  allow_user_switch: boolean;
  /** 用户不选时使用的模型 ID，可能不在 models 中 */
  default_model_id: string;
  models: ModelCatalogItem[];
}

export interface ConversationAttachment {
  id: string;
  filename: string;
  mime_type: string;
  size: number;
  /** 历史里的附件可能已经不可用，此时不再请求内容地址。 */
  url: string | null;
  created_at: string;
}

export interface StartRunRequest {
  content?: string;
  model_id?: string;
  attachment_ids?: string[];
  ask_user_responses?: AskUserResponseInput[];
}

export interface ListUiEventsQuery {
  since?: number;
  limit?: number | null;
}

export type AgUiEvent = Record<string, unknown>;

export interface UiEventPageResponse {
  since: number;
  last_seq: number;
  exhausted: boolean;
  records: AgUiEvent[];
}

/**
 * 发起新一轮的用户输入单独存储；同轮追加的输入只出现在 AG-UI 投递事件中。
 */
export interface UserMessageRecord {
  /** 后端的消息 ID，可用于去重 */
  id: number;
  run_id: string | null;
  /** 插在该 UI event 序号之后，0 表示所有事件之前 */
  after_seq: number;
  created_at: string;
  content: string;
  attachments: ConversationAttachment[];
  /** 后台预写消息被 Runtime 明确拒绝或准备失败时记录的错误信息；其余情况为空串。 */
  delivery_error?: string;
}

/** 一条展示历史，两个字段恰好一个非空。 */
export interface ConversationHistoryRecord {
  ui_event: AgUiEvent | null;
  user_message: UserMessageRecord | null;
}

export interface ListHistoryQuery {
  /** 上一页返回的 `next_cursor`；不传则读最新一页 */
  cursor?: string;
  /** 本页覆盖几轮对话，默认由后端决定 */
  runs?: number;
  /** 附着到进行中实时流时排除该轮已落库的 `ui_event`，保留其用户输入并对齐分页与水位 */
  exclude_run_id?: string;
}

/**
 * 一页展示历史。
 *
 * 分页是往**更早**的方向翻的：不带游标拿到的是最新的若干轮，之后一直用上一页的 `next_cursor`
 * 往前取。页内记录始终是对话正序。
 *
 * 一页是若干个**完整的 run**，不是固定条数，所以 `records` 的长度是浮动的。页边界卡在 run 边界
 * 上，是因为回放事件流要靠一个有状态的 reducer（见 `services/agent/ag-ui.ts`）：切在一次工具调用
 * 中间，那次调用在界面上就永远停在「正在执行」。
 */
export interface ConversationHistoryResponse {
  records: ConversationHistoryRecord[];
  /** 取更早一页时原样回传；null 表示已经到会话开头，没有更早的内容了 */
  next_cursor: string | null;
  /** AG-UI 事件频道当前的最后一个游标，可直接当 ui-events 的 `since` 用 */
  last_seq: number;
}

/** 预览环境 MySQL 连接状态。 */
export type MysqlPreviewStatus =
  | 'not_enabled'
  | 'requesting'
  | 'active'
  | 'released'
  | 'unavailable';

/** 正式环境 MySQL 连接状态。 */
export type MysqlProdStatus =
  | 'not_enabled'
  | 'not_published'
  | 'not_provisioned'
  | 'active'
  | 'unavailable';

export type MysqlConnectionStatus = MysqlPreviewStatus | MysqlProdStatus;

/** 某一环境的 MySQL 连接信息；仅 `status === 'active'` 时连接字段有值。 */
export interface MysqlConnectionResponse<S extends MysqlConnectionStatus = MysqlConnectionStatus> {
  status: S;
  host: string | null;
  port: number | null;
  name: string | null;
  username: string | null;
  password: string | null;
  /** 动态签发的在线管理页面链接（含短时效鉴权凭证，不要缓存或写入日志）。 */
  admin_url?: string | null;
}

/** GET /projects/{id}/addons/mysql/ 只读查询结果。 */
export interface MysqlAddonResponse {
  /** 项目是否已成功启用 MySQL；首次申请中为 false，预览实例释放后仍为 true。 */
  enabled: boolean;
  preview: MysqlConnectionResponse<MysqlPreviewStatus>;
  prod: MysqlConnectionResponse<MysqlProdStatus>;
}
