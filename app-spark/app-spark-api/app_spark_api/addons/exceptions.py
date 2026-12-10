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

"""开通增强服务失败。按该由谁处理分成两类，原因只写进日志，不给调用方看。"""


class AddonError(Exception):
    """为项目开通增强服务失败的基类。"""


class AddonNotConfiguredError(AddonError):
    """本部署还不能开通该服务，要管理员配置后才行。

    原因可能是本服务没配好开发者中心的对接、没获得授权，或开发者中心没给 AppSpark 配置该服务的方案。
    """


class AddonUnavailableError(AddonError):
    """开发者中心这次没能给出实例，稍后重试可能成功。"""
