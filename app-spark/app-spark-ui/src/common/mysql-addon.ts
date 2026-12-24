import type {
  MysqlAddonResponse,
  MysqlConnectionResponse,
  MysqlPreviewStatus,
  MysqlProdStatus,
} from '../http/types';

export type MysqlEnv = 'preview' | 'prod';
export type MysqlPanelView = 'loading' | 'load-error' | 'unavailable' | 'onboarding' | 'env';
export type MysqlEnvBodyView = 'credentials' | 'onboarding' | 'prod-not-provisioned' | 'unavailable';
export type MysqlEnvDot = 'ready' | 'pending' | 'unavailable' | null;

export type MysqlCredentialKey = 'host' | 'port' | 'name' | 'username' | 'password';

export interface MysqlCredentialField {
  key: MysqlCredentialKey;
  label: string;
  secret?: boolean;
}

export interface MysqlOnboardingFeature {
  icon: 'zap' | 'table-2' | 'layers';
  title: string;
  desc: string;
}

export const MYSQL_CREATE_PROMPT = '初始化 AppSpark 平台提供的数据库';
export const MYSQL_CLEAR_DATA_PROMPT = '清空当前预览环境数据库中的所有数据';
export const MYSQL_REPORT_MIGRATION_PROMPT = '报告当前数据库的 migration 状态';

export const MYSQL_CREDENTIAL_TIP = '凭据信息将通过环境变量注入到项目运行环境中。';
export const MYSQL_PROD_DISABLED_TIP = '将在项目发布后可用';

export const MYSQL_ONBOARDING_FEATURES: readonly MysqlOnboardingFeature[] = [
  {
    icon: 'zap',
    title: '方便快捷',
    desc: '通过和 AI 对话，快速完成数据库申请与初始化。',
  },
  {
    icon: 'table-2',
    title: '在线管理',
    desc: '通过平台提供的在线工具，完成表结构管理、数据查询等操作。',
  },
  {
    icon: 'layers',
    title: '多环境隔离',
    desc: '两套数据库，分别对应 预览 和 正式（发布后） 环境，通过隔离来保证安全。',
  },
];

export const MYSQL_CREDENTIAL_FIELDS: readonly MysqlCredentialField[] = [
  { key: 'host', label: '主机地址 (host)' },
  { key: 'port', label: '端口号 (port)' },
  { key: 'name', label: '数据库名 (name)' },
  { key: 'username', label: '用户名 (username)' },
  { key: 'password', label: '密码 (password)', secret: true },
];

/**
 * 决定数据库页签顶层视图。
 *
 * `preview.status === 'unavailable'` 即使出现在 `enabled === false` 下也不能当作未开通，
 * 必须走暂不可用视图提示重试。
 */
export const resolveMysqlPanelView = (
  addon: MysqlAddonResponse | null,
  options: { loading: boolean; loadError: string },
): MysqlPanelView => {
  if (!addon) return options.loadError && !options.loading ? 'load-error' : 'loading';
  if (!addon.enabled) {
    return addon.preview.status === 'unavailable' ? 'unavailable' : 'onboarding';
  }
  return 'env';
};

/**
 * 是否允许切换到「正式环境」页签。
 *
 * `not_published`（尚未发布到开发者中心）与 `not_enabled` 时置灰并提示「将在项目发布后可用」；
 * 已发布后的 `not_provisioned`、`active`、`unavailable` 均开放切换。
 */
export const canAccessProdEnv = (addon: MysqlAddonResponse | null): boolean => {
  if (!addon?.enabled) return false;
  return addon.prod.status !== 'not_enabled' && addon.prod.status !== 'not_published';
};

/** 「正式环境」页签右侧的状态小圆点。 */
export const getProdTabDot = (addon: MysqlAddonResponse | null): MysqlEnvDot => {
  if (!addon || !canAccessProdEnv(addon)) return null;
  if (addon.prod.status === 'active') return 'ready';
  if (addon.prod.status === 'not_provisioned') return 'pending';
  if (addon.prod.status === 'unavailable') return 'unavailable';
  return null;
};

/** 已启用视图下，按当前环境与对应状态决定主体渲染内容。 */
export const resolveMysqlEnvBodyView = (
  addon: MysqlAddonResponse,
  env: MysqlEnv,
): MysqlEnvBodyView => {
  if (env === 'preview') {
    const status: MysqlPreviewStatus = addon.preview.status;
    if (status === 'active') return 'credentials';
    if (status === 'unavailable') return 'unavailable';
    return 'onboarding';
  }
  const status: MysqlProdStatus = addon.prod.status;
  if (status === 'active') return 'credentials';
  if (status === 'unavailable') return 'unavailable';
  return 'prod-not-provisioned';
};

/** 是否正在创建预览库（接口报 `requesting` 或前端刚通过对话发起创建）。 */
export const isPreviewCreating = (
  addon: MysqlAddonResponse | null,
  awaitingCreation: boolean,
): boolean => Boolean(awaitingCreation || addon?.preview.status === 'requesting');

/** `preview.status === 'requesting'` 或刚触发对话建库时需要轮询。 */
export const shouldPollMysqlAddon = (
  addon: MysqlAddonResponse | null,
  awaitingCreation: boolean,
): boolean => isPreviewCreating(addon, awaitingCreation);

/** 读取单个凭据字段的展示/复制字符串；仅 `active` 且非空时有值。 */
export const formatCredentialValue = (
  connection: MysqlConnectionResponse | null | undefined,
  key: MysqlCredentialKey,
): string => {
  if (!connection || connection.status !== 'active') return '';
  const value = connection[key];
  return value === null || value === undefined ? '' : String(value);
};

/** 读取在线管理链接；仅 `active` 且为合法 http(s) 地址时返回，避免渲染无效或非安全协议链接。 */
export const getMysqlAdminUrl = (
  connection: MysqlConnectionResponse | null | undefined,
): string => {
  if (!connection || connection.status !== 'active') return '';
  const raw = typeof connection.admin_url === 'string' ? connection.admin_url.trim() : '';
  if (!raw) return '';
  try {
    const parsed = new URL(raw);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? raw : '';
  } catch {
    return '';
  }
};
