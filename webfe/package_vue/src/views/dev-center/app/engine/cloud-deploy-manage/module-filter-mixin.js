/*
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
 */

export default {
  computed: {
    currentFilterModule() {
      const moduleName = this.$route.query.module || this.$route.params?.filterModule;
      return this.curAppModuleList.some(module => module.name === moduleName) ? moduleName : this.$t('全部模块');
    },
    showAllModulesButton() {
      return this.curAppModuleList.length > 1 && !!this.moduleValue && this.moduleValue !== this.$t('全部模块');
    },
  },
  watch: {
    '$route.query.module'(moduleName) {
      if (moduleName === undefined) {
        this.moduleValue = this.currentFilterModule;
      }
    },
  },
  methods: {
    handleShowAllModules() {
      this.moduleValue = this.$t('全部模块');
      if (this.$route.query.module !== undefined) {
        const query = { ...this.$route.query };
        delete query.module;
        this.$router.replace({ query });
      }
    },
  },
};
