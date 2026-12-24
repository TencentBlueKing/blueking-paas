import assert from 'node:assert/strict';
import { afterEach, beforeEach, test } from 'node:test';
import { effectScope, nextTick, ref } from 'vue';
import type { EffectScope } from 'vue';

import { ApiErrorCode } from '../http/error-codes.ts';
import RequestError from '../http/fetch/request-error.ts';
import type { MysqlAddonResponse, MysqlConnectionResponse } from '../http/types.ts';
import { callsOf, handlers, resetApi } from '../test-support/http-api.ts';
import { useMysqlAddon } from './use-mysql-addon.ts';

const emptyConn = <S extends MysqlConnectionResponse['status']>(
  status: S,
): MysqlConnectionResponse<S> => ({
  status,
  host: null,
  port: null,
  name: null,
  username: null,
  password: null,
});

const activeConn = (
  patch: Partial<MysqlConnectionResponse<'active'>> = {},
): MysqlConnectionResponse<'active'> => ({
  status: 'active',
  host: '10.0.0.1',
  port: 3306,
  name: 'db-demo',
  username: 'user-demo',
  password: 'secret',
  ...patch,
});

const snapshot = (patch: Partial<MysqlAddonResponse> = {}): MysqlAddonResponse => ({
  enabled: false,
  preview: emptyConn('not_enabled'),
  prod: emptyConn('not_enabled'),
  ...patch,
});

const wait = (ms = 0) => new Promise(resolve => setTimeout(resolve, ms));

let activeScope: EffectScope | null = null;

const mountMysqlAddon = (initialProjectId = 'p1', initialActive = false, pollIntervalMs = 20) => {
  const projectId = ref(initialProjectId);
  const active = ref(initialActive);
  let api!: ReturnType<typeof useMysqlAddon>;
  activeScope = effectScope();
  activeScope.run(() => {
    api = useMysqlAddon(projectId, active, { pollIntervalMs });
  });
  return { projectId, active, api };
};

beforeEach(() => {
  resetApi();
});

afterEach(() => {
  activeScope?.stop();
  activeScope = null;
});

test('does not fetch while inactive and fetches once when database tab opens', async () => {
  handlers.getProjectMysqlAddon = async () => snapshot();

  const { active, api } = mountMysqlAddon('p1', false);
  await wait();
  assert.equal(callsOf('getProjectMysqlAddon').length, 0);
  assert.equal(api.addon.value, null);

  active.value = true;
  await nextTick();
  await wait();
  assert.deepEqual(callsOf('getProjectMysqlAddon'), [['p1']]);
  assert.equal(api.addon.value?.enabled, false);
});

test('polls while preview.status is requesting and stops once active', async () => {
  let count = 0;
  handlers.getProjectMysqlAddon = async () => {
    count += 1;
    if (count < 3) {
      return snapshot({ enabled: false, preview: emptyConn('requesting') });
    }
    return snapshot({
      enabled: true,
      preview: activeConn(),
      prod: emptyConn('not_published'),
    });
  };

  const { api } = mountMysqlAddon('p1', true, 15);
  await wait(80);

  assert.equal(api.addon.value?.enabled, true);
  assert.equal(api.addon.value?.preview.status, 'active');
  assert.equal(api.polling.value, false);
  const callsAfterReady = callsOf('getProjectMysqlAddon').length;
  assert.equal(callsAfterReady, 3);

  await wait(40);
  assert.equal(callsOf('getProjectMysqlAddon').length, callsAfterReady);
});

test('pauses polling when leaving database tab and refreshes when returning', async () => {
  handlers.getProjectMysqlAddon = async () => snapshot({
    enabled: false,
    preview: emptyConn('requesting'),
  });

  const { active } = mountMysqlAddon('p1', true, 15);
  await wait(25);
  const callsBeforeLeave = callsOf('getProjectMysqlAddon').length;
  assert.ok(callsBeforeLeave >= 1);

  active.value = false;
  await nextTick();
  await wait(45);
  assert.equal(callsOf('getProjectMysqlAddon').length, callsBeforeLeave);

  active.value = true;
  await nextTick();
  await wait(10);
  assert.ok(callsOf('getProjectMysqlAddon').length > callsBeforeLeave);
});

test('markCreationRequested starts polling and clears once preview becomes active', async () => {
  let count = 0;
  handlers.getProjectMysqlAddon = async () => {
    count += 1;
    if (count === 1) return snapshot();
    return snapshot({
      enabled: true,
      preview: activeConn(),
      prod: emptyConn('not_published'),
    });
  };

  const { api } = mountMysqlAddon('p1', true, 15);
  await wait();
  assert.equal(callsOf('getProjectMysqlAddon').length, 1);
  assert.equal(api.awaitingCreation.value, false);

  api.markCreationRequested();
  assert.equal(api.awaitingCreation.value, true);
  await wait(40);

  assert.equal(api.addon.value?.preview.status, 'active');
  assert.equal(api.awaitingCreation.value, false);
});

test('stops polling on 401 and 404 errors', async () => {
  handlers.getProjectMysqlAddon = async () => {
    throw new RequestError(ApiErrorCode.RESOURCE_NOT_FOUND, '项目不存在');
  };

  const { api } = mountMysqlAddon('p1', true, 15);
  api.markCreationRequested();
  await wait(50);

  assert.equal(api.loadError.value, '项目不存在');
  assert.equal(api.awaitingCreation.value, false);
  assert.equal(callsOf('getProjectMysqlAddon').length, 1);
});

test('switching projectId discards stale in-flight response from previous project', async () => {
  let resolveP1!: (data: MysqlAddonResponse) => void;
  handlers.getProjectMysqlAddon = (id: string) => {
    if (id === 'p1') {
      return new Promise((resolve) => {
        resolveP1 = resolve;
      });
    }
    return Promise.resolve(snapshot({
      enabled: true,
      preview: activeConn({ name: 'db-p2' }),
      prod: emptyConn('not_published'),
    }));
  };

  const { projectId, api } = mountMysqlAddon('p1', true, 20);
  await wait();

  projectId.value = 'p2';
  await nextTick();
  await wait();
  assert.equal(api.addon.value?.preview.name, 'db-p2');

  resolveP1(snapshot({
    enabled: true,
    preview: activeConn({ name: 'db-p1' }),
    prod: emptyConn('not_provisioned'),
  }));
  await wait();
  assert.equal(api.addon.value?.preview.name, 'db-p2');
});

test('syncAfterChatTurn keeps awaitingCreation and polling when final refresh fails until service becomes active', async () => {
  let count = 0;
  handlers.getProjectMysqlAddon = async () => {
    count += 1;
    if (count === 1) return snapshot();
    if (count === 2) throw new Error('临时网络超时');
    return snapshot({
      enabled: true,
      preview: activeConn({ name: 'db-created' }),
      prod: emptyConn('not_published'),
    });
  };

  const { api } = mountMysqlAddon('p1', true, 15);
  await wait();
  assert.equal(api.addon.value?.enabled, false);

  api.markCreationRequested();
  const turnResult = await api.syncAfterChatTurn();
  assert.equal(turnResult, null);
  // 刷新失败时仍保留旧快照，但暴露错误并保持等待/轮询，不提前解除创建等待状态。
  assert.equal(api.loadError.value, '临时网络超时');
  assert.equal(api.awaitingCreation.value, true);
  assert.equal(api.polling.value, true);

  await wait(35);
  assert.equal(api.addon.value?.preview.status, 'active');
  assert.equal(api.addon.value?.preview.name, 'db-created');
  assert.equal(api.loadError.value, '');
  assert.equal(api.awaitingCreation.value, false);
  assert.equal(api.polling.value, false);
});

test('syncAfterChatTurn clears awaitingCreation only when fresh response is not requesting', async () => {
  let status: 'not_enabled' | 'requesting' = 'requesting';
  handlers.getProjectMysqlAddon = async () => snapshot({
    enabled: false,
    preview: emptyConn(status),
  });

  const { api } = mountMysqlAddon('p1', true, 40);
  await wait();

  api.markCreationRequested();
  const whileRequesting = await api.syncAfterChatTurn();
  assert.equal(whileRequesting?.preview.status, 'requesting');
  assert.equal(api.awaitingCreation.value, true);

  status = 'not_enabled';
  const afterStopped = await api.syncAfterChatTurn();
  assert.equal(afterStopped?.preview.status, 'not_enabled');
  assert.equal(api.awaitingCreation.value, false);
  assert.equal(api.polling.value, false);
});

test('multiple forced refreshes during an in-flight GET coalesce into a single follow-up GET', async () => {
  let resolveFirst!: (data: MysqlAddonResponse) => void;
  let count = 0;
  handlers.getProjectMysqlAddon = () => {
    count += 1;
    if (count === 1) {
      return new Promise((resolve) => {
        resolveFirst = resolve;
      });
    }
    return Promise.resolve(snapshot({
      enabled: true,
      preview: activeConn({ name: `db-v${count}` }),
      prod: emptyConn('not_published'),
    }));
  };

  const { api } = mountMysqlAddon('p1', true, 50);
  await wait();
  assert.equal(callsOf('getProjectMysqlAddon').length, 1);

  const forcedA = api.refresh();
  const forcedB = api.refresh();

  resolveFirst(snapshot());
  const [resA, resB] = await Promise.all([forcedA, forcedB]);

  assert.equal(callsOf('getProjectMysqlAddon').length, 2);
  assert.equal(resA?.preview.name, 'db-v2');
  assert.equal(resB?.preview.name, 'db-v2');
  assert.equal(api.addon.value?.preview.name, 'db-v2');
});
