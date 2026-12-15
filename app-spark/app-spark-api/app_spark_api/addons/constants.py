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

from enum import StrEnum

import attrs


class AddonKind(StrEnum):
    """项目可以申请的增强服务类型，值就是调用方在接口路径里用的名字。"""

    MYSQL = "mysql"


class PreviewStatus(StrEnum):
    # 实例申请中
    REQUESTING = "requesting"
    # 持有实例
    ACTIVE = "active"
    # 实例已释放
    RELEASED = "released"


@attrs.frozen
class AddonSpec:
    """向开发者中心申请某种服务的规则。"""

    # 增强服务在开发者中心注册的名字，由部署决定（如 MySQL 可能是 gcs_mysql）。
    service_name: str = attrs.field(validator=attrs.validators.min_len(1))
    # 开发者中心为 AppSpark 配置的方案名，预览实例建在它上面。它是 AppSpark 与开发者中心约定的逻辑名，
    # 各部署由运维映射到自己的真实方案。已有实例的幂等键绑定了方案，部署用起来之后不要再改。
    plan: str = attrs.field(validator=attrs.validators.min_len(1))


# 每种服务都要在这里登记，不在表里的服务调用方申请不到。这里是默认规则，各部署可用 BKPAAS_ADDONS 逐项覆盖。
ADDON_SPECS: dict[AddonKind, AddonSpec] = {
    AddonKind.MYSQL: AddonSpec(service_name="mysql", plan="default"),
}
