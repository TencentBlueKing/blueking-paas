import assert from 'node:assert/strict';
import { test } from 'node:test';

import type {
  ProjectVersionResponse,
  PublicationFailure,
  PublicationOnlineVersion,
  PublicationResponse,
  PublicationTask,
} from '../http/types.ts';
import {
  createInterruptIntent,
  createPublishRequest,
  formatVersionSummary,
  getBackgroundFinishNotice,
  getFailureBarLabel,
  getFailureViewCopy,
  getInterruptConfirmText,
  getPublicationLinks,
  getPublicationTriggerLabel,
  getUnseenResultFingerprint,
  hasNewPublicationVersion,
  isPublicationResultView,
  pickDefaultProjectVersionId,
  resolvePublicationView,
  resolveSelectedProjectVersionId,
  resolveTaskSettlement,
} from './publication.ts';

const onlineV1: PublicationOnlineVersion = {
  version_id: 'app-spark/checkpoint/run-1',
  url: 'https://spark-demo.example.com/',
  published_at: '2026-12-15T03:13:40.756Z',
};

const onlineV2: PublicationOnlineVersion = {
  version_id: 'app-spark/checkpoint/run-2',
  url: 'https://spark-demo.example.com/',
  published_at: '2026-12-15T03:30:00.000Z',
};

const state = (patch: Partial<PublicationResponse> = {}): PublicationResponse => ({
  online: null,
  task: null,
  last_failure: null,
  unseen_result: null,
  app_code: null,
  default_app_name: 'SparkDemo',
  dev_center_links: null,
  latest_version_id: 'app-spark/checkpoint/run-2',
  ...patch,
});

const publishTask = (patch: Partial<PublicationTask> = {}): PublicationTask => ({
  kind: 'publish',
  version_id: 'app-spark/checkpoint/run-2',
  is_update: false,
  stage: 'deploying',
  started_at: '2026-12-15T03:26:44.000Z',
  ...patch,
});

const unpublishTask = (patch: Partial<PublicationTask> = {}): PublicationTask => ({
  kind: 'unpublish',
  version_id: onlineV1.version_id,
  is_update: true,
  stage: 'archiving',
  started_at: '2026-12-15T03:40:00.000Z',
  ...patch,
});

const failure = (patch: Partial<PublicationFailure> = {}): PublicationFailure => ({
  kind: 'publish',
  version_id: 'app-spark/checkpoint/run-2',
  is_update: false,
  error: 'Deployment failed',
  failed_at: '2026-12-15T03:20:00.000Z',
  detail_url: 'https://example.com/deployments/1',
  ...patch,
});

test('first publish sends only the trimmed application name when versionId is omitted', () => {
  assert.deepEqual(
    createPublishRequest(state(), { appName: '  SparkDemo  ' }),
    { app_name: 'SparkDemo' },
  );
});

test('an existing application without versionId sends empty payload to publish latest', () => {
  const request = createPublishRequest(
    state({ online: null, app_code: 'spark-demo' }),
    { appName: 'AnotherName' },
  );
  assert.deepEqual(request, {});
  assert.equal('version_id' in request, false);
});

test('specifying a version passes version_id verbatim including legacy path tags', () => {
  assert.deepEqual(
    createPublishRequest(state(), {
      appName: 'SparkDemo',
      versionId: 'v20261125-123456-632',
    }),
    {
      version_id: 'v20261125-123456-632',
      app_name: 'SparkDemo',
    },
  );
  assert.deepEqual(
    createPublishRequest(state({ app_code: 'spark-demo' }), {
      appName: 'Ignored',
      versionId: 'app-spark/checkpoint/run-1',
    }),
    {
      version_id: 'app-spark/checkpoint/run-1',
    },
  );
});

test('version selection helpers pick is_latest by default and preserve valid selection when requested', () => {
  const v2: ProjectVersionResponse = {
    version_id: 'v20261125-123456-632',
    saved_at: '2026-11-25T12:34:56.632000+08:00',
    conversation_number: 2,
    summary: 'style(login): 仅加宽登录页按钮',
    summary_status: 'ready',
    is_latest: true,
    is_online: true,
  };
  const v1: ProjectVersionResponse = {
    version_id: 'app-spark/checkpoint/run-1',
    saved_at: '2026-11-24T10:00:00.000000+08:00',
    conversation_number: 1,
    summary: '',
    summary_status: 'generating',
    is_latest: false,
    is_online: false,
  };

  assert.equal(pickDefaultProjectVersionId([]), '');
  assert.equal(pickDefaultProjectVersionId([v1, v2]), v2.version_id);
  assert.equal(
    resolveSelectedProjectVersionId([v2, v1], v1.version_id, { preserveSelection: true }),
    v1.version_id,
  );
  assert.equal(
    resolveSelectedProjectVersionId([v2, v1], v1.version_id, { preserveSelection: false }),
    v2.version_id,
  );
  assert.equal(
    resolveSelectedProjectVersionId([v2], v1.version_id, { preserveSelection: true }),
    v2.version_id,
  );
});

test('formatVersionSummary handles ready, generating, and unavailable summary states', () => {
  assert.deepEqual(
    formatVersionSummary({ summary: 'feat: 新增版本选择', summary_status: 'ready' }),
    { text: 'feat: 新增版本选择', muted: false },
  );
  assert.deepEqual(
    formatVersionSummary({ summary: '', summary_status: 'generating' }),
    { text: '变更说明生成中…', muted: true },
  );
  assert.deepEqual(
    formatVersionSummary({ summary: '', summary_status: 'unavailable' }),
    { text: '暂无变更说明', muted: true },
  );
});

test('resolvePublicationView supports update manualPage and prioritizes task and unseen_result over update', () => {
  // 停留在更新页：无任务、无未读结果时展示 update 表单。
  assert.equal(
    resolvePublicationView(state({ online: onlineV2 }), {
      loading: false,
      loadError: '',
      manualPage: 'update',
    }),
    'update',
  );
  // 更新页 → 任务进行中 → 展示 publishing。
  assert.equal(
    resolvePublicationView(state({ online: onlineV2, task: publishTask() }), {
      loading: false,
      loadError: '',
      manualPage: 'update',
    }),
    'publishing',
  );
  // 更新页期间新到达的未读成功/失败结果绝不能被 update 表单遮蔽。
  assert.equal(
    resolvePublicationView(
      state({
        online: onlineV2,
        unseen_result: { kind: 'publish', status: 'successful' },
      }),
      { loading: false, loadError: '', manualPage: 'update' },
    ),
    'success',
  );
  assert.equal(
    resolvePublicationView(
      state({
        online: onlineV2,
        last_failure: failure(),
        unseen_result: { kind: 'publish', status: 'failed' },
      }),
      { loading: false, loadError: '', manualPage: 'update' },
    ),
    'failed',
  );
  assert.equal(isPublicationResultView('success'), true);
  assert.equal(isPublicationResultView('failed'), true);
  assert.equal(isPublicationResultView('unpublished'), true);
  assert.equal(isPublicationResultView('update'), false);
  assert.equal(isPublicationResultView('online'), false);
  assert.equal(isPublicationResultView('form'), false);
});

test('update is available only when workspace latest differs from online', () => {
  assert.equal(hasNewPublicationVersion(state({ online: onlineV1 })), true);
  assert.equal(hasNewPublicationVersion(state({
    online: onlineV1,
    latest_version_id: onlineV1.version_id,
  })), false);
  assert.equal(hasNewPublicationVersion(state({ online: null })), false);
});

test('publication links support both current and deployed response field names', () => {
  const links = {
    logs: 'https://example.com/logs',
    deployments: 'https://example.com/deployments',
    env_vars: 'https://example.com/env-vars',
    members: 'https://example.com/members',
  };
  assert.deepEqual(getPublicationLinks(state({ dev_center_links: links })), links);
  assert.deepEqual(getPublicationLinks(state({
    dev_center_links: undefined,
    bkpaas_links: links,
  })), links);
});

test('trigger label distinguishes publishing, unpublishing, online and idle states', () => {
  assert.equal(getPublicationTriggerLabel(null), '发布');
  assert.equal(getPublicationTriggerLabel(state()), '发布');
  assert.equal(getPublicationTriggerLabel(state({ online: onlineV1 })), '已发布');
  assert.equal(getPublicationTriggerLabel(state({ task: publishTask() })), '发布中…');
  assert.equal(getPublicationTriggerLabel(state({ online: onlineV1, task: unpublishTask() })), '下架中…');
});

test('resolvePublicationView checks task.kind and unseen_result.kind before online', () => {
  const baseOpts = { loading: false, loadError: '', manualPage: null } as const;

  assert.equal(
    resolvePublicationView(state({ online: onlineV1, task: unpublishTask() }), baseOpts),
    'unpublishing',
  );
  assert.equal(
    resolvePublicationView(state({ online: onlineV1, task: publishTask({ is_update: true }) }), baseOpts),
    'publishing',
  );
  // 下架成功后 online 为 null，但必须先展示一次性下架成功页，不能跳过结果页直接回表单。
  assert.equal(
    resolvePublicationView(state({
      online: null,
      app_code: 'p-1',
      unseen_result: { kind: 'unpublish', status: 'successful' },
    }), baseOpts),
    'unpublished',
  );
  // 点击「重新发布」后手动切回表单页。
  assert.equal(
    resolvePublicationView(state({
      online: null,
      app_code: 'p-1',
      unseen_result: { kind: 'unpublish', status: 'successful' },
    }), { loading: false, loadError: '', manualPage: 'form' }),
    'form',
  );
  // 下架失败保留 online 与 last_failure，先展示失败结果页。
  assert.equal(
    resolvePublicationView(state({
      online: onlineV1,
      last_failure: failure({ kind: 'unpublish', is_update: true }),
      unseen_result: { kind: 'unpublish', status: 'failed' },
    }), baseOpts),
    'failed',
  );
  // 已读后回到已发布页，点击提示条「查看」进入 failure-detail。
  assert.equal(
    resolvePublicationView(state({
      online: onlineV1,
      last_failure: failure({ kind: 'unpublish', is_update: true }),
    }), { loading: false, loadError: '', manualPage: 'failure' }),
    'failure-detail',
  );
});

test('failure labels and view copy check kind before is_update', () => {
  const unpublishFailure = failure({ kind: 'unpublish', is_update: true });
  assert.equal(getFailureBarLabel(unpublishFailure), '最近一次下架');
  assert.deepEqual(getFailureViewCopy(unpublishFailure, true), {
    title: '下架失败',
    note: '项目仍在线上，其他人可以继续访问',
  });

  const updateFailure = failure({ kind: 'publish', is_update: true });
  assert.equal(getFailureBarLabel(updateFailure), '最近一次更新版本');
  assert.deepEqual(getFailureViewCopy(updateFailure, true), {
    title: '更新版本失败',
    note: '线上旧版本仍可正常访问',
  });

  const firstFailure = failure({ kind: 'publish', is_update: false });
  assert.equal(getFailureBarLabel(firstFailure), '上次发布');
  assert.deepEqual(getFailureViewCopy(firstFailure, false), {
    title: '发布失败',
    note: '',
  });
});

test('interrupt confirmation copy uses current online version on update', () => {
  assert.equal(
    getInterruptConfirmText(publishTask({ is_update: false }), null),
    '确认中断本次发布？',
  );
  assert.equal(
    getInterruptConfirmText(publishTask({ is_update: true, version_id: 'v3' }), {
      ...onlineV1,
      version_id: 'v2',
    }),
    '确认中断本次发布？线上会继续保持 v2。',
  );
});

test('resolveTaskSettlement confirms interruption only for accepted local intent with unchanged baseline', () => {
  const historicalFailure = failure({
    kind: 'publish',
    version_id: 'app-spark/checkpoint/run-0',
    is_update: true,
    failed_at: '2026-12-15T01:00:00.000Z',
  });
  const runningUpdate = state({
    online: onlineV1,
    task: publishTask({ is_update: true }),
    last_failure: historicalFailure,
  });
  const intent = createInterruptIntent('p-1', runningUpdate);
  assert.ok(intent);
  intent.accepted = true;

  // 中断生效：task 清空、online 保持原版本、历史失败不变且无 unseen_result → 认定为中断成功。
  assert.deepEqual(
    resolveTaskSettlement('p-1', runningUpdate, state({
      online: onlineV1,
      task: null,
      last_failure: historicalFailure,
      unseen_result: null,
    }), intent),
    { type: 'interrupted' },
  );

  // 发布抢先成功：不能提示已中断，应按真实成功结果结算。
  const raceWon = resolveTaskSettlement('p-1', runningUpdate, state({
    online: onlineV2,
    task: null,
    last_failure: null,
    unseen_result: { kind: 'publish', status: 'successful' },
  }), intent);
  assert.equal(raceWon?.type, 'result');
  if (raceWon?.type === 'result') {
    assert.deepEqual(raceWon.unseen, { kind: 'publish', status: 'successful' });
  }

  // 发布抢先成功但 unseen_result 已被其他标签页消费：online 已变化，绝不误报已中断。
  assert.equal(
    resolveTaskSettlement('p-1', runningUpdate, state({
      online: onlineV2,
      task: null,
      last_failure: null,
      unseen_result: null,
    }), intent),
    null,
  );

  // 未受理中断（例如 409）或刷新后无本地意图：不补弹中断成功。
  assert.equal(
    resolveTaskSettlement('p-1', runningUpdate, state({
      online: onlineV1,
      task: null,
      last_failure: historicalFailure,
      unseen_result: null,
    }), { ...intent, accepted: false }),
    null,
  );
  assert.equal(
    resolveTaskSettlement('p-1', runningUpdate, state({
      online: onlineV1,
      task: null,
      last_failure: historicalFailure,
      unseen_result: null,
    }), null),
    null,
  );

  // 切项目后不跨项目误报。
  assert.equal(
    resolveTaskSettlement('p-2', runningUpdate, state({
      online: onlineV1,
      task: null,
      last_failure: historicalFailure,
      unseen_result: null,
    }), intent),
    null,
  );
});

test('resolveTaskSettlement emits result settlement for unpublish completion and failure', () => {
  const runningUnpublish = state({
    online: onlineV1,
    task: unpublishTask(),
    app_code: 'p-1',
  });

  const ok = resolveTaskSettlement('p-1', runningUnpublish, state({
    online: null,
    task: null,
    app_code: 'p-1',
    unseen_result: { kind: 'unpublish', status: 'successful' },
  }), null);
  assert.equal(ok?.type, 'result');
  if (ok?.type === 'result') {
    assert.deepEqual(ok.unseen, { kind: 'unpublish', status: 'successful' });
  }

  const failed = resolveTaskSettlement('p-1', runningUnpublish, state({
    online: onlineV1,
    task: null,
    app_code: 'p-1',
    last_failure: failure({ kind: 'unpublish', is_update: true }),
    unseen_result: { kind: 'unpublish', status: 'failed' },
  }), null);
  assert.equal(failed?.type, 'result');
  if (failed?.type === 'result') {
    assert.deepEqual(failed.unseen, { kind: 'unpublish', status: 'failed' });
  }
});

test('background finish notices match task kind and status', () => {
  assert.deepEqual(
    getBackgroundFinishNotice({ kind: 'publish', status: 'successful' }),
    { theme: 'success', message: '发布成功，点击「已发布」查看访问地址' },
  );
  assert.deepEqual(
    getBackgroundFinishNotice({ kind: 'publish', status: 'failed' }),
    { theme: 'error', message: '发布失败，打开发布面板查看原因' },
  );
  assert.deepEqual(
    getBackgroundFinishNotice({ kind: 'unpublish', status: 'successful' }),
    { theme: 'success', message: '下架成功' },
  );
  assert.deepEqual(
    getBackgroundFinishNotice({ kind: 'unpublish', status: 'failed' }),
    { theme: 'error', message: '下架失败，打开发布面板查看原因' },
  );
});

test('getUnseenResultFingerprint is deterministic for unpublish success snapshots', () => {
  const unpublished = state({
    online: null,
    app_code: 'p-1',
    latest_version_id: 'v2',
    unseen_result: { kind: 'unpublish', status: 'successful' },
  });
  const first = getUnseenResultFingerprint(unpublished);
  const second = getUnseenResultFingerprint(unpublished);
  assert.equal(first, 'unpublish:successful:p-1:v2');
  assert.equal(first, second);
});
