# TencentBlueKing is pleased to support the open source community by making
# 蓝鲸智云 - PaaS 平台 (BlueKing - PaaS System) available.
# Copyright (C) Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except
# in compliance with the License. You may obtain a copy of the License at
#
#     http://opensource.org/licenses/MIT
#
# Unless required by applicable law or agreed to in writing, software distributed under
# the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
# either express or implied. See the License for the specific language governing permissions and
# limitations under the License.
#
# We undertake not to change the open source license (MIT license) applicable
# to the current version of the project delivered to anyone in the future.

"""蓝鲸网关请求头的名字。各调用方共用头名，放进头里的内容各自构造。"""

# 鉴权头，值是 JSON 字符串。
BKAPI_AUTHORIZATION_HEADER = "X-Bkapi-Authorization"

# 多租户请求头，声明这次调用所属的租户。
BK_TENANT_ID_HEADER = "X-Bk-Tenant-Id"
