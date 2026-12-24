<template>
  <section class="workspace-panel">
    <WorkspaceToolbar
      ref="toolbarRef"
      v-model:active-tab="activeTab"
      @publication-change="publication = $event"
    />
    <PreviewCanvas
      v-show="activeTab === 'preview'"
      v-model:device="device"
      :src="frameSrc"
      :frame-key="frameKey + manualRefreshKey"
      :phase="phase"
      :waiting="waiting"
      :busy="busy"
      @refresh="manualRefreshKey += 1"
    />
    <DatabasePanel
      v-show="activeTab === 'database'"
      :active="activeTab === 'database'"
      :is-publishing="publication?.task?.kind === 'publish'"
      :publication-task="publication?.task ?? null"
      @open-publish="handleOpenPublish"
    />
  </section>
</template>

<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue';
import { storeToRefs } from 'pinia';
import { useConversationPreview } from '@/composables/use-conversation-preview';
import type { PublicationResponse } from '@/http/types';
import { useProjectStore } from '@/store/project';
import PreviewCanvas from './PreviewCanvas.vue';
import WorkspaceToolbar from './WorkspaceToolbar.vue';
import DatabasePanel from './database/DatabasePanel.vue';
import type { WorkspaceDevice, WorkspaceView } from './types';

const activeTab = ref<WorkspaceView>('preview');
const device = ref<WorkspaceDevice>('desktop');
const manualRefreshKey = ref(0);
const publication = ref<PublicationResponse | null>(null);
const toolbarRef = ref<InstanceType<typeof WorkspaceToolbar> | null>(null);
let openPublishTimer = 0;

const { projectId, busy } = storeToRefs(useProjectStore());
const previewActive = computed(() => activeTab.value === 'preview');
const { phase, frameSrc, frameKey, waiting } = useConversationPreview(previewActive);

watch(projectId, () => {
  activeTab.value = 'preview';
});

const handleOpenPublish = () => {
  window.clearTimeout(openPublishTimer);
  openPublishTimer = window.setTimeout(() => {
    toolbarRef.value?.openPublishPanel();
  }, 0);
};

onScopeDispose(() => window.clearTimeout(openPublishTimer));
</script>

<style lang="postcss" scoped>
.workspace-panel {
  display: flex;
  flex: 1;
  flex-direction: column;
  height: 100%;
  min-width: 0;
  min-height: 0;
}
</style>
