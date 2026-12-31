import { computed, onScopeDispose, ref, watch } from 'vue';
import type { Ref } from 'vue';
import {
  pickDefaultProjectVersionId,
  resolveSelectedProjectVersionId,
} from '@/common/publication';
import { listProjectVersions } from '@/http/api';
import type { ProjectVersionResponse } from '@/http/types';

const readableErrorMessage = (error: unknown, fallback: string) => {
  if (!(error instanceof Error)) return fallback;
  const message = error.message.trim();
  if (!message || error instanceof SyntaxError || /is not valid JSON|Unexpected token/i.test(message)) {
    return fallback;
  }
  return message;
};

export interface FetchProjectVersionsOptions {
  /** 是否在当前选中版本仍存在于新列表中时保持用户选择；默认 true。 */
  preserveSelection?: boolean;
}

/**
 * 管理当前项目可发布版本列表及表单选中态。
 *
 * 按需在发布浮层打开、进入更新版本页或收到版本失效错误时拉取，避免项目页静默发起多余请求；
 * 通过 `generation` 与 `latestFetchId` 隔离切项目和并发刷新，确保陈旧响应不会覆盖最新列表。
 */
export const useProjectVersions = (projectId: Ref<string>) => {
  const versions = ref<ProjectVersionResponse[]>([]);
  const selectedVersionId = ref('');
  const loading = ref(false);
  const loaded = ref(false);
  const error = ref('');

  let generation = 0;
  let latestFetchId = 0;
  // 区分「请求发起前的旧选择」与「请求在途期间的用户新选择」，避免刷新落地时静默覆盖用户刚点的版本。
  let selectionRevision = 0;

  const selectedVersion = computed(
    () => versions.value.find(item => item.version_id === selectedVersionId.value) ?? null,
  );

  const fetchVersions = async (
    options: FetchProjectVersionsOptions = {},
  ): Promise<ProjectVersionResponse[] | null> => {
    const id = projectId.value;
    if (!id) {
      versions.value = [];
      selectedVersionId.value = '';
      loaded.value = false;
      error.value = '';
      return [];
    }

    const requestGeneration = generation;
    const fetchId = ++latestFetchId;
    const startSelectionRevision = selectionRevision;
    const preserveSelection = options.preserveSelection ?? true;
    loading.value = true;
    error.value = '';

    try {
      const list = await listProjectVersions(id);
      if (requestGeneration !== generation || fetchId !== latestFetchId) return null;
      versions.value = list;
      loaded.value = true;
      error.value = '';
      const userSelectedDuringFetch = selectionRevision !== startSelectionRevision;
      selectedVersionId.value = resolveSelectedProjectVersionId(list, selectedVersionId.value, {
        preserveSelection: preserveSelection || userSelectedDuringFetch,
      });
      return list;
    } catch (err) {
      if (requestGeneration !== generation || fetchId !== latestFetchId) return null;
      error.value = readableErrorMessage(err, '获取版本列表失败');
      return null;
    } finally {
      if (requestGeneration === generation && fetchId === latestFetchId) {
        loading.value = false;
      }
    }
  };

  const selectVersion = (versionId: string) => {
    selectionRevision += 1;
    selectedVersionId.value = versionId;
  };

  const resetSelection = () => {
    selectedVersionId.value = pickDefaultProjectVersionId(versions.value);
  };

  watch(projectId, () => {
    generation += 1;
    latestFetchId = 0;
    selectionRevision = 0;
    versions.value = [];
    selectedVersionId.value = '';
    loading.value = false;
    loaded.value = false;
    error.value = '';
  }, { immediate: true });

  onScopeDispose(() => {
    generation += 1;
  });

  return {
    versions,
    selectedVersionId,
    selectedVersion,
    loading,
    loaded,
    error,
    fetchVersions,
    selectVersion,
    resetSelection,
  };
};
