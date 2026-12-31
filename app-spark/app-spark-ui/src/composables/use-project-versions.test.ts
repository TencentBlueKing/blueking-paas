import assert from 'node:assert/strict';
import { afterEach, beforeEach, test } from 'node:test';
import { effectScope, nextTick, ref } from 'vue';
import type { EffectScope } from 'vue';

import type { ProjectVersionResponse } from '../http/types.ts';
import { callsOf, handlers, resetApi } from '../test-support/http-api.ts';
import { useProjectVersions } from './use-project-versions.ts';

const version = (patch: Partial<ProjectVersionResponse> = {}): ProjectVersionResponse => ({
  version_id: 'v20261125-123456-632',
  saved_at: '2026-11-25T12:34:56.632000+08:00',
  conversation_number: 2,
  summary: 'style(login): 仅加宽登录页按钮',
  summary_status: 'ready',
  is_latest: false,
  is_online: false,
  ...patch,
});

let activeScope: EffectScope | null = null;

const mountVersions = (initialProjectId = 'p1') => {
  const projectId = ref(initialProjectId);
  let api!: ReturnType<typeof useProjectVersions>;
  activeScope = effectScope();
  activeScope.run(() => {
    api = useProjectVersions(projectId);
  });
  return { projectId, api };
};

beforeEach(() => {
  resetApi();
});

afterEach(() => {
  activeScope?.stop();
  activeScope = null;
});

test('fetches versions on demand and selects is_latest by default', async () => {
  const v2 = version({ version_id: 'v20261125-123456-632', is_latest: true, is_online: true });
  const v1 = version({
    version_id: 'app-spark/checkpoint/run-1',
    conversation_number: 1,
    summary: '',
    summary_status: 'generating',
    is_latest: false,
    is_online: false,
  });
  handlers.listProjectVersions = async () => [v2, v1];

  const { api } = mountVersions('p1');
  assert.equal(callsOf('listProjectVersions').length, 0);

  await api.fetchVersions();
  assert.deepEqual(callsOf('listProjectVersions'), [['p1']]);
  assert.equal(api.versions.value.length, 2);
  assert.equal(api.selectedVersionId.value, v2.version_id);
  assert.equal(api.selectedVersion.value?.version_id, v2.version_id);

  // 摘要生成中仍可选中。
  api.selectVersion(v1.version_id);
  assert.equal(api.selectedVersionId.value, v1.version_id);
  assert.equal(api.selectedVersion.value?.summary_status, 'generating');
});

test('empty version list clears selection and marks loaded', async () => {
  handlers.listProjectVersions = async () => [];

  const { api } = mountVersions('p1');
  await api.fetchVersions();

  assert.equal(api.loaded.value, true);
  assert.deepEqual(api.versions.value, []);
  assert.equal(api.selectedVersionId.value, '');
  assert.equal(api.selectedVersion.value, null);
});

test('preserves valid user selection on refresh and resets when version disappears or preserveSelection is false', async () => {
  const v3 = version({ version_id: 'v3', is_latest: true });
  const v2 = version({ version_id: 'v2', is_latest: false });
  const v1 = version({ version_id: 'v1', is_latest: false });

  let serverList: ProjectVersionResponse[] = [v2, v1];
  handlers.listProjectVersions = async () => serverList;

  const { api } = mountVersions('p1');
  await api.fetchVersions();
  api.selectVersion('v1');

  // 新版本出现但 v1 仍在列表：preserveSelection=true 保留用户已选。
  serverList = [v3, v2, v1];
  await api.fetchVersions({ preserveSelection: true });
  assert.equal(api.selectedVersionId.value, 'v1');

  // 强制重置（如版本失效或重开浮层）回到最新。
  await api.fetchVersions({ preserveSelection: false });
  assert.equal(api.selectedVersionId.value, 'v3');

  // 选中的版本掉出列表时自动切回最新。
  api.selectVersion('v1');
  serverList = [v3, v2];
  await api.fetchVersions({ preserveSelection: true });
  assert.equal(api.selectedVersionId.value, 'v3');
});

test('switching projectId discards stale in-flight version list response', async () => {
  let resolveP1!: (data: ProjectVersionResponse[]) => void;
  handlers.listProjectVersions = (id: string) => {
    if (id === 'p1') {
      return new Promise((resolve) => {
        resolveP1 = resolve;
      });
    }
    return Promise.resolve([version({ version_id: 'p2-v1', is_latest: true })]);
  };

  const { projectId, api } = mountVersions('p1');
  const pendingP1 = api.fetchVersions();

  projectId.value = 'p2';
  await nextTick();
  await api.fetchVersions();
  assert.equal(api.selectedVersionId.value, 'p2-v1');

  resolveP1([version({ version_id: 'p1-v1', is_latest: true })]);
  await pendingP1;
  assert.equal(api.selectedVersionId.value, 'p2-v1');
  assert.deepEqual(api.versions.value.map(item => item.version_id), ['p2-v1']);
});

test('surfaces fetch error and recovers on retry', async () => {
  let fail = true;
  handlers.listProjectVersions = async () => {
    if (fail) throw new Error('网络超时');
    return [version({ version_id: 'v1', is_latest: true })];
  };

  const { api } = mountVersions('p1');
  const failed = await api.fetchVersions();
  assert.equal(failed, null);
  assert.equal(api.error.value, '网络超时');

  fail = false;
  const recovered = await api.fetchVersions();
  assert.equal(recovered?.length, 1);
  assert.equal(api.error.value, '');
  assert.equal(api.selectedVersionId.value, 'v1');
});

test('user selection made while fetchVersions(preserveSelection: false) is in flight is not overwritten when response lands', async () => {
  const v3 = version({ version_id: 'v3', is_latest: true });
  const v2 = version({ version_id: 'v2', is_latest: true });
  const v1 = version({ version_id: 'v1', is_latest: false });

  let resolveRefresh!: (data: ProjectVersionResponse[]) => void;
  let callCount = 0;
  handlers.listProjectVersions = () => {
    callCount += 1;
    if (callCount === 1) return Promise.resolve([v2, v1]);
    return new Promise((resolve) => {
      resolveRefresh = resolve;
    });
  };

  const { api } = mountVersions('p1');
  await api.fetchVersions({ preserveSelection: false });
  assert.equal(api.selectedVersionId.value, 'v2');

  // 模拟再次打开浮层或进入更新页时触发强制刷新，请求在途期间用户主动选中历史版本 v1。
  const pendingRefresh = api.fetchVersions({ preserveSelection: false });
  api.selectVersion('v1');
  assert.equal(api.selectedVersionId.value, 'v1');

  // 响应落地后仍包含 v1：保留用户刚刚显式选择的 v1，不被重置回新最新 v3。
  resolveRefresh([v3, version({ version_id: 'v2', is_latest: false }), v1]);
  await pendingRefresh;
  assert.equal(api.selectedVersionId.value, 'v1');

  // 若用户在刷新期间选的版本已从新列表中消失，则正常回退到新列表的 is_latest。
  const pendingSecondRefresh = api.fetchVersions({ preserveSelection: false });
  api.selectVersion('v1');
  resolveRefresh([v3, version({ version_id: 'v2', is_latest: false })]);
  await pendingSecondRefresh;
  assert.equal(api.selectedVersionId.value, 'v3');
});
