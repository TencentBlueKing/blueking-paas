<!--
 * TencentBlueKing is pleased to support the open source community by making
 * 蓝鲸智云 - PaaS 平台 (BlueKing - PaaS System) available.
 * Copyright (C) Tencent. All rights reserved.
 * Licensed under the MIT License (the "License"); you may not use this file except
 * in compliance with the License. You may obtain a copy of the License at
 *
 *     http://opensource.org/licenses/MIT
 *
 * Unless required by applicable law or agreed to in writing, software distributed under
 * the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
 * either express or implied. See the License for the specific language governing permissions and
 * limitations under the License.
 *
 * We undertake not to change the open source license (MIT license) applicable
 * to the current version of the project delivered to anyone in the future.
 -->
<template>
  <bk-sideslider
    :is-show="!!sandbox"
    :width="640"
    quick-close
    show-mask
    @update:isShow="$emit('close')"
  >
    <div v-if="sandbox" slot="header" class="detail-header">
      <span class="header-name" v-bk-overflow-tips>{{ sandbox.name }}</span>
      <span class="header-status">
        <span :class="['native-state-dot', sandbox.status]" />{{ sandbox.statusLabel }}
      </span>
      <span class="console-action" v-bk-tooltips="sandbox.consoleTooltip">
        <bk-button
          theme="primary"
          size="small"
          :disabled="sandbox.status !== 'running' || opening"
          @click="$emit('webconsole', sandbox)"
        >WebConsole</bk-button>
      </span>
    </div>
    <div v-if="sandbox" slot="content" class="sandbox-detail">
      <section>
        <h4>{{ $t('基本信息') }}</h4>
        <dl>
          <div>
            <dt>{{ $t('沙箱名称') }}</dt>
            <dd>{{ sandbox.name }}</dd>
          </div>
          <div>
            <dt>{{ $t('沙箱 ID') }}</dt>
            <dd>
              {{ sandbox.uuid }}
              <bk-button text theme="primary" v-copy="sandbox.uuid">
                <i class="paasng-icon paasng-general-copy" :title="$t('复制')" />
              </bk-button>
            </dd>
          </div>
          <div>
            <dt>{{ $t('运行时') }}</dt>
            <dd>{{ sandbox.runtimeLabel }}</dd>
          </div>
          <div>
            <dt>{{ $t('目标区域') }}</dt>
            <dd>{{ sandbox.target }}</dd>
          </div>
          <div class="image-field">
            <dt>{{ $t('镜像') }}</dt>
            <dd class="monospace">{{ sandbox.snapshot }}</dd>
          </div>
        </dl>
      </section>
      <section>
        <h4>{{ $t('资源与生命周期') }}</h4>
        <dl>
          <div>
            <dt>{{ $t('资源规格') }}</dt>
            <dd>{{ sandbox.resources }}</dd>
          </div>
          <div>
            <dt>{{ $t('回收策略') }}</dt>
            <dd>
              <span
                v-bk-tooltips="sandbox.policyTooltip"
                :class="['native-policy', { 'is-idle': sandbox.policy === 'idle' }]"
              >{{ sandbox.policyLabel }}</span>
            </dd>
          </div>
          <div v-for="field in timeFields" :key="field.id">
            <dt>{{ field.label }}</dt>
            <dd>{{ formatAbsoluteTime(sandbox[field.id]) }}</dd>
          </div>
        </dl>
      </section>
      <section>
        <h4>{{ $t('共享挂载') }}</h4>
        <bk-table v-if="(sandbox.volume_mounts || []).length" :data="sandbox.volume_mounts" :outer-border="false">
          <bk-table-column :label="$t('挂载路径')" prop="mount_path" min-width="180" show-overflow-tooltip />
          <bk-table-column :label="$t('存储卷 ID')" prop="volume_id" min-width="200" show-overflow-tooltip />
          <bk-table-column :label="$t('权限')" width="80">
            <template slot-scope="{ row }">{{ row.read_only ? $t('只读') : $t('读写') }}</template>
          </bk-table-column>
        </bk-table>
        <span v-else>--</span>
      </section>
      <section>
        <h4>{{ $t('环境变量') }}</h4>
        <bk-table v-if="envVars.length" :data="envVars" :outer-border="false">
          <bk-table-column :label="$t('变量名')" prop="name" width="200" show-overflow-tooltip />
          <bk-table-column :label="$t('变量值')" prop="value" show-overflow-tooltip />
        </bk-table>
        <span v-else>--</span>
      </section>
    </div>
  </bk-sideslider>
</template>

<script>
import { formatAbsoluteTime } from '../format';

export default {
  name: 'NativeSandboxDetail',
  props: {
    sandbox: { type: Object, default: null },
    opening: { type: Boolean, default: false },
  },
  computed: {
    timeFields() {
      return [
        { id: 'created', label: this.$t('创建时间') },
        { id: 'last_active_at', label: this.$t('最后活跃') },
        { id: 'expired_at', label: this.$t('过期时间') },
      ];
    },
    envVars() {
      return Object.entries(this.sandbox?.env_vars || {}).map(([name, value]) => ({ name, value }));
    },
  },
  methods: { formatAbsoluteTime },
};
</script>

<style lang="scss" scoped>
.detail-header {
  display: flex;
  align-items: center;
  gap: 12px;
  height: 100%;
  padding-right: 16px;
  .header-name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .header-status {
    flex: none;
    font-size: 12px;
    color: #63656e;
  }
  .console-action {
    flex: none;
    margin-left: auto;
    line-height: normal;
  }
}
.sandbox-detail {
  padding: 0 24px;
  font-size: 12px;
  line-height: 20px;
  color: #313238;
  section {
    padding: 32px 0 24px;
    & + section {
      border-top: 1px solid #f0f1f5;
    }
  }
  h4 {
    padding: 0;
    margin: 0 0 24px;
    font-size: 14px;
    font-weight: 700;
    line-height: 20px;
    color: #313238;
  }
  dl {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 12px 20px;
    margin: 0;
  }
  dt {
    color: #979ba5;
  }
  dd {
    margin: 0;
    word-break: break-all;
    .bk-button-text {
      margin-left: 4px;
      font-size: 12px;
    }
  }
  .image-field {
    grid-column: 1 / -1;
  }
  .monospace,
  /deep/ td .cell {
    font-family: Consolas, monospace;
  }
}
</style>
