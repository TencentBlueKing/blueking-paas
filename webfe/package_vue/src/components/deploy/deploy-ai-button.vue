<!--
  TencentBlueKing is pleased to support the open source community by making
  蓝鲸智云 - PaaS 平台 (BlueKing - PaaS System) available.
  Copyright (C) Tencent. All rights reserved.
  Licensed under the MIT License (the "License"); you may not use this file except
  in compliance with the License. You may obtain a copy of the License at

      http://opensource.org/licenses/MIT

  Unless required by applicable law or agreed to in writing, software distributed under
  the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
  either express or implied. See the License for the specific language governing permissions
  and limitations under the License.

  We undertake not to change the open source license (MIT license) applicable
  to the current version of the project delivered to anyone in the future.
-->

<template>
  <button
    type="button"
    class="deploy-ai-button"
    @click="$emit('click', $event)"
  >
    <img
      src="@static/images/deploy-ai-avatar.png"
      alt=""
    >
    {{ label || $t('AI 诊断') }}
  </button>
</template>

<script>
export default {
  name: 'DeployAiButton',
  props: {
    // 默认文案为「AI 诊断」，报错行入口传入「问小鲸」
    label: {
      type: String,
      default: '',
    },
  },
};
</script>

<style lang="scss" scoped>
.deploy-ai-button {
  display: inline-flex;
  flex: 0 0 auto;
  align-items: center;
  justify-content: center;
  gap: 4px;
  min-height: 32px;
  padding: 0 10px;
  border: 1px solid #a3c5fd;
  border-radius: 2px;
  color: #3a84ff;
  background: #fff;
  font-family: inherit;
  font-size: 12px;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;

  img {
    width: 16px;
    height: 16px;
    object-fit: contain;
  }

  &:not(:disabled):hover,
  &:not(:disabled):focus-visible {
    border-color: #3a84ff;
    background: #f0f5ff;
  }

  &:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }
}
</style>
