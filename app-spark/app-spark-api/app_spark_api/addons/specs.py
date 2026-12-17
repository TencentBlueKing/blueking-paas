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

"""各种增强服务在本部署的申请规则，全部来自 BKPAAS_ADDONS，代码里不提供默认值。"""

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from app_spark_api.addons.constants import AddonKind, AddonSpec
from app_spark_api.addons.exceptions import AddonNotConfiguredError


def get_addon_spec(kind: AddonKind) -> AddonSpec:
    """返回 kind 在本部署的申请规则。

    :param kind: 服务类型。
    :return: BKPAAS_ADDONS 中为 kind 配置的完整规则。
    :raises AddonNotConfiguredError: 本部署没配该服务，或配了但不完整。
    """
    addon = settings.BKPAAS_ADDONS.get(kind.value)
    if not addon:
        raise AddonNotConfiguredError(f"{kind} is not configured in BKPAAS_ADDONS")
    if not isinstance(addon, dict):
        raise AddonNotConfiguredError(f"BKPAAS_ADDONS.{kind} must be a mapping")
    try:
        return AddonSpec(**addon)
    except (TypeError, ValueError) as exc:
        raise AddonNotConfiguredError(f"BKPAAS_ADDONS.{kind} is incomplete: {exc}") from exc


def check_addon_settings() -> None:
    """检查 BKPAAS_ADDONS 中已登记服务的配置。没配的服务不检查，调用时再报未配置。

    :raises ImproperlyConfigured: 某个已登记服务的配置不是映射、缺字段、有不认识的项，或值不是非空字符串。
    """
    for kind in AddonKind:
        addon = settings.BKPAAS_ADDONS.get(kind.value)
        if addon is None:
            continue
        if not isinstance(addon, dict):
            raise ImproperlyConfigured(f"BKPAAS_ADDONS.{kind} must be a mapping")
        try:
            AddonSpec(**addon)
        except (TypeError, ValueError) as exc:
            raise ImproperlyConfigured(f"BKPAAS_ADDONS.{kind} is invalid: {exc}") from exc
