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

"""各种增强服务在本部署的申请规则：代码中登记的默认规则，叠加 BKPAAS_ADDONS 中的配置。"""

import attrs
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from app_spark_api.addons.constants import ADDON_SPECS, AddonKind, AddonSpec


def get_addon_spec(kind: AddonKind) -> AddonSpec:
    """返回 kind 对应的申请规则

    :param kind: 服务类型。
    :return: 登记的默认规则，叠加 BKPAAS_ADDONS 中为 kind 配置的项。
    """
    return attrs.evolve(ADDON_SPECS[kind], **settings.BKPAAS_ADDONS.get(kind.value, {}))


def check_addon_settings() -> None:
    """检查 BKPAAS_ADDONS 中已登记服务的配置，配错时让进程起不来，免得每次申请都报错。未登记的服务类型不会被读取，不检查。

    :raises ImproperlyConfigured: 配置不是映射、有不认识的项，或项的值不是非空字符串。
    """
    for kind in AddonKind:
        if not isinstance(settings.BKPAAS_ADDONS.get(kind.value, {}), dict):
            raise ImproperlyConfigured(f"BKPAAS_ADDONS.{kind} must be a mapping")
        try:
            get_addon_spec(kind)
        except (TypeError, ValueError) as exc:
            raise ImproperlyConfigured(f"BKPAAS_ADDONS.{kind} is invalid: {exc}") from exc
