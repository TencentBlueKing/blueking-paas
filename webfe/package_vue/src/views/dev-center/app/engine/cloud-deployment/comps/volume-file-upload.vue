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
  <bk-dialog
    :value="value"
    :title="$t('上传附件')"
    :width="640"
    :mask-close="false"
    :close-icon="!submitting"
    :esc-close="!submitting"
    header-position="left"
    @input="$emit('input', $event)"
  >
    <div @dragover.prevent @drop.prevent="handleDrop">
      <button
        type="button"
        class="upload-drop-area"
        :disabled="submitting"
        @click="openFilePicker"
      >
        <i class="paasng-icon paasng-upload-2 drop-icon" aria-hidden="true" />
        <span>
          {{ $t('将文件拖到此处或') }}
          <span class="upload-action">{{ $t('点击上传') }}</span>
        </span>
      </button>
      <input
        ref="fileInput"
        type="file"
        multiple
        hidden
        :disabled="submitting"
        @change="handleFileChange"
      />
    </div>
    <p class="upload-description">
      {{ $t('仅支持纯文本格式文件 (如 .txt, .csv, .json 等)，单个挂载卷下文件总大小不超过 1 MB') }}
    </p>
    <div v-if="uploadError || pendingFiles.some(item => item.error)" class="upload-feedback" role="alert">
      <div class="feedback-text">
        <strong>{{ $t('上传提交失败') }}</strong>
        <span v-if="uploadError">{{ $t(uploadError) }}</span>
      </div>
      <bk-button
        class="upload-retry"
        text
        theme="primary"
        :disabled="submitting"
        @click="openFilePicker"
      >
        {{ $t('重新上传') }}
      </bk-button>
    </div>
    <ul v-if="pendingFiles.length" class="upload-list">
      <li v-for="(item, index) in pendingFiles" :key="index" class="upload-row">
        <i class="paasng-icon paasng-file-fill file-icon" aria-hidden="true" />
        <div class="file-detail">
          <span class="file-name" :title="item.file.name">{{ item.file.name }}</span>
          <span v-if="item.error" class="file-error">{{ $t(item.error) }}</span>
        </div>
        <span class="file-size">{{ formatSize(item.file.size) }}</span>
        <button
          type="button"
          class="remove-file"
          :title="$t('删除')"
          :aria-label="$t('删除')"
          :disabled="submitting"
          @click="removeFile(index)"
        >
          <i class="paasng-icon paasng-icon-close" aria-hidden="true" />
        </button>
      </li>
    </ul>
    <template slot="footer">
      <bk-button
        class="mr10"
        theme="primary"
        :disabled="!pendingFiles.length"
        :loading="submitting"
        @click="submitFiles"
      >
        {{ $t('提交') }}
      </bk-button>
      <bk-button class="upload-cancel" :disabled="submitting" @click="$emit('input', false)">
        {{ $t('取消') }}
      </bk-button>
    </template>
  </bk-dialog>
</template>

<script>
import humanize from 'humanize';

function readFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsArrayBuffer(file);
  });
}

export default {
  name: 'VolumeFileUpload',
  props: {
    value: { type: Boolean, default: false },
    fileNames: { type: Array, required: true },
    contentSize: { type: Number, required: true },
    maxSize: { type: Number, required: true },
  },
  data() {
    return {
      pendingFiles: [],
      uploadError: '',
      submitting: false,
    };
  },
  watch: {
    value(visible) {
      if (!visible) {
        this.pendingFiles = [];
        this.uploadError = '';
      }
    },
  },
  methods: {
    formatSize(size) {
      return size < 1024 ? `${size}B` : humanize.intword(size, ['B', 'K', 'M', 'G', 'T', 'P'], 1024);
    },
    openFilePicker() {
      this.$refs.fileInput.click();
    },
    handleFileChange(event) {
      const input = event.target;
      this.addFiles(input.files);
      input.value = '';
    },
    handleDrop(event) {
      this.addFiles(event.dataTransfer.files);
    },
    addFiles(files) {
      if (this.submitting || !files.length) return;
      const entries = Array.from(files, file => ({ file, error: '' }));
      this.pendingFiles.push(...entries);
      this.uploadError = '';
    },
    removeFile(index) {
      this.pendingFiles.splice(index, 1);
      this.uploadError = '';
    },
    async readText(file, decoder) {
      let buffer;
      try {
        buffer = await readFile(file);
      } catch {
        return { error: '文件读取失败' };
      }

      try {
        return { content: decoder.decode(buffer) };
      } catch {
        return { error: '不支持该文件类型' };
      }
    },
    async submitFiles() {
      if (this.submitting || !this.pendingFiles.length) return;
      this.submitting = true;
      this.uploadError = '';
      try {
        const names = new Set(this.fileNames);
        const decoder = new TextDecoder('utf-8', { fatal: true });
        const encoder = new TextEncoder();
        const importedFiles = [];
        let totalBytes = this.contentSize;

        for (const entry of this.pendingFiles) {
          const { name, size } = entry.file;
          if (names.has(name)) {
            entry.error = '文件名重复';
            continue;
          }
          // file.size 不小于解码后的 UTF-8 字节数，超限文件不再读入内存。
          if (totalBytes + size > this.maxSize) {
            this.uploadError = '文件大小超过限制';
            return;
          }
          // 按顺序读取，保留同批同名文件中首个通过校验的文件。
          // eslint-disable-next-line no-await-in-loop
          const { content, error } = await this.readText(entry.file, decoder);
          entry.error = error || '';
          if (!error) {
            names.add(name);
            totalBytes += encoder.encode(content).byteLength;
            importedFiles.push({ name, content });
          }
        }

        if (importedFiles.length) {
          this.$emit('import-files', importedFiles);
          this.pendingFiles = this.pendingFiles.filter(item => item.error);
        }
        if (!this.pendingFiles.length) {
          this.$emit('input', false);
          this.$paasMessage({ theme: 'success', message: this.$t('上传成功') });
        }
      } finally {
        this.submitting = false;
      }
    },
  },
};
</script>

<style lang="scss" scoped>
.upload-drop-area,
.upload-description,
.upload-feedback,
.upload-list {
  font-size: 12px;
  color: #4d4f56;
}

.upload-drop-area {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  width: 100%;
  min-height: 84px;
  padding: 0;
  font-family: inherit;
  line-height: 1.5;
  cursor: pointer;
  background: #f5f7fa;
  border: 1px dashed #c4c6cc;
  border-radius: 2px;

  &:disabled {
    cursor: not-allowed;
  }

  .drop-icon {
    margin-bottom: 4px;
    font-size: 24px;
    color: #979ba5;
  }

  .upload-action {
    color: #3a84ff;
  }
}

.upload-description {
  margin: 8px 0 12px;
}

.upload-cancel:not(:disabled) {
  color: #4d4f56;
}

.upload-feedback {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 6px 12px;
  background: #fff2f2;

  .feedback-text {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }

  .upload-retry {
    font-size: inherit;
  }
}

.upload-list {
  max-height: 260px;
  padding: 0;
  margin: 12px 0 0;
  overflow: auto;
  list-style: none;
}

.upload-row {
  display: flex;
  align-items: center;
  gap: 12px;
  min-height: 52px;
  padding: 6px 12px;
  margin-bottom: 8px;
  border: 1px solid #dcdee5;
  border-radius: 2px;

  .file-icon {
    font-size: 24px;
    color: #3a84ff;
  }

  .file-detail {
    display: flex;
    flex: 1;
    flex-direction: column;
    min-width: 0;
  }

  .file-name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .file-error {
    color: #ea3636;
  }

  .file-size {
    flex: none;
    font-weight: 700;
  }

  .remove-file {
    flex: none;
    padding: 2px;
    color: #63656e;
    cursor: pointer;
    background: transparent;
    border: 0;
    font-size: 20px;

    i:hover {
      color: #ea3636;
    }

    &:disabled {
      cursor: not-allowed;
    }
  }
}
</style>
