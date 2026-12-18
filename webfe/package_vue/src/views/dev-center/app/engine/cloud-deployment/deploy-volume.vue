<template>
  <div class="volume-container">
    <paas-content-loader
      :is-loading="isLoading"
      placeholder="table-loading"
      :loader-props="{ operationCount: 1 }"
      :is-transition="false"
      :offset-top="0"
      :offset-left="0"
      class="middle"
    >
      <FunctionalDependency
        :show-dialog.sync="showFunctionalDependencyDialog"
        mode="dialog"
        :title="$t('暂无持久存储功能')"
        :functional-desc="
          $t(
            '开发者中心的持久存储功能为多个模块和进程提供了一个共享的数据源，实现了数据的共享与交互，并确保了数据在系统故障或重启后的持久化和完整性。'
          )
        "
        :guide-title="$t('如需使用该功能，需要：')"
        :guide-desc-list="[$t('1. 在应用集群创建 StorageClass 并注册到开发者中心'), $t('2. 给应用开启持久存储特性')]"
        @gotoMore="gotoMore"
      />
      <section v-show="!isLoading">
        <bk-alert type="info">
          <span slot="title">
            {{
              $t(
                '挂载负责将内容挂载到进程文件系统中，当前支持“文件”和“持久存储”两种类型；文件常用于存储模块配置文件；持久存储提供一个持久化的存储空间，可跨模块和进程共享数据。'
              )
            }}
          </span>
        </bk-alert>
        <bk-button
          theme="primary"
          class="mb15 mt20"
          @click="handleCreate"
        >
          <i class="paasng-icon paasng-plus-thick" />
          {{ $t('新增挂载') }}
        </bk-button>
        <bk-table
          :data="volumeList"
          size="small"
          style="width: 100%"
          :outer-border="false"
          :header-border="false"
          v-bkloading="{ isLoading: isTableLoaing, zIndex: 10 }"
        >
          <bk-table-column
            :label="$t('名称')"
            prop="name"
          ></bk-table-column>
          <bk-table-column
            :label="$t('挂载目录')"
            prop="mount_path"
          ></bk-table-column>
          <bk-table-column
            :label="$t('启用子路径挂载')"
            prop="mount_path"
            :render-header="renderHeader"
          >
            <template slot-scope="{ row }">
              <span v-if="row.source_type === 'PersistentStorage'">--</span>
              <span v-else>{{ row.sub_paths.length ? $t('是') : $t('否') }}</span>
            </template>
          </bk-table-column>
          <bk-table-column
            :label="$t('生效环境')"
            :filters="envSelectList"
            :filter-method="sourceFilterMethod"
            :filter-multiple="false"
            prop="environment_name"
          >
            <template slot-scope="{ row }">
              <div>{{ $t(envEnums[row.environment_name]) || $t('所有环境') }}</div>
            </template>
          </bk-table-column>
          <bk-table-column
            :label="$t('资源类型')"
            :filters="resourceTypeFilterList"
            :filter-method="sourceFilterMethod"
            :filter-multiple="false"
            prop="source_type"
          >
            <template slot-scope="{ row }">
              {{ row.source_type === 'PersistentStorage' ? $t('持久存储') : $t('文件') }}
            </template>
          </bk-table-column>
          <bk-table-column
            :label="$t('文件内容')"
            width="400"
            class-name="overflow-tags-cell"
            prop="source_config_data"
          >
            <template slot-scope="{ row }">
              <bk-tag
                v-if="row.source_type === 'PersistentStorage' && persistentStorageName(row)"
                class="activeTag"
                v-bk-tooltips="{
                  content: persistentStorageName(row),
                  disabled: persistentStorageName(row).length < 12,
                }"
                @click="handlePersistentStorageDetails(row)"
              >
                {{
                  persistentStorageName(row).length > 12
                    ? `${persistentStorageName(row).slice(0, 12)}...`
                    : persistentStorageName(row)
                }}
              </bk-tag>
              <overflow-tags
                v-else-if="row.source_type !== 'PersistentStorage'"
                :tags="getVolumeFileTags(row)"
                @select="handleTag(row, $event)"
              />
            </template>
          </bk-table-column>
          <bk-table-column :label="$t('操作')" width="120">
            <template slot-scope="props">
              <bk-button
                class="mr10"
                theme="primary"
                text
                @click="handleEditVolume(props.row)"
              >
                {{ $t('编辑') }}
              </bk-button>
              <bk-button
                class="mr10"
                theme="primary"
                text
                @click="handleDelete(props.row)"
              >
                {{ $t('删除') }}
              </bk-button>
            </template>
          </bk-table-column>
        </bk-table>
      </section>
    </paas-content-loader>
    <!-- 文件内容详情 -->
    <bk-dialog
      v-model="fileDialogConfig.visiable"
      :width="fileDialogConfig.dialogWidth"
      :position="{ top: fileDialogConfig.top }"
      theme="primary"
      header-position="left"
      :title="$t('文件内容详情')"
      :show-footer="false"
    >
      <resource-editor
        ref="resourceEditorRef"
        key="editor"
        v-model="detail"
        readonly
        v-bkloading="{ isDiaLoading, opacity: 1, color: '#1a1a1a' }"
        :height="fullScreen ? clientHeight : fileDialogConfig.height"
      />
    </bk-dialog>
    <!-- 新增/编辑挂卷 -->
    <bk-sideslider
      :is-show.sync="volumeDefaultSettings.isShow"
      :quick-close="true"
      :width="960"
      ext-cls="volume-slider"
      :before-close="handleBeforeClose"
      @hidden="handleHidden"
    >
      <div
        slot="header"
        class="volume-slider-header"
      >
        {{ volumeFormData.id ? $t('编辑') : $t('新增') }}{{ $t('挂载') }}
        <span
          v-if="volumeFormData.name"
          class="header-sub-name"
        >
          {{ volumeFormData.name }}
        </span>
      </div>
      <div
        slot="content"
        class="volume-slider-body"
      >
        <div class="slider-volume-content">
          <bk-alert
            type="info"
            class="volume-slider-alert"
            :title="$t('新增或修改挂载后，需重新部署对应环境才能生效。')"
          ></bk-alert>
          <bk-form
            class="volume-form"
            :label-width="200"
            form-type="vertical"
            :model="volumeFormData"
            ref="formRef"
          >
            <bk-form-item
              :label="$t('名称')"
              :required="true"
              :property="'name'"
              :rules="rules.name"
            >
              <bk-input
                v-model="volumeFormData.name"
                :placeholder="$t('请输入 2-30 字符的小写字母、数字、连字符(-)，以小写字母开头')"
              ></bk-input>
            </bk-form-item>
            <bk-form-item
              :label="$t('挂载目录')"
              :required="true"
              :property="'mount_path'"
              :rules="rules.mount_path"
            >
              <bk-input
                v-model="volumeFormData.mount_path"
                :placeholder="mountPathTip"
              ></bk-input>
            </bk-form-item>
            <bk-form-item
              :label="$t('资源类型')"
              :required="true"
              :property="'source_type'"
            >
              <bk-radio-group v-model="volumeFormData.source_type">
                <div
                  :class="[
                    'radio-style-wrapper',
                    { active: volumeFormData.source_type === 'ConfigMap' },
                    { disabled: isInEditMode },
                  ]"
                  @click="handleChangeSourceType('ConfigMap')"
                >
                  <bk-radio
                    :value="'ConfigMap'"
                    :disabled="isInEditMode"
                  >
                    <span class="source-type-name">{{ $t('文件') }}</span>
                  </bk-radio>
                  <span class="tip">{{ $t('可用于将自定义的配置文件注入到进程内文件系统中') }}</span>
                </div>
                <div
                  v-bk-tooltips.bottom="{
                    content: $t(`暂不支持持久存储，请联系管理员开启“持久存储挂载卷”应用特性`),
                    disabled: !isClusterPersistentStorageSupported || enablePersistentStorage,
                  }"
                  :class="[
                    'radio-style-wrapper',
                    { active: volumeFormData.source_type === 'PersistentStorage' },
                    { disabled: isInEditMode || !enablePersistentStorage || !isClusterPersistentStorageSupported },
                  ]"
                  @click="handleChangeSourceType('PersistentStorage')"
                >
                  <bk-radio
                    :value="'PersistentStorage'"
                    :disabled="isInEditMode || !enablePersistentStorage || !isClusterPersistentStorageSupported"
                  >
                    <span class="source-type-name">{{ $t('持久存储') }}</span>
                  </bk-radio>
                  <span class="tip">{{ $t('由平台分配的持久存储，可用于模块和进程间共享数据') }}</span>
                </div>
              </bk-radio-group>
            </bk-form-item>
            <bk-form-item
              v-if="!isPersistentStorage"
              :label="$t('启用子路径挂载')"
              :required="true"
            >
              <bk-switcher
                v-model="enableSubpathMount"
                theme="primary"
              ></bk-switcher>
              <span class="tip ml5">
                {{ subpathTip }}
              </span>
            </bk-form-item>
            <bk-form-item
              :label="$t('生效环境')"
              :required="true"
              :property="'environment_name'"
            >
              <bk-radio-group
                class="volume-environment-options"
                v-model="volumeFormData.environment_name"
                @change="handleEnvironmentChange"
              >
                <bk-radio
                  :value="'stag'"
                  :disabled="isInEditMode && isPersistentStorage"
                >
                  {{ $t('仅预发布环境') }}
                </bk-radio>
                <bk-radio
                  :value="'prod'"
                  :disabled="isInEditMode && isPersistentStorage"
                >
                  {{ $t('仅生产环境') }}
                </bk-radio>
                <bk-radio
                  v-if="!isPersistentStorage"
                  :value="'_global_'"
                >
                  {{ $t('所有环境') }}
                </bk-radio>
              </bk-radio-group>
            </bk-form-item>
            <bk-form-item
              v-if="!isPersistentStorage"
              :label="$t('文件内容')"
              :required="true"
              :property="'source_config_data'"
              ext-cls="volume-file-content"
            >
              <div class="file-container flex-row">
                <div class="label-container">
                  <div class="volume-file-toolbar">
                    <span>{{ $t('文件列表') }} ({{ volumeFileNames.length }})</span>
                    <i
                      v-bk-tooltips="$t('上传文件')"
                      class="paasng-icon paasng-upload-2"
                      @click="isUploadDialogVisible = true"
                    ></i>
                  </div>
                  <div class="volume-file-search">
                    <bk-input
                      v-model="fileSearch"
                      :placeholder="$t('搜索文件名')"
                      right-icon="bk-icon icon-search"
                      clearable
                    />
                  </div>
                  <div class="addFile">
                    <div
                      class="addFileText"
                      v-if="!isAddFile"
                      @click="handleAddFile"
                    >
                      <i class="icon paasng-icon paasng-plus-circle-shape mr5" />
                      {{ $t('添加文件') }}
                    </div>
                    <div
                      class="addFileInput"
                      :class="{ 'is-error': addFileNameError }"
                      v-else
                    >
                      <bk-input
                        ref="addFileInputRef"
                        :placeholder="$t('请输入')"
                        v-model="addFileInput"
                        @input="handleAddFileInput"
                        @blur="handlerAddConfirm"
                        @enter="handleEnter('add')"
                      ></bk-input>
                      <i
                        v-if="addFileNameError"
                        class="bk-icon icon-exclamation-circle-shape add-file-error-icon"
                        v-bk-tooltips="$t('文件名重复')"
                      ></i>
                    </div>
                  </div>
                  <div
                    v-if="isFileSearchEmpty"
                    class="volume-file-search-empty"
                  >
                    <table-empty
                      :condition="fileSearch"
                      @clear-filter="clearFileSearch"
                    />
                  </div>
                  <div
                    v-else
                    class="volume-file-rows"
                  >
                    <div
                      class="label-container flex-row justify-content-between"
                      v-for="(item, index) in volumeFormData.sourceConfigArrData"
                      v-show="item.isEdit || item.value.toLowerCase().includes(fileSearchKeyword)"
                      :key="index"
                      @mouseenter="hoverKey = item.value"
                      @mouseleave="hoverKey = ''"
                      :class="[
                        activeIndex === index ? 'active' : '',
                        item.isEdit ? 'is-edit' : '',
                        showEmptyFileError && isFileContentEmpty(item.value) ? 'is-content-error' : '',
                      ]"
                    >
                      <div
                        class="label-item flex-row justify-content-between align-items-center"
                        v-if="item.isEdit"
                      >
                        <bk-input
                          ref="editFileInputRef"
                          :placeholder="$t('请输入')"
                          v-model="item.value"
                          @blur="handleBlur(item, index)"
                          @enter="handleEnter('edit')"
                        ></bk-input>
                      </div>
                      <div
                        class="label-item flex-row justify-content-between align-items-center"
                        @click.stop="handleClickLabelItem(index, item.value)"
                        v-else
                      >
                        <div class="file-name-wrap flex-row align-items-center">
                          <div class="label-text" :title="item.value">
                            {{ item.value }}
                          </div>
                          <i
                            v-if="isFileContentEmpty(item.value)"
                            class="bk-icon icon-exclamation-circle-shape empty-content-icon"
                            v-bk-tooltips="$t('文件内容不能为空')"
                          ></i>
                        </div>
                        <div
                          class="label-icon flex-row align-items-center"
                          v-if="hoverKey === item.value"
                        >
                          <i
                            class="paasng-icon paasng-edit-2"
                            @click.stop="handleEditLabel(item, index)"
                          />
                          <i
                            class="icon paasng-icon paasng-icon-close"
                            @click.stop="handleDeleteLabel(item.value, index)"
                          />
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
                <div
                  class="editor flex-1"
                  :class="{ 'is-fullscreen': isVolumeEditorFullscreen }"
                >
                  <div class="volume-file-editor-title">
                    <span class="editor-file-name" :title="curValue">{{ curValue }}</span>
                    <span
                      v-if="curValue && showEmptyFileError && isFileContentEmpty(curValue)"
                      class="editor-file-error"
                    >
                      {{ $t('文件不能为空') }}
                    </span>
                    <div class="volume-editor-actions">
                      <button
                        type="button"
                        class="volume-editor-action"
                        :aria-label="$t('上传文件')"
                        v-bk-tooltips="$t('上传文件')"
                        @click="isUploadDialogVisible = true"
                      >
                        <i class="paasng-icon paasng-upload-2" aria-hidden="true"></i>
                      </button>
                      <button
                        type="button"
                        class="volume-editor-action"
                        :aria-label="$t('复制')"
                        :disabled="!curValue"
                        v-bk-tooltips="$t('复制')"
                        v-copy="volumeFormData.source_config_data[curValue]"
                      >
                        <i class="paasng-icon paasng-general-copy" aria-hidden="true"></i>
                      </button>
                      <button
                        type="button"
                        class="volume-editor-action"
                        :aria-label="isVolumeEditorFullscreen ? $t('收起') : $t('展开')"
                        :aria-pressed="isVolumeEditorFullscreen"
                        v-bk-tooltips="isVolumeEditorFullscreen ? $t('收起') : $t('展开')"
                        @click="toggleVolumeEditorFullscreen"
                      >
                        <i
                          :class="[
                            'paasng-icon',
                            isVolumeEditorFullscreen ? 'paasng-un-full-screen' : 'paasng-full-screen',
                          ]"
                          aria-hidden="true"
                        ></i>
                      </button>
                    </div>
                  </div>
                  <resource-editor
                    ref="editorRefSlider"
                    :key="curValue"
                    :value="sliderEditordetail"
                    :readonly="readonly"
                    v-bkloading="{ isDiaLoading, opacity: 1, color: '#1a1a1a' }"
                    theme="vs-dark"
                    :options="{ fontSize: 12, lineHeight: 20 }"
                    @change="handleEditorChange"
                  />
                </div>
              </div>
            </bk-form-item>
            <template v-else>
              <bk-form-item
                :label="$t('持久存储')"
                :required="true"
                :property="'source_name'"
              >
                <bk-select
                  :disabled="false"
                  v-model="volumeFormData.source_name"
                  searchable
                  :placeholder="persistentStorageTips"
                  ext-popover-cls="store-select-popover-custom"
                >
                  <bk-option
                    v-for="option in curEnvPersistentStorageList"
                    :key="option.name"
                    :id="option.name"
                    :name="option.display_name"
                  >
                    <div class="option-content">
                      <span
                        class="name"
                        :title="option.display_name"
                      >
                        {{ option.display_name }}
                      </span>
                      <span class="info">
                        {{
                          `(${$t('容量')}：${persistentStorageSizeMap[option.storage_size]}，
                        ${$t('已绑定模块')}：${option.bound_modules.length})`
                        }}
                      </span>
                    </div>
                  </bk-option>
                  <div
                    slot="extension"
                    class="create-persistent-storage-cls"
                  >
                    <div
                      class="content"
                      @click="createPersistentStorage"
                    >
                      <i class="bk-icon icon-plus-circle mr5"></i>
                      {{ $t('新增持久存储') }}
                    </div>
                    <div
                      class="content"
                      @click="viewPersistentStorage"
                    >
                      <i class="paasng-icon paasng-jump-link mr5"></i>
                      {{ $t('查看持久存储') }}
                    </div>
                    <div
                      class="refresh"
                      @click.stop="getPersistentStorageList"
                    >
                      <i
                        class="paasng-icon paasng-refresh-line"
                        v-if="!isPersistentStorageLoading"
                      />
                      <round-loading
                        class="round-loading-cls"
                        v-else
                      />
                    </div>
                  </div>
                </bk-select>
              </bk-form-item>
            </template>
          </bk-form>
        </div>
      </div>
      <div
        slot="footer"
        class="volume-slider-footer"
      >
        <bk-button
          theme="primary"
          :loading="addLoading"
          @click="handleConfirm"
        >
          {{ $t('确定') }}
        </bk-button>
        <bk-button
          theme="default"
          @click="handleCancelVolume()"
        >
          {{ $t('取消') }}
        </bk-button>
      </div>
    </bk-sideslider>

    <volume-file-upload
      v-model="isUploadDialogVisible"
      :file-names="volumeFileNames"
      :content-size="volumeContentSize"
      :max-size="maxVolumeContentSize"
      @import-files="handleImportFiles"
    />

    <!-- 持久存储详情 -->
    <bk-dialog
      v-model="storageDetailsDialogConfig.visible"
      theme="primary"
      header-position="left"
      :width="480"
      :mask-close="false"
      :show-footer="false"
    >
      <div
        slot="header"
        class="storage-header-title"
      >
        {{ $t('持久存储详情') }}
        <span class="storage-header-sub-tip">
          {{ $t('容量') }}：
          <span>{{ storageDetailsDialogConfig.storage_size }}</span>
        </span>
      </div>
      <bk-table
        :data="storageDetailsDialogConfig.bound_modules"
        :outer-border="false"
        ext-cls="volume-store-module-table-cls"
      >
        <bk-table-column
          :label="$t('绑定模块')"
          prop="module"
          :width="150"
        ></bk-table-column>
        <bk-table-column
          :label="$t('挂载目录')"
          prop="path"
        ></bk-table-column>
      </bk-table>
    </bk-dialog>

    <!-- 新增持久存储 -->
    <create-persistent-storage-dailog
      v-model="persistentStorageDailogVisible"
      @get-list="getPersistentStorageList"
    />

    <!-- 删除挂载弹窗 -->
    <bk-dialog
      v-model="deleteMountConfig.visible"
      header-position="left"
      theme="primary"
      :width="620"
      :loading="true"
      :mask-close="false"
      :auto-close="false"
      :title="$t('确认删除挂载：') + deleteMountConfig.data.name"
    >
      <p>{{ $t('挂载删除后，需要重新部署对应环境才能生效。') }}</p>
      <bk-alert
        class="mt15"
        type="warning"
        :title="$t('请注意，此操作不会影响持久存储内的数据。如需删除数据请在“应用配置-持久存储”页面操作。')"
      ></bk-alert>
      <section slot="footer">
        <bk-button
          :theme="'primary'"
          :loading="deleteMountConfig.loading"
          @click="deleteVolume(deleteMountConfig.data)"
        >
          {{ $t('确定') }}
        </bk-button>
        <bk-button
          :theme="'default'"
          class="mr10"
          @click="deleteMountConfig.visible = false"
        >
          {{ $t('取消') }}
        </bk-button>
      </section>
    </bk-dialog>
  </div>
</template>

<script>
import { cloneDeep } from 'lodash';
import appBaseMixin from '@/mixins/app-base-mixin';
import ResourceEditor from './comps/deploy-resource-editor';
import VolumeFileUpload from './comps/volume-file-upload.vue';
import { ENV_ENUM, PERSISTENT_STORAGE_SIZE_MAP } from '@/common/constants';
import sidebarDiffMixin from '@/mixins/sidebar-diff-mixin';
import createPersistentStorageDailog from '@/components/create-persistent-storage-dailog';
import OverflowTags from '@/components/overflow-tags';
import FunctionalDependency from '@blueking/functional-dependency/vue2/index.umd.min.js';

const defaultSourceType = 'PersistentStorage';
const maxVolumeContentSize = 1024 * 1024;

function createVolumeFormData() {
  return {
    name: '',
    mount_path: '',
    environment_name: 'stag',
    source_config_data: {},
    source_type: 'ConfigMap',
    sourceConfigArrData: [],
    // 持久存储名
    source_name: '',
  };
}

export default {
  components: {
    ResourceEditor,
    VolumeFileUpload,
    createPersistentStorageDailog,
    OverflowTags,
    FunctionalDependency,
  },
  mixins: [appBaseMixin, sidebarDiffMixin],
  data() {
    return {
      sliderEditordetail: '',
      isEdit: false,
      detail: {},
      isDiaLoading: false,
      isLoading: true,
      fullScreen: false,
      isVolumeEditorFullscreen: false,
      clientHeight: document.body.clientHeight,
      // 编辑器上面
      addFileInput: '',
      addFileNameError: false,
      isAddFile: false,
      isUploadDialogVisible: false,
      fileSearch: '',
      showEmptyFileError: false,
      maxVolumeContentSize,
      volumeList: [],
      fileDialogConfig: {
        visiable: false,
        content: '',
        dialogWidth: 640,
        height: 360,
      },
      volumeDefaultSettings: {
        isShow: false,
      },
      rules: {
        name: [
          {
            required: true,
            message: this.$t('该字段不能为空'),
            trigger: 'blur',
          },
          {
            regex: /^[a-z][a-z0-9-]{1,29}$/,
            message: this.$t('请输入 2-30 字符的小写字母、数字、连字符(-)，以小写字母开头'),
            trigger: 'blur',
          },
        ],
        mount_path: [
          {
            required: true,
            message: this.$t('该字段不能为空'),
            trigger: 'blur',
          },
          {
            // regex: /^\/([^/\0]+(\/)?)+$/,
            regex: /^\/[^/\0][^/\0]*(?:\/[^/\0][^/\0]*)*\/?$/,
            message: this.$t('请输入以斜杆(/)开头，且不包含空字符串的路径（不包括根目录 "/"）'),
            trigger: 'blur',
          },
        ],
        environment_name: [
          {
            required: true,
            trigger: 'change',
          },
        ],
        source_config_data: [],
      },
      volumeFormData: createVolumeFormData(),
      envSelectList: [
        { value: 'stag', text: this.$t('仅预发布环境') },
        { value: 'prod', text: this.$t('仅生产环境') },
      ],
      // 资源类型筛选列表
      resourceTypeFilterList: [
        { value: 'ConfigMap', text: this.$t('文件') },
        { value: 'PersistentStorage', text: this.$t('持久存储') },
      ],
      envEnums: ENV_ENUM,
      activeIndex: 0,
      hoverKey: '',
      curValue: '',
      addLoading: false,
      mountPathTip: this.$t('请输入以斜杆(/)开头，且不包含空字符串的路径（不包括根目录 "/"）'),
      persistentStorageList: [],
      persistentStorageDailogVisible: false,
      isPersistentStorageLoading: false,
      storageDetailsDialogConfig: {
        visible: false,
        bound_modules: [],
        storage_size: '1Gi',
      },
      maxTags: 0,
      isTableLoaing: false,
      isInEditMode: false,
      persistentStorageSizeMap: PERSISTENT_STORAGE_SIZE_MAP,
      deleteMountConfig: {
        visible: false,
        loading: false,
        data: {},
      },
      showFunctionalDependencyDialog: false,
      // 集群是否支持持久存储
      isClusterPersistentStorageSupported: false,
      // 启用子路径挂载
      enableSubpathMount: true,
      subpathTip: this.$t('未启用时，挂载目录将被完全替换；启用后，挂载目录下同名文件将被覆盖，其他文件将保持不变。'),
    };
  },
  computed: {
    isPersistentStorage() {
      return this.volumeFormData.source_type === defaultSourceType;
    },
    persistentStorageTips() {
      return this.$t('请选择{e}环境下的持久存储资源', {
        e: this.volumeFormData.environment_name === 'stag' ? this.$t('预发布') : this.$t('生产'),
      });
    },
    // 当前环境
    curEnvPersistentStorageList() {
      return this.persistentStorageList.filter(v => v.environment_name === this.volumeFormData.environment_name);
    },
    readonly() {
      return this.volumeFormData.sourceConfigArrData?.length <= 0;
    },
    volumeFileNames() {
      return this.volumeFormData.sourceConfigArrData.map(item => item.value);
    },
    volumeContentSize() {
      const encoder = new TextEncoder();
      return Object.values(this.volumeFormData.source_config_data)
        .reduce((size, content) => size + encoder.encode(content).byteLength, 0);
    },
    fileSearchKeyword() {
      return this.fileSearch.trim().toLowerCase();
    },
    isFileSearchEmpty() {
      if (!this.fileSearchKeyword) {
        return false;
      }
      return !(this.volumeFormData.sourceConfigArrData || []).some(item => item.isEdit || String(item.value || '').toLowerCase()
        .includes(this.fileSearchKeyword));
    },
    enablePersistentStorage() {
      return this.curAppInfo.feature?.ENABLE_PERSISTENT_STORAGE;
    },
  },
  watch: {
    'volumeDefaultSettings.isShow'(v) {
      if (v) {
        this.isAddFile = false;
        this.addFileNameError = false;
        this.fileSearch = '';
        this.showEmptyFileError = false;
        if (this.volumeFormData.source_type === defaultSourceType) {
          this.volumeFormData.sourceConfigArrData = [];
          this.volumeFormData.source_config_data = {};
        }
        this.volumeFormData.sourceConfigArrData = Object.keys(this.volumeFormData.source_config_data)
          .map(value => ({ value, isEdit: false }));
        // 重置数据
        this.resetData();
        this.initSidebarFormData(this.volumeFormData);
      }
    },
  },
  mounted() {
    this.init();
    document.addEventListener('keydown', this.handleVolumeEditorEscape, true);
  },
  beforeDestroy() {
    document.removeEventListener('keydown', this.handleVolumeEditorEscape, true);
  },
  methods: {
    // 重置数据
    resetData() {
      if (!this.volumeFormData.sourceConfigArrData.length) {
        this.curValue = '';
        this.activeIndex = -1;
        this.sliderEditordetail = this.$t('请先在左侧添加文件后，再编辑文件内容');
        return;
      }
      this.handleClickLabelItem(0, this.volumeFormData.sourceConfigArrData[0].value);
    },
    init() {
      this.isLoading = true;
      this.getClusterPersistentStorageFeature();
      this.getVolumeList();
    },
    // 新增挂载
    handleCreate() {
      this.volumeFormData = createVolumeFormData();
      this.isInEditMode = false;
      this.volumeDefaultSettings.isShow = true;
      this.initSidebarFormData(this.volumeFormData);
    },
    // 获取挂载list
    getVolumeList() {
      this.isTableLoaing = true;
      const url = `${BACKEND_URL}/api/bkapps/applications/${this.appCode}/modules/${this.curModuleId}/mres/volume_mounts/`;
      this.$http
        .get(url)
        .then((res) => {
          this.volumeList = res.results;
        })
        .catch((e) => {
          this.$paasMessage({
            theme: 'error',
            message: e.detail || e.message || this.$t('接口异常'),
          });
        })
        .finally(() => {
          this.isLoading = false;
          this.isTableLoaing = false;
        });
    },
    // 编辑挂载券
    async handleEditVolume(row) {
      this.volumeFormData = cloneDeep(row);
      this.$set(this.volumeFormData, 'sourceConfigArrData', []);
      // 文件
      if (row.source_type === 'ConfigMap') {
        this.$set(this.volumeFormData, 'source_config_data', this.volumeFormData.configmap_source?.source_config_data || {});
        this.enableSubpathMount = !!row.sub_paths?.length;
      } else {
        this.$set(this.volumeFormData, 'source_config_data', {});
        this.volumeFormData.source_name = row.persistent_storage_source?.name;
        this.getPersistentStorageList();
      }
      this.isInEditMode = true;
      this.volumeDefaultSettings.isShow = true;
      await this.getPersistentStorageList();
    },
    // 确认删除挂载券
    deleteVolume(row) {
      this.deleteMountConfig.loading = true;
      const url = `${BACKEND_URL}/api/bkapps/applications/${this.appCode}/modules/${this.curModuleId}/mres/volume_mounts/${row.id}`;
      this.$http
        .delete(url)
        .then(() => {
          this.$paasMessage({
            theme: 'success',
            message: this.$t('删除成功'),
          });
        })
        .catch((err) => {
          this.$paasMessage({
            theme: 'error',
            message: err.message || err.detail || this.$t('删除失败，请重新操作'),
          });
        })
        .finally(() => {
          this.deleteMountConfig.loading = false;
          this.deleteMountConfig.visible = false;
          this.getVolumeList();
        });
    },
    // 删除挂载
    handleDelete(row) {
      if (row.source_type === defaultSourceType) {
        this.deleteMountConfig.visible = true;
        this.deleteMountConfig.data = row;
        return;
      }

      this.$bkInfo({
        extCls: 'delete-volume-info-cls',
        okText: this.$t('确定'),
        cancelText: this.$t('取消'),
        title: this.$t('确认删除挂载：') + row.name,
        subTitle: this.$t('挂载删除后，需要重新部署对应环境才能生效。'),
        confirmFn: () => {
          this.deleteVolume(row);
        },
      });
    },
    persistentStorageName(row) {
      return row.persistent_storage_source?.display_name || '';
    },
    getVolumeFileTags(row) {
      return Object.keys(row.configmap_source?.source_config_data || {});
    },
    // 点击标签
    handleTag(row, item) {
      if (row.source_type === defaultSourceType) {
        return;
      }
      const fileContents = row.configmap_source?.source_config_data || {};
      this.fileDialogConfig.visiable = true;
      this.detail = fileContents[item];
      const resultFormatDetail = this.convertToObjectIfPossible(cloneDeep(this.detail));
      this.$refs.resourceEditorRef?.setValue(resultFormatDetail);
      if (window.innerWidth < 1366) {
        this.fileDialogConfig.dialogWidth = 800;
        this.fileDialogConfig.top = 80;
        this.fileDialogConfig.height = 400;
      } else {
        this.fileDialogConfig.dialogWidth = 1100;
        this.fileDialogConfig.top = 120;
        this.fileDialogConfig.height = 520;
      }
    },
    // 表格列筛选
    sourceFilterMethod(value, row, column) {
      const { property } = column;
      return row[property] === value;
    },
    // 格式化参数
    formatParams() {
      const data = cloneDeep(this.volumeFormData);
      // 持久存储
      if (this.isPersistentStorage) {
        const curStorage = this.persistentStorageList.find(v => v.name === this.volumeFormData.source_name);
        data.environment_name = curStorage.environment_name;
        delete data.sourceConfigArrData;
        delete data.source_config_data;
      } else {
        data.configmap_source = {
          source_config_data: data.source_config_data,
        };
        data.sub_paths = this.enableSubpathMount ? Object.keys(data.source_config_data) : [];
        delete data.source_config_data;
      }

      const params = {
        appCode: this.appCode,
        moduleId: this.curModuleId,
        data,
      };
      // 更新
      if (this.volumeFormData.id) {
        params.id = this.volumeFormData.id;
      }
      return params;
    },
    handleConfirm() {
      this.$refs.formRef
        ?.validate()
        .then(() => {
          if (!this.isPersistentStorage) {
            if (!Object.keys(this.volumeFormData?.source_config_data || {})?.length) {
              this.$paasMessage({
                theme: 'error',
                message: this.$t('请填写文件名'),
              });
              return;
            }
            const emptyFileIndex = this.volumeFormData.sourceConfigArrData
              .findIndex(item => this.isFileContentEmpty(item.value));
            if (emptyFileIndex !== -1) {
              this.showEmptyFileError = true;
              const emptyFile = this.volumeFormData.sourceConfigArrData[emptyFileIndex];
              if (this.curValue !== emptyFile.value) {
                this.handleClickLabelItem(emptyFileIndex, emptyFile.value);
              }
              return;
            }
            this.showEmptyFileError = false;
            if (this.volumeContentSize > maxVolumeContentSize) {
              this.$paasMessage({
                theme: 'error',
                message: this.$t('文件大小超过限制'),
              });
              return;
            }
          }
          this.handleConfirmVolume();
        })
        .catch((e) => {
          console.error(e);
        });
    },
    // 确定新增或编辑挂载券
    async handleConfirmVolume() {
      try {
        this.addLoading = true;
        const fetchUrl = this.volumeFormData.id ? 'deploy/updateVolumeData' : 'deploy/createVolumeData';
        const params = this.formatParams();
        await this.$store.dispatch(fetchUrl, params);
        this.volumeDefaultSettings.isShow = false;
        this.$paasMessage({
          theme: 'success',
          message: this.volumeFormData.id ? this.$t('更新成功') : this.$t('新增成功'),
        });
        this.getVolumeList();
      } catch (error) {
        this.$paasMessage({
          theme: 'error',
          message: error.detail,
        });
      } finally {
        this.addLoading = false;
      }
    },
    // 取消编辑
    async handleCancelVolume() {
      const isClosed = await this.handleBeforeClose();
      if (!isClosed) {
        return;
      }
      this.volumeDefaultSettings.isShow = false;
    },
    // 转换数据格式
    convertToObjectIfPossible(value) {
      try {
        const formatDetail = value.replace(/'/g, '"');
        const parsedValue = JSON.parse(formatDetail);
        if (typeof parsedValue === 'object' && parsedValue !== null) {
          return parsedValue;
        }
      } catch (error) {
        // 解析失败，保持原样
      }
      return value;
    },
    clearFileSearch() {
      this.fileSearch = '';
    },
    handleImportFiles(files) {
      files.forEach(({ name, content }) => this.$set(this.volumeFormData.source_config_data, name, content));
      this.volumeFormData.sourceConfigArrData.unshift(...files.map(({ name }) => ({ value: name, isEdit: false })));
      this.fileSearch = '';
      this.handleClickLabelItem(0, files[0].name);
    },
    // 添加文件
    handleAddFile() {
      this.isAddFile = true;
      this.addFileInput = '';
      this.addFileNameError = false;
      this.$nextTick(() => {
        this.$refs.addFileInputRef.focus();
      });
    },
    isDuplicateFileName(name, excludedIndex = -1) {
      return this.volumeFormData.sourceConfigArrData
        .some((item, index) => index !== excludedIndex && item.value === name);
    },
    handleAddFileInput(value = this.addFileInput) {
      this.addFileNameError = !!value && this.isDuplicateFileName(value);
    },
    // 失去焦点添加
    handlerAddConfirm() {
      // 没有内容时 return
      if (!this.addFileInput) {
        this.isAddFile = false;
        this.addFileNameError = false;
        return;
      }
      // 重名时留在输入框内，用右侧校验图标提示，不弹窗
      if (this.isDuplicateFileName(this.addFileInput)) {
        this.addFileNameError = true;
        return;
      }
      this.addFileNameError = false;
      this.$set(this.volumeFormData.source_config_data, this.addFileInput, '');
      this.volumeFormData.sourceConfigArrData.unshift({ value: this.addFileInput, isEdit: false });
      this.isAddFile = false;
      this.fileSearch = '';
      this.handleClickLabelItem(0, this.addFileInput);
    },
    // 文件名失焦
    handleBlur(item, index) {
      if (!item.value) {
        item.value = this.curValue;
        item.isEdit = false;
        return;
      }
      if (this.isDuplicateFileName(item.value, index)) {
        this.$paasMessage({
          theme: 'error',
          message: this.$t('文件名重复'),
        });
        item.value = this.curValue;
        return;
      }
      item.isEdit = false;
      if (item.value !== this.curValue) {
        const fileContents = this.volumeFormData.source_config_data;
        this.$set(fileContents, item.value, fileContents[this.curValue]);
        this.$delete(fileContents, this.curValue);
      }
      this.curValue = item.value;
    },

    // 处理回车键
    async handleEnter(type) {
      await this.$nextTick();
      const input = type === 'add' ? this.$refs.addFileInputRef : this.$refs.editFileInputRef?.[0];
      input?.blur();
      await this.$nextTick();
      if (type === 'add' && this.addFileNameError) {
        this.$refs.addFileInputRef?.focus();
        return;
      }
      this.$refs.editorRefSlider?.handleFocus();
    },

    // 点击label
    handleClickLabelItem(i, key) {
      this.curValue = key;
      this.activeIndex = i;
      this.volumeFormData.sourceConfigArrData.forEach(e => (e.isEdit = false));
      // 以新文件的内容初始化 Monaco，避免复用上一个文件的视口行号。
      this.sliderEditordetail = this.volumeFormData.source_config_data[key];
    },

    // 删除一条左边的lable数据
    handleDeleteLabel(k, i) {
      this.volumeFormData.sourceConfigArrData.splice(i, 1);
      this.$delete(this.volumeFormData.source_config_data, k);
      this.resetData();
    },
    // 编辑左边的lable数据
    handleEditLabel(item, index) {
      this.handleClickLabelItem(index, item.value);
      item.isEdit = true;
      this.$nextTick(() => {
        this.$refs.editFileInputRef?.[0]?.focus();
      });
    },

    // 与后端 CharField 一致：纯空白（含换行）视为空内容。
    isFileContentEmpty(name) {
      const content = this.volumeFormData.source_config_data[name];
      return !String(content ?? '').trim();
    },

    handleEditorChange(value) {
      if (!this.curValue) return;
      this.sliderEditordetail = value;
      this.$set(this.volumeFormData.source_config_data, this.curValue, value);
    },

    async toggleVolumeEditorFullscreen() {
      this.isVolumeEditorFullscreen = !this.isVolumeEditorFullscreen;
      await this.$nextTick();
      this.$refs.editorRefSlider?.getEditor()?.layout();
      this.$refs.editorRefSlider?.handleFocus();
    },

    handleVolumeEditorEscape(event) {
      if (event.key !== 'Escape' || !this.isVolumeEditorFullscreen || this.isUploadDialogVisible) return;
      event.stopPropagation();
      this.toggleVolumeEditorFullscreen();
    },

    async handleBeforeClose() {
      return this.$isSidebarClosed(JSON.stringify(this.volumeFormData));
    },

    // 持久存储详情
    handlePersistentStorageDetails(row) {
      this.storageDetailsDialogConfig.visible = true;
      this.storageDetailsDialogConfig.bound_modules = row.persistent_storage_source?.bound_modules || [];
      this.storageDetailsDialogConfig.storage_size = row.persistent_storage_source?.storage_size || '1Gi';
    },

    // 获取持久化存储列表
    async getPersistentStorageList() {
      if (this.isPersistentStorageLoading) {
        return;
      }
      this.isPersistentStorageLoading = true;
      try {
        const res = await this.$store.dispatch('persistentStorage/getPersistentStorageList', {
          appCode: this.appCode,
          sourceType: defaultSourceType,
        });
        this.persistentStorageList = res;
      } catch (e) {
        this.$paasMessage({
          theme: 'error',
          message: e.detail || e.message || this.$t('接口异常'),
        });
      } finally {
        setTimeout(() => {
          this.isPersistentStorageLoading = false;
        }, 500);
      }
    },

    // 新增持久存储
    createPersistentStorage() {
      this.persistentStorageDailogVisible = true;
    },

    viewPersistentStorage() {
      this.$router.push({
        name: 'appPersistentStorage',
      });
    },

    // 切换资源类型
    handleChangeSourceType(value) {
      // 编辑态不允许切换
      if (this.isInEditMode) return;
      if (value === defaultSourceType) {
        // 集群特性未开启
        if (!this.isClusterPersistentStorageSupported) {
          this.showFunctionalDependencyDialog = true;
          return;
        }
        // 应用特性未开启
        if (!this.enablePersistentStorage) return;
      }
      this.volumeFormData.source_type = value;
      if (value === defaultSourceType && !this.persistentStorageList.length) {
        this.getPersistentStorageList();
      }
    },

    handleHidden() {
      this.isInEditMode = false;
      this.isUploadDialogVisible = false;
      this.isVolumeEditorFullscreen = false;
      this.persistentStorageList = [];
      this.enableSubpathMount = true;
    },

    // 切换生效环境
    handleEnvironmentChange() {
      if (this.isPersistentStorage) {
        this.volumeFormData.source_name = '';
      }
    },

    // 获取集群特性
    async getClusterPersistentStorageFeature() {
      try {
        const res = await this.$store.dispatch('persistentStorage/getClusterPersistentStorageFeature', {
          appCode: this.appCode,
        });
        this.isClusterPersistentStorageSupported = res;
      } catch (e) {
        this.$paasMessage({
          theme: 'error',
          message: e.detail || e.message || this.$t('接口异常'),
        });
      }
    },

    gotoMore() {
      const baseDocUrl = this.GLOBAL.LINK.BK_APP_DOC?.endsWith('/')
        ? this.GLOBAL.LINK.BK_APP_DOC
        : `${this.GLOBAL.LINK.BK_APP_DOC}/`;
      const docUrl = `${baseDocUrl}topics/paas/paas_persistent_storage`;
      window.open(docUrl, '_blank');
    },

    renderHeader(h, data) {
      const directive = {
        name: 'bkTooltips',
        content: this.subpathTip,
        width: 300,
        placement: 'top',
      };
      return (
        <span
          class="custom-header-cell"
          v-bk-tooltips={directive}
        >
          {data.column.label}
        </span>
      );
    },
  },
};
</script>

<style media="screen">
.query-button {
  width: auto;
  padding-right: 30px;
}
</style>

<style lang="scss">
.volume-slider {
  .bk-sideslider-wrapper {
    display: flex;
    flex-direction: column;
    overflow: hidden;

    .bk-sideslider-header,
    .bk-sideslider-footer {
      flex-shrink: 0;
    }

    .bk-sideslider-header,
    .bk-sideslider-closer,
    .bk-sideslider-title {
      height: 52px;
      line-height: 52px;
    }

    .bk-sideslider-title {
      font-size: 16px;
    }

    .bk-sideslider-content {
      flex: 1;
      min-height: 0;
      height: auto;
    }
  }
  .bk-sideslider-footer {
    border-top: 1px solid #dcdee5 !important;
    background: #fafbfd !important;
  }
}
.delete-volume-info-cls .bk-dialog-header-inner {
  word-break: break-word !important;
}
.store-select-popover-custom .bk-select-extension {
  padding: 0 10px;
}
.volume-store-module-table-cls.bk-table table {
  width: 432px !important;
}
.fuctional-deps-modal-ctx.is-show {
  z-index: 99999 !important;
}
</style>

<style lang="scss" scoped>
.volume-container {
  padding: 0 20px 20px;
  min-height: 200px;
  .tip {
    font-size: 12px;
    color: #979ba5;
  }
}
.activeTag {
  cursor: pointer;
  &:hover {
    color: #3a84ff;
  }
}

.volume-slider-header {
  display: inline-flex;
  align-items: center;
  height: 52px;
  vertical-align: top;
}

.header-sub-name {
  position: relative;
  margin-left: 8px;
  padding-left: 9px;
  color: #979ba5 !important;
  font-size: 14px;
  line-height: 22px;

  &::before {
    content: '';
    position: absolute;
    top: 50%;
    left: 0;
    width: 1px;
    height: 14px;
    background: #dcdee5;
    transform: translateY(-50%);
  }
}

.volume-slider-body {
  display: flex;
  height: 100%;
}

.slider-volume-content {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  min-height: 0;
  padding: 24px 24px 0;
}

.volume-slider-alert {
  flex-shrink: 0;
  margin-bottom: 24px;
}

.volume-form {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 0;

  &::after {
    flex-shrink: 0;
    height: 24px;
  }

  > .bk-form-item {
    flex-shrink: 0;
  }

  &.bk-form-vertical > .bk-form-item + .bk-form-item {
    margin-top: 24px;
  }

  :deep(.bk-label) {
    min-height: 20px;
    margin-bottom: 8px;
    line-height: 20px;
  }

  :deep(.bk-form-radio input[type='radio']) {
    margin-right: 6px;
  }
}

.volume-environment-options {
  display: flex;
  flex-wrap: wrap;
  gap: 12px 24px;
  :deep(.bk-form-radio) {
    margin-left: 0 !important;
  }
}

.volume-slider-footer {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 24px;
}

.label-icon i {
  display: inline-flex;
  flex: none;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  padding: 0;
  gap: 4px;
  cursor: pointer;
  font-size: 12px;
  color: #979ba5;

  &:hover {
    color: #3a84ff;
  }
}

.radio-style-wrapper {
  display: flex;
  align-items: center;
  min-height: 40px;
  padding: 0 16px;
  background: #ffffff;
  border: 1px solid #c4c6cc;
  border-radius: 2px;
  cursor: pointer;

  label {
    flex-shrink: 0;
  }

  .source-type-name {
    color: #63656e;
  }

  .tip {
    margin-left: 24px;
    font-size: 12px;
    color: #979ba5;
  }

  &.active {
    background: #e1ecff;
    border: 1px solid #3a84ff;
  }

  &.disabled {
    cursor: not-allowed;

    :deep(*) {
      cursor: not-allowed;
    }
  }

  // 未选中的禁用项维持置灰。选中项的名称保持正文色，说明保持次要色。
  &.disabled:not(.active) {
    .source-type-name,
    .tip {
      color: #c4c6cc;
    }
  }

  &.active.disabled {
    background: #f0f4ff;

    // 圆点沿用 bk-radio 的选中画法（padding + currentColor）。这里只把禁用色换成组件的禁用选中色。
    :deep(input[type='radio'].is-checked) {
      color: #a3c5fd;
      border-color: currentColor;
    }
  }

  &:last-child {
    margin-top: 12px;
  }
}

.create-persistent-storage-cls {
  display: flex;
  align-items: center;
  .content {
    position: relative;
    flex: 1;
    display: flex;
    justify-content: center;
    align-items: center;
    font-size: 12px;
    color: #63656e;
    cursor: pointer;
    i {
      font-size: 14px;
      transform: translateY(0px);
      color: #979ba5;
    }
    &:nth-child(2) {
      &::before {
        content: '';
        position: absolute;
        top: 50%;
        left: 0;
        width: 1px;
        height: 23px;
        background: #dcdee5;
        transform: translateY(-50%);
      }
    }
  }
  .refresh {
    width: 20px;
    text-align: center;
    position: relative;
    cursor: pointer;
    &::before {
      content: '';
      position: absolute;
      top: 50%;
      left: -9px;
      width: 1px;
      height: 23px;
      background: #dcdee5;
      transform: translateY(-50%);
    }
    i {
      font-size: 14px;
      color: #63656e;
    }
  }
}

.storage-header-title {
  color: #313238;
  .storage-header-sub-tip {
    margin-left: 20px;
    font-size: 14px;
    color: #63656e;
    span {
      color: #313238;
    }
  }
}

.volume-form > .volume-file-content {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-height: 388px;

  :deep(.bk-form-content) {
    display: flex;
    flex: 1;
    min-height: 0;
  }
}

.file-container {
  flex: 1;
  min-width: 0;
  min-height: 360px;
  background: #f5f7fa;

  > .label-container {
    display: flex;
    flex: 0 0 270px;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
  }

  .volume-file-toolbar {
    display: flex;
    flex-shrink: 0;
    align-items: center;
    justify-content: space-between;
    height: 48px;
    padding: 0 16px;
    font-size: 12px;
    color: #63656e;

    .paasng-upload-2 {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 24px;
      height: 24px;
      font-size: 16px;
      line-height: 1;
      color: #979ba5;
      border-radius: 2px;
      cursor: pointer;

      &:hover {
        color: #3a84ff;
        background: #e1ecff;
      }
    }
  }

  .volume-file-search {
    flex-shrink: 0;
    padding: 0 16px;
  }

  .volume-file-search-empty {
    display: flex;
    flex: 1;
    align-items: center;
    justify-content: center;
    min-height: 0;
    overflow: auto;

    :deep(.paas-table-serch) {
      width: 100%;
    }
  }

  .addFile {
    flex-shrink: 0;
    height: 40px;
    line-height: 40px;
    color: #3a84ff;
    cursor: pointer;

    .addFileText,
    .addFileInput {
      padding: 0 16px;
      font-size: 12px;
    }

    .addFileInput {
      position: relative;
      display: flex;
      align-items: center;
      height: 40px;
      line-height: normal;

      :deep(.bk-form-control) {
        width: 100%;
      }

      &.is-error {
        // 组件 focus 态用 !important 把边框锁成主题蓝，校验出现时需要盖过它。
        :deep(.bk-form-input),
        :deep(.bk-form-input:focus) {
          padding-right: 28px;
          border-color: #ea3636 !important;
        }
      }

      .add-file-error-icon {
        position: absolute;
        top: 50%;
        right: 24px;
        z-index: 2;
        font-size: 16px;
        line-height: 1;
        color: #ea3636;
        cursor: pointer;
        transform: translateY(-50%);
      }
    }
  }

  .volume-file-rows {
    min-height: 0;
    margin: 0 16px 16px;
    overflow-y: auto;
    background: #fff;

    &:empty {
      border: 0;
    }

    .label-container {
      height: 40px;
      padding: 0 16px;
      line-height: 40px;
      color: #63656e;
      cursor: pointer;

      &:hover {
        background: #f5f7fa;
      }

      &.active {
        padding-left: 12px;
        color: #3a84ff;
        background: #e1ecff;
        border-left: 4px solid #3a84ff;
      }

      &.is-content-error {
        color: #ea3636;
        background: #fff2f2;
      }

      &.active.is-content-error {
        border-left-color: #ea3636;
      }

      &.is-edit {
        padding: 0 8px;
      }
    }

    .label-item {
      width: 100%;
      min-width: 0;
      font-size: 12px;
    }

    .label-icon {
      flex: none;
      // 抵消图标按钮的内部留白，保持左右视觉间距一致。
      margin-right: -8px;
    }

    .file-name-wrap {
      flex: 1;
      min-width: 0;
    }

    .label-text {
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    .empty-content-icon {
      flex: none;
      margin-left: 6px;
      font-size: 16px;
      line-height: 1;
      color: #ea3636;
      cursor: pointer;
    }

    .paasng-icon-close {
      font-size: 24px;
      cursor: pointer;
    }
  }

  .editor {
    display: flex;
    flex: 1;
    flex-direction: column;
    min-width: 0;
    min-height: 0;

    &.is-fullscreen {
      position: fixed;
      inset: 0;
      z-index: 99;
      background: #1a1a1a;
    }

    .volume-file-editor-title {
      display: flex;
      flex-shrink: 0;
      align-items: center;
      height: 40px;
      padding: 0 24px;
      font-size: 12px;
      line-height: 40px;
      color: #c4c6cc;
      background: #2e2e2e;
    }

    .editor-file-name {
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }

    .volume-editor-actions {
      display: flex;
      flex-shrink: 0;
      align-items: center;
      gap: 8px;
      margin-left: auto;
      padding-left: 16px;
    }

    .volume-editor-action {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 24px;
      height: 24px;
      padding: 0;
      font-size: 16px;
      line-height: 1;
      color: #979ba5;
      background: transparent;
      border: 0;
      border-radius: 2px;
      cursor: pointer;

      i.paasng-un-full-screen,
      i.paasng-full-screen {
        font-size: 14px;
      }

      &:hover,
      &:focus-visible {
        color: #3a84ff;
        background: #3a3b3f;
      }

      &:disabled {
        color: #63656e;
        background: transparent;
        cursor: not-allowed;
      }
    }

    .editor-file-error {
      flex: none;
      margin-left: 8px;
      font-size: 12px;
      line-height: 1;
      color: #ea3636;
    }

    .resource-editor {
      flex: 1;
      min-height: 0;
      border-radius: 0;

      :deep(.monaco-editor),
      :deep(.monaco-editor-background),
      :deep(.margin) {
        background-color: #1a1a1a;
      }

      &.readonly-cls :deep(.view-line span) {
        color: #979ba5 !important;
      }
    }
  }
}
.store-select-popover-custom .option-content {
  display: flex;
  justify-content: space-between;
  .name {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .info {
    flex-shrink: 0;
  }
}
</style>
