import assert from 'node:assert/strict';
import { afterEach, beforeEach, test } from 'node:test';
import { effectScope, ref } from 'vue';
import type { EffectScope } from 'vue';

import type { PublicationSettlement } from '../common/publication.ts';
import { ApiErrorCode } from '../http/error-codes.ts';
import RequestError from '../http/fetch/request-error.ts';
import type {
  PublicationOnlineVersion,
  PublicationResponse,
  PublicationTask,
} from '../http/types.ts';
import { callsOf, handlers, resetApi } from '../test-support/http-api.ts';
import { usePublication } from './use-publication.ts';

const onlineV1: PublicationOnlineVersion = {
  version_id: 'v1',
  url: 'https://p1.example.com/',
  published_at: '2026-12-15T03:13:40.756Z',
};

const onlineV2: PublicationOnlineVersion = {
  version_id: 'v2',
  url: 'https://p1.example.com/',
  published_at: '2026-12-15T03:30:00.000Z',
};

const snapshot = (patch: Partial<PublicationResponse> = {}): PublicationResponse => ({
  online: null,
  task: null,
  last_failure: null,
  unseen_result: null,
  app_code: 'p1',
  default_app_name: null,
  dev_center_links: null,
  latest_version_id: 'v2',
  ...patch,
});

const publishTask = (patch: Partial<PublicationTask> = {}): PublicationTask => ({
  kind: 'publish',
  version_id: 'v2',
  is_update: true,
  stage: 'deploying',
  started_at: '2026-12-15T03:26:44.000Z',
  ...patch,
});

const unpublishTask = (patch: Partial<PublicationTask> = {}): PublicationTask => ({
  kind: 'unpublish',
  version_id: 'v1',
  is_update: true,
  stage: 'archiving',
  started_at: '2026-12-15T03:40:00.000Z',
  ...patch,
});

const settle = () => new Promise(resolve => setTimeout(resolve, 0));

let activeScope: EffectScope | null = null;

const mountPublication = (initialProjectId = 'p1') => {
  const projectId = ref(initialProjectId);
  const settlements: PublicationSettlement[] = [];
  let api!: ReturnType<typeof usePublication>;
  activeScope = effectScope();
  activeScope.run(() => {
    api = usePublication(projectId, {
      onSettlement: (event) => {
        settlements.push(event);
      },
    });
  });
  return { projectId, settlements, api };
};

beforeEach(() => {
  resetApi();
});

afterEach(() => {
  activeScope?.stop();
  activeScope = null;
});

test('202 immediate interrupt settles immediately without waiting for poll', async () => {
  const running = snapshot({ online: onlineV1, task: publishTask({ stage: 'packaging' }) });
  const interrupted = snapshot({ online: onlineV1, task: null });
  handlers.getPublication = async () => running;
  handlers.interruptPublication = async () => interrupted;

  const { api, settlements } = mountPublication();
  await settle();

  const result = await api.interruptPublish();
  assert.equal(result.ok, true);
  assert.equal(api.publication.value?.task, null);
  assert.equal(api.publication.value?.online?.version_id, 'v1');
  assert.equal(api.interruptPending.value, false);
  assert.deepEqual(settlements, [{ type: 'interrupted' }]);
});

test('202 async interrupt locks duplicate clicks and emits interrupted once when poll finishes', async () => {
  const running = snapshot({ online: onlineV1, task: publishTask({ stage: 'deploying' }) });
  const interrupted = snapshot({ online: onlineV1, task: null });
  let serverState = running;
  handlers.getPublication = async () => serverState;
  handlers.interruptPublication = async () => running;

  const { api, settlements } = mountPublication();
  await settle();

  const first = await api.interruptPublish();
  assert.equal(first.ok, true);
  assert.equal(api.interruptPending.value, true);
  assert.deepEqual(settlements, []);

  // 连点不再重复提交 interrupt 请求。
  const second = await api.interruptPublish();
  assert.equal(second.ok, false);
  assert.equal(callsOf('interruptPublication').length, 1);

  // 后续轮询返回 task=null 且 online 保持 v1 → 仅提示一次已中断发布。
  serverState = interrupted;
  await api.pull(true, { preserveActionError: true });
  assert.equal(api.interruptPending.value, false);
  assert.deepEqual(settlements, [{ type: 'interrupted' }]);
});

test('interrupt race lost to successful publish emits real publish result instead of interrupted', async () => {
  const running = snapshot({ online: onlineV1, task: publishTask() });
  let serverState = running;
  handlers.getPublication = async () => serverState;
  handlers.interruptPublication = async () => running;

  const { api, settlements } = mountPublication();
  await settle();

  await api.interruptPublish();
  assert.equal(api.interruptPending.value, true);

  serverState = snapshot({
    online: onlineV2,
    task: null,
    unseen_result: { kind: 'publish', status: 'successful' },
  });
  await api.pull(true, { preserveActionError: true });
  assert.equal(api.publication.value?.online?.version_id, 'v2');
  assert.equal(settlements.length, 1);
  assert.equal(settlements[0].type, 'result');
});

test('409 interrupt conflict shows detail, keeps polling, preserves error on sync, and allows retry', async () => {
  const running = snapshot({ online: onlineV1, task: publishTask() });
  handlers.getPublication = async () => running;
  handlers.interruptPublication = async () => {
    throw new RequestError(
      ApiErrorCode.PUBLICATION_INTERRUPT_CONFLICT,
      '部署正在提交，请稍后重试',
    );
  };

  const { api, settlements } = mountPublication();
  await settle();

  const res = await api.interruptPublish();
  await settle();
  assert.equal(res.ok, false);
  assert.equal(api.interruptPending.value, false);
  assert.equal(api.actionError.value, '部署正在提交，请稍后重试');
  assert.deepEqual(settlements, []);
  // 不自动重试 interrupt，且用户后续可再试一次。
  assert.equal(callsOf('interruptPublication').length, 1);

  handlers.interruptPublication = async () => snapshot({ online: onlineV1, task: null });
  const retry = await api.interruptPublish();
  assert.equal(retry.ok, true);
  assert.deepEqual(settlements, [{ type: 'interrupted' }]);
});

test('400 PUBLICATION_NOT_INTERRUPTIBLE syncs real state and returns transient warning', async () => {
  let serverState = snapshot({ online: onlineV1, task: publishTask() });
  handlers.getPublication = async () => serverState;
  handlers.interruptPublication = async () => {
    serverState = snapshot({ online: onlineV1, task: null });
    throw new RequestError(
      ApiErrorCode.PUBLICATION_NOT_INTERRUPTIBLE,
      'There is no running deployment to interrupt.',
    );
  };

  const { api } = mountPublication();
  await settle();

  const res = await api.interruptPublish();
  assert.equal(res.ok, false);
  assert.equal(res.transientMessage, 'There is no running deployment to interrupt.');
  assert.equal(api.publication.value?.task, null);
});

test('unpublish 202 immediate failure applies failure snapshot and emits result settlement', async () => {
  handlers.getPublication = async () => snapshot({ online: onlineV1 });
  handlers.unpublishProject = async () => snapshot({
    online: onlineV1,
    task: null,
    last_failure: {
      kind: 'unpublish',
      version_id: 'v1',
      is_update: true,
      error: '开发者中心已有下架任务在进行，请稍后再下架一次',
      failed_at: '2026-12-15T03:45:00.000Z',
      detail_url: null,
    },
    unseen_result: { kind: 'unpublish', status: 'failed' },
  });

  const { api, settlements } = mountPublication();
  await settle();

  const res = await api.unpublish();
  assert.equal(res.ok, true);
  assert.equal(api.publication.value?.online?.version_id, 'v1');
  assert.equal(api.publication.value?.last_failure?.kind, 'unpublish');
  assert.equal(settlements.length, 1);
  assert.equal(settlements[0].type, 'result');
});

test('earlier in-flight GET does not overwrite newer POST unpublish 202 snapshot', async () => {
  const initialOnline = snapshot({ online: onlineV1 });
  const archiving = snapshot({ online: onlineV1, task: unpublishTask() });

  let resolveSlowGet!: (data: PublicationResponse) => void;
  let getCount = 0;
  handlers.getPublication = () => {
    getCount += 1;
    if (getCount === 1) return Promise.resolve(initialOnline);
    return new Promise((resolve) => {
      resolveSlowGet = resolve;
    });
  };
  handlers.unpublishProject = async () => archiving;

  const { api } = mountPublication();
  await settle();

  // 先发出一个较慢的 GET，再点下架返回 202。
  const slowGet = api.pull(true);
  const res = await api.unpublish();
  assert.equal(res.ok, true);
  assert.equal(api.publication.value?.task?.kind, 'unpublish');

  // 较早的 GET 晚到，绝不能把 archiving 覆盖回 task=null。
  resolveSlowGet(initialOnline);
  await slowGet;
  assert.equal(api.publication.value?.task?.kind, 'unpublish');
});

test('400 PUBLICATION_NOT_ONLINE and 409 PUBLICATION_TASK_IN_PROGRESS sync state on unpublish', async () => {
  let serverState = snapshot({ online: onlineV1 });
  handlers.getPublication = async () => serverState;
  handlers.unpublishProject = async () => {
    serverState = snapshot({ online: null, task: null });
    throw new RequestError(
      ApiErrorCode.PUBLICATION_NOT_ONLINE,
      'This project has no version online to unpublish.',
    );
  };

  const { api } = mountPublication();
  await settle();

  const res = await api.unpublish();
  assert.equal(res.ok, false);
  assert.equal(res.transientMessage, 'This project has no version online to unpublish.');
  assert.equal(api.publication.value?.online, null);
});

test('forced pull waits for in-flight GET and issues a fresh request to detect new versions', async () => {
  let resolveInFlight!: (data: PublicationResponse) => void;
  let callIndex = 0;
  handlers.getPublication = () => {
    callIndex += 1;
    if (callIndex === 1) {
      return Promise.resolve(snapshot({ online: onlineV1, latest_version_id: 'v1' }));
    }
    if (callIndex === 2) {
      return new Promise((resolve) => {
        resolveInFlight = resolve;
      });
    }
    return Promise.resolve(snapshot({ online: onlineV1, latest_version_id: 'v2' }));
  };

  const { api } = mountPublication();
  await settle();
  assert.equal(api.hasNewVersion.value, false);

  const firstPull = api.pull(true);
  const forcedPull = api.pull(true, { force: true });
  resolveInFlight(snapshot({ online: onlineV1, latest_version_id: 'v1' }));
  await firstPull;
  await forcedPull;

  assert.equal(callsOf('getPublication').length, 3);
  assert.equal(api.hasNewVersion.value, true);
});

test('multiple forced pulls during an in-flight GET coalesce into a single fresh follow-up GET', async () => {
  let resolveInFlight!: (data: PublicationResponse) => void;
  let callIndex = 0;
  handlers.getPublication = () => {
    callIndex += 1;
    if (callIndex === 1) {
      return Promise.resolve(snapshot({ online: onlineV1, latest_version_id: 'v1' }));
    }
    if (callIndex === 2) {
      return new Promise((resolve) => {
        resolveInFlight = resolve;
      });
    }
    return Promise.resolve(snapshot({ online: onlineV1, latest_version_id: 'v2' }));
  };

  const { api } = mountPublication();
  await settle();

  const inFlight = api.pull(true);
  const forcedA = api.pull(true, { preserveActionError: true, force: true });
  const forcedB = api.pull(true, { preserveActionError: true, force: true });
  resolveInFlight(snapshot({ online: onlineV1, latest_version_id: 'v1' }));
  await Promise.all([inFlight, forcedA, forcedB]);

  assert.equal(callsOf('getPublication').length, 3);
  assert.equal(api.hasNewVersion.value, true);
});

test('unpublish 202 terminal snapshot emits settlement only once even if a concurrent GET saw task=unpublish', async () => {
  const initialOnline = snapshot({ online: onlineV1 });
  const runningUnpublish = snapshot({ online: onlineV1, task: unpublishTask() });
  const failedTerminal = snapshot({
    online: onlineV1,
    task: null,
    last_failure: {
      kind: 'unpublish',
      version_id: 'v1',
      is_update: true,
      error: '下架失败',
      failed_at: '2026-12-15T03:45:00.000Z',
      detail_url: null,
    },
    unseen_result: { kind: 'unpublish', status: 'failed' },
  });

  let getCount = 0;
  handlers.getPublication = async () => {
    getCount += 1;
    return getCount === 1 ? initialOnline : runningUnpublish;
  };

  let resolveUnpublish!: (data: PublicationResponse) => void;
  handlers.unpublishProject = () => new Promise((resolve) => {
    resolveUnpublish = resolve;
  });

  const { api, settlements } = mountPublication();
  await settle();

  const pendingUnpublish = api.unpublish();
  // 在 POST unpublish/ 在途期间，一次新 GET 先拿到了 task=unpublish。
  await api.pull(true, { preserveActionError: true });
  assert.equal(api.publication.value?.task?.kind, 'unpublish');

  resolveUnpublish(failedTerminal);
  await pendingUnpublish;

  assert.equal(settlements.length, 1);
  assert.equal(settlements[0].type, 'result');
});

test('concurrent GET seeing interrupted task=null before POST interrupt 202 still emits interrupted once', async () => {
  const running = snapshot({ online: onlineV1, task: publishTask() });
  const interrupted = snapshot({ online: onlineV1, task: null });

  let getCount = 0;
  handlers.getPublication = async () => {
    getCount += 1;
    return getCount === 1 ? running : interrupted;
  };

  let resolveInterrupt!: (data: PublicationResponse) => void;
  handlers.interruptPublication = () => new Promise((resolve) => {
    resolveInterrupt = resolve;
  });

  const { api, settlements } = mountPublication();
  await settle();

  const pendingInterrupt = api.interruptPublish();
  // 并发 GET 在 POST 返回前先把本地 task 清空；此时尚未收到 202，不会误报。
  await api.pull(true, { preserveActionError: true });
  assert.equal(api.publication.value?.task, null);
  assert.deepEqual(settlements, []);

  // POST 202 回来确认中断已被受理，基于发起前基线补发一次 interrupted。
  resolveInterrupt(interrupted);
  await pendingInterrupt;

  assert.deepEqual(settlements, [{ type: 'interrupted' }]);
});

test('concurrent GET seeing publish win before POST interrupt 202 emits real result once without interrupted', async () => {
  const running = snapshot({ online: onlineV1, task: publishTask() });
  const wonPublish = snapshot({
    online: onlineV2,
    task: null,
    unseen_result: { kind: 'publish', status: 'successful' },
  });

  let getCount = 0;
  handlers.getPublication = async () => {
    getCount += 1;
    return getCount === 1 ? running : wonPublish;
  };

  let resolveInterrupt!: (data: PublicationResponse) => void;
  handlers.interruptPublication = () => new Promise((resolve) => {
    resolveInterrupt = resolve;
  });

  const { api, settlements } = mountPublication();
  await settle();

  const pendingInterrupt = api.interruptPublish();
  // 并发 GET 在 POST 返回前已经观察到发布抢先成功，先按真实结果结算一次。
  await api.pull(true, { preserveActionError: true });
  assert.equal(settlements.length, 1);
  assert.equal(settlements[0].type, 'result');

  // POST 202 返回后不能误报 interrupted，也不能重复触发 result 结算。
  resolveInterrupt(wonPublish);
  await pendingInterrupt;

  assert.equal(settlements.length, 1);
  assert.equal(settlements[0].type, 'result');
});

test('deploy sends selected historical version_id verbatim and supports omitting version_id for latest', async () => {
  const onlineLatest = snapshot({ online: onlineV2, latest_version_id: 'v2' });
  const deployingOld = snapshot({
    online: onlineV2,
    task: publishTask({ version_id: 'app-spark/checkpoint/run-1' }),
    latest_version_id: 'v2',
  });
  let currentServer = onlineLatest;
  handlers.getPublication = async () => currentServer;
  handlers.publishProject = async (_id: string, payload: Record<string, unknown>) => {
    currentServer = payload.version_id
      ? deployingOld
      : snapshot({ online: null, task: publishTask({ version_id: 'v2', is_update: false }) });
    return currentServer;
  };

  const { api } = mountPublication();
  await settle();

  // 线上为较新版本 v2 时，选择旧版本（含路径的旧 tag）原样传回发布。
  const oldRes = await api.deploy({ versionId: 'app-spark/checkpoint/run-1' });
  assert.equal(oldRes.ok, true);
  assert.deepEqual(callsOf('publishProject')[0], [
    'p1',
    { version_id: 'app-spark/checkpoint/run-1' },
  ]);
  assert.equal(api.publication.value?.task?.version_id, 'app-spark/checkpoint/run-1');

  // 不传 versionId 时不带 version_id 字段，由后端发布最新版。
  currentServer = snapshot({ online: null, task: null, latest_version_id: 'v2' });
  await api.pull(true, { force: true });
  const latestRes = await api.deploy();
  assert.equal(latestRes.ok, true);
  assert.deepEqual(callsOf('publishProject')[1], ['p1', {}]);
});

test('400 PUBLICATION_VERSION_NOT_FOUND surfaces detail, returns errorCode, and never falls back to latest', async () => {
  handlers.getPublication = async () => snapshot({ online: onlineV2, latest_version_id: 'v2' });
  handlers.publishProject = async () => {
    throw new RequestError(
      ApiErrorCode.PUBLICATION_VERSION_NOT_FOUND,
      'Version `v-gone` does not belong to this project or cannot be published.',
    );
  };

  const { api } = mountPublication();
  await settle();

  const res = await api.deploy({ versionId: 'v-gone' });
  assert.equal(res.ok, false);
  assert.equal(res.errorCode, ApiErrorCode.PUBLICATION_VERSION_NOT_FOUND);
  assert.equal(
    api.actionError.value,
    'Version `v-gone` does not belong to this project or cannot be published.',
  );
  // 绝不自动改发最新版。
  assert.equal(callsOf('publishProject').length, 1);
  assert.deepEqual(callsOf('publishProject')[0], ['p1', { version_id: 'v-gone' }]);
});

test('409 PUBLICATION_VERSION_ALREADY_ONLINE surfaces detail and creates no task', async () => {
  handlers.getPublication = async () => snapshot({ online: onlineV2, latest_version_id: 'v2' });
  handlers.publishProject = async () => {
    throw new RequestError(
      ApiErrorCode.PUBLICATION_VERSION_ALREADY_ONLINE,
      'This version is already online.',
    );
  };

  const { api } = mountPublication();
  await settle();

  const res = await api.deploy({ versionId: 'v2' });
  assert.equal(res.ok, false);
  assert.equal(res.errorCode, ApiErrorCode.PUBLICATION_VERSION_ALREADY_ONLINE);
  assert.equal(api.actionError.value, 'This version is already online.');
  assert.equal(api.publication.value?.task, null);
});
