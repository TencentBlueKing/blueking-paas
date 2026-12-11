<template>
  <div class="paas-deploy-log-wrapper">
    <stage-item
      v-if="isShowReady"
      ref="readyStageRef"
      :class="{ 'fill-remaining-stage': !isShowBuild && !isShowRelease }"
      :title="$t('准备阶段')"
      :data="readyList"
      :interactive="interactive"
      line-prefix="preparation"
      @diagnose="$emit('diagnose', $event)"
    />
    <stage-item
      v-if="isShowBuild"
      ref="buildStageRef"
      :class="{ 'fill-remaining-stage': !isShowRelease }"
      :title="$t('构建阶段')"
      can-full-screen
      :data="buildList"
      :interactive="interactive"
      line-prefix="build"
      style="margin-top: 8px"
      @diagnose="$emit('diagnose', $event)"
    />
    <deploy-stage-item
      v-if="isShowRelease"
      ref="nowStageRef"
      :loading="processLoading"
      :release-list="releaseList"
      :data="processList"
      :interactive="interactive"
      style="margin-top: 8px"
      :environment="environment"
      @diagnose="$emit('diagnose', $event)"
    />
    <skip-stage-item
      v-if="isShowSkip"
      style="margin-top: 8px"
    />
  </div>
</template>
<script>
import StageItem from './render-stage';
import SkipStageItem from './render-skip-stage';
import DeployStageItem from './deploy-stage';
export default {
  name: '',
  components: {
    StageItem,
    SkipStageItem,
    DeployStageItem,
  },
  props: {
    readyList: {
      type: Array,
      default: () => [],
    },
    buildList: {
      type: Array,
      default: () => [],
    },
    releaseList: {
      type: Array,
      default: () => [],
    },
    processList: {
      type: Array,
      default: () => [],
    },
    stateProcess: {
      type: Array,
      default: () => [],
    },
    isShowSkip: {
      type: Boolean,
      default: false,
    },
    // 部署阶段获取部署进程的loading
    processLoading: {
      type: Boolean,
      default: false,
    },
    environment: {
      type: String,
      default: 'stag',
    },
    interactive: {
      type: Boolean,
      default: false,
    },
  },
  data() {
    return {};
  },
  computed: {
    isShowReady() {
      return this.stateProcess.includes('preparation');
    },
    isShowBuild() {
      return this.stateProcess.includes('build');
    },
    // 失败日志可能先于阶段标记到达，已有发布阶段内容时仍展示报错行
    isShowRelease() {
      return this.stateProcess.includes('release') || (this.interactive && this.releaseList.length > 0);
    },
  },
  watch: {
    buildList: {
      handler() {
        this.$nextTick(() => {
          this.$refs.buildStageRef && this.$refs.buildStageRef.handleScrollToBottom();
        });
      },
      immediate: true,
    },
  },
  methods: {
    // 日志行 id 带阶段前缀，落在对应阶段内滚动
    locate(lineId) {
      const { readyStageRef, buildStageRef, nowStageRef } = this.$refs;
      return [readyStageRef, buildStageRef, nowStageRef].some(stage => stage?.locate(lineId));
    },
    handleScrollToLocation(type) {
      const $dom = document.querySelector('.paas-deploy-log-wrapper');
      if (type === 'preparation') {
        $dom.scrollTo(0, 0);
        return;
      }
      if (type === 'release') {
        const $ref = this.$refs.nowStageRef;
        const distance = $ref.$el.offsetTop || 0;
        $dom.scrollTo(0, distance);
      }
    },
  },
};
</script>
<style lang="scss">
.paas-deploy-log-wrapper {
  display: flex;
  flex-direction: column;
  margin-left: 20px;
  padding: 17px 30px;
  width: calc(100% - 250px);
  height: 670px;
  background: #313238;
  overflow-y: auto;
  &::-webkit-scrollbar {
    width: 4px;
    background-color: lighten(transparent, 80%);
  }
  &::-webkit-scrollbar-thumb {
    height: 5px;
    border-radius: 2px;
    background-color: #63656e;
  }
  .paas-deploy-log-stage-wrapper.fill-remaining-stage {
    display: flex;
    flex: 1;
    flex-direction: column;
    min-height: 0;
    .content-wrapper {
      display: flex;
      flex: 1;
      min-height: 0;
      overflow: hidden;
    }
    .content {
      flex: 1;
      min-height: 0;
      max-height: none;
    }
  }
}
</style>
