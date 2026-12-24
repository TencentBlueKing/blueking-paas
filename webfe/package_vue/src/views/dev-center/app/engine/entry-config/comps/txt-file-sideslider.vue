<template>
  <bk-sideslider
    :is-show.sync="isShow"
    :title="$t(host ? '域名验证' : '清理校验文件')"
    :width="740"
    ext-cls="txt-file-sideslider"
    :before-close="canClose"
    quick-close
    @hidden="$emit('close')"
  >
    <div
      slot="content"
      class="txt-file-content"
    >
      <bk-alert
        v-if="host"
        type="info"
      >
        <div slot="title">
          {{ $t('请上传太湖平台提供的认证 TXT 文件，完成域名归属权验证后即可接入太湖服务。') }}
          <a
            class="guide-link"
            :href="GLOBAL.DOC.DOMAIN_TXT_VERIFICATION"
            target="_blank"
            rel="noopener noreferrer"
          >
            {{ $t('操作指引') }}
          </a>
        </div>
      </bk-alert>

      <section
        v-if="host"
        class="file-section"
      >
        <h3>{{ $t('上传文件') }}</h3>
        <div class="upload-row">
          <bk-button
            :disabled="uploadDisabled"
            :loading="uploading"
            @click="$refs.fileInput.click()"
          >
            <i class="paasng-icon paasng-upload-2 mr5" />
            {{ $t('上传文件') }}
          </bk-button>
          <span class="hint">{{ $t('支持扩展名：.txt、无后缀、.html，文件不超过 128B') }}</span>
          <input
            ref="fileInput"
            type="file"
            hidden
            @change="handleFileChange"
          />
        </div>

        <div
          v-if="uploadItem"
          :class="['upload-status', `is-${uploadItem.status}`]"
        >
          <div class="upload-status-main">
            <i
              v-if="uploadItem.status === 'success'"
              class="paasng-icon paasng-correct success-icon"
              aria-hidden="true"
            />
            <i
              class="paasng-icon paasng-file-fill file-icon"
              aria-hidden="true"
            />
            <span
              class="file-name"
              :title="uploadItem.name"
            >
              {{ uploadItem.name }}
            </span>
            <bk-button
              v-if="uploadItem.status === 'fail'"
              text
              theme="primary"
              class="fail-remove"
              :title="$t('删除')"
              :aria-label="$t('删除')"
              @click="clearUploadItem"
            >
              <i class="paasng-icon paasng-delete" aria-hidden="true" />
            </bk-button>
          </div>
          <div
            v-if="uploadItem.status !== 'success'"
            class="progress-track"
          >
            <div
              class="progress-bar"
              :style="{ width: `${uploadItem.progress}%` }"
            />
          </div>
          <p
            v-if="uploadItem.status === 'fail'"
            class="fail-text"
          >
            {{ uploadFailText }}
          </p>
        </div>
      </section>

      <p
        v-if="mutationError"
        class="error-row"
        role="alert"
      >
        {{ mutationError }}
      </p>

      <section class="file-section">
        <h3 class="f12">{{ $t('已上传文件') }}</h3>
        <div v-bkloading="{ isLoading: (loading || saving) && !deleting }">
          <bk-table
            :data="displayedFiles"
            row-key="id"
          >
            <bk-table-column
              :label="$t('文件名')"
              :min-width="150"
              show-overflow-tooltip
            >
              <template slot-scope="{ row }">
                {{ fileName(row.path) }}
              </template>
            </bk-table-column>
            <bk-table-column
              :label="$t('访问地址')"
              :min-width="240"
            >
              <template slot-scope="{ row }">
                <div
                  v-if="row.host === host && origin && hosts.includes(row.host)"
                  class="file-address"
                >
                  <a
                    :href="getFileUrl(row)"
                    :title="getFileUrl(row)"
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    {{ getFileUrl(row) }}
                  </a>
                  <bk-button
                    text
                    theme="primary"
                    :title="$t('复制')"
                    :aria-label="$t('复制')"
                    @click="copyFileUrl(row)"
                  >
                    <i class="paasng-icon paasng-general-copy" aria-hidden="true" />
                  </bk-button>
                </div>
                <div
                  v-else
                  class="file-address"
                >
                  <span :title="row.host">{{ row.host }}</span>
                  <bk-tag
                    v-if="!hosts.includes(row.host)"
                    theme="warning"
                  >
                    {{ $t('域名不可用') }}
                  </bk-tag>
                </div>
              </template>
            </bk-table-column>
            <bk-table-column
              :label="$t('操作')"
              :width="85"
            >
              <template slot-scope="{ row }">
                <bk-button
                  text
                  theme="primary"
                  :disabled="loading || saving || uploading"
                  @click="confirmDelete(row)"
                >
                  {{ $t('删除') }}
                </bk-button>
              </template>
            </bk-table-column>
          </bk-table>
        </div>
      </section>
    </div>
  </bk-sideslider>
</template>

<script>
import { copy } from '@/common/tools';

const MAX_PATH_LENGTH = 128;
const MAX_FILE_BYTES = 128;
const FILE_NAME_PATTERN = /^(?:[A-Za-z0-9_~-]+|[A-Za-z0-9._~-]+\.(?:txt|html))$/i;

export default {
  name: 'TxtFileSideslider',
  props: {
    visible: {
      type: Boolean,
      default: false,
    },
    host: {
      type: String,
      default: '',
    },
    origin: {
      type: String,
      default: '',
    },
    files: {
      type: Array,
      default: () => [],
    },
    hosts: {
      type: Array,
      default: () => [],
    },
    addressHosts: {
      type: Array,
      default: () => [],
    },
    loading: {
      type: Boolean,
      default: false,
    },
    saving: {
      type: Boolean,
      default: false,
    },
    mutationError: {
      type: String,
      default: '',
    },
  },
  data() {
    return {
      isShow: false,
      uploading: false,
      uploadItem: null,
      deleting: false,
    };
  },
  computed: {
    displayedFiles() {
      if (!this.host) return this.files;

      return this.files.filter(file => (
        file.host === this.host || !this.hosts.includes(file.host) || !this.addressHosts.includes(file.host)
      ));
    },
    uploadDisabled() {
      return this.loading || this.saving || this.uploading;
    },
    uploadFailText() {
      const prefix = this.$t('上传失败');
      const detail = (this.uploadItem?.error || '').trim();
      if (!detail || detail === prefix) return prefix;
      return `${prefix}: ${detail}`;
    },
  },
  watch: {
    visible(value) {
      this.isShow = value;
      this.uploading = false;
      this.uploadItem = null;
      this.deleting = false;
    },
    host() {
      this.uploading = false;
      this.uploadItem = null;
    },
  },
  mounted() {
    this.isShow = this.visible;
  },
  methods: {
    canClose() {
      return !this.uploading && !this.saving;
    },
    fileName(path) {
      return String(path || '').replace(/^\//, '');
    },
    getFileUrl(file) {
      const path = String(file.path || '');
      return `${this.origin}${path.startsWith('/') ? path : `/${path}`}`;
    },
    copyFileUrl(file) {
      copy(this.getFileUrl(file), this);
    },
    clearUploadItem() {
      this.uploadItem = null;
    },
    setUploadItem(payload) {
      this.uploadItem = {
        name: '',
        status: 'uploading',
        progress: 0,
        error: '',
        ...payload,
      };
    },
    // 展示上传失败态
    failUpload(name, error) {
      this.setUploadItem({
        name,
        status: 'fail',
        progress: 100,
        error: error || this.$t('上传失败'),
      });
      this.uploading = false;
    },
    // 选择文件后校验并上传
    async handleFileChange(event) {
      const input = event.target;
      const file = input.files[0];
      input.value = '';
      if (!file || this.uploadDisabled) return;

      const name = file.name;
      const path = `/${name}`;
      if (!FILE_NAME_PATTERN.test(name) || path.length > MAX_PATH_LENGTH) {
        this.failUpload(
          name,
          this.$t('文件名只能包含字母、数字和 -._~，扩展名仅支持 .txt、.html 或无后缀，访问路径最长 128 个字符。'),
        );
        return;
      }
      if (file.size > MAX_FILE_BYTES) {
        this.failUpload(name, this.$t('文件不能超过 128B'));
        return;
      }
      if (file.size === 0) {
        this.failUpload(name, this.$t('文件不能为空'));
        return;
      }

      this.uploading = true;
      this.setUploadItem({ name, status: 'uploading', progress: 20 });
      try {
        const content = await file.text();
        this.setUploadItem({ name, status: 'uploading', progress: 60 });
        await new Promise((resolve, reject) => {
          this.$emit('upload', {
            host: this.host,
            path,
            content,
            resolve,
            reject,
          });
        });
        this.setUploadItem({ name, status: 'success', progress: 100 });
      } catch (error) {
        this.failUpload(name, error?.message || error?.detail || this.$t('上传失败'));
      } finally {
        this.uploading = false;
      }
    },
    // 确认删除校验文件
    confirmDelete(file) {
      this.$bkInfo({
        type: 'warning',
        title: this.$t('确定删除校验文件？'),
        subTitle: this.$t('删除后，依赖该文件的第三方域名校验可能失败。'),
        okText: this.$t('删除'),
        maskClose: false,
        confirmLoading: true,
        confirmFn: () => new Promise((resolve) => {
          this.deleting = true;
          this.$emit('delete', {
            file,
            resolve: (ok) => {
              this.deleting = false;
              resolve(ok);
            },
          });
        }),
      });
    },
  },
};
</script>

<style lang="scss" scoped>
.txt-file-content {
  min-height: 280px;
  padding: 28px 40px;
}

.guide-link {
  white-space: nowrap;
}

.file-section {
  margin-top: 28px;

  h3 {
    margin: 0 0 8px;
    font-size: 14px;
    font-weight: normal;
  }
}

.upload-row,
.error-row,
.file-address,
.upload-status-main {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
}

.upload-row {
  flex-wrap: wrap;
}

.upload-status-main {
  gap: 4px;
  min-width: 0;
  overflow: hidden;
}

.file-address {
  a,
  span {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
}

.hint {
  font-size: 12px;
  color: #979ba5;
}

.error-row {
  margin-top: 12px;
  color: #ea3636;
}

.upload-status {
  margin-top: 12px;
  width: 100%;

  .success-icon {
    font-size: 22px;
    color: #2CAF5E;
  }

  .file-icon {
    color: #979ba5;
    font-size: 16px;
  }

  .file-name {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    color: #63656e;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .fail-text {
    font-size: 12px;
    margin: 6px 0 0;
    color: #ea3636;
    line-height: 20px;
    word-break: break-word;
  }

  .fail-remove {
    flex-shrink: 0;
    color: #979ba5;

    &:hover {
      color: #ea3636;
    }
  }

  .progress-track {
    margin-top: 6px;
    height: 2px;
    overflow: hidden;
    background: #f0f1f5;
    border-radius: 1px;
  }

  .progress-bar {
    height: 100%;
    background: #3a84ff;
    transition: width 0.2s ease;
  }

  &.is-fail .progress-bar {
    background: #ea3636;
  }
}
</style>

<style lang="scss">
.txt-file-sideslider {
  .bk-sideslider-wrapper {
    max-width: 100vw;
  }
}
</style>
