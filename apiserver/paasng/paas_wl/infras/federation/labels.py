# -*- coding: utf-8 -*-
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

"""Clusternet Subscription 归属标签与清理选择器规范"""

from attrs import define

from paas_wl.bk_app.cnative.specs.constants import (
    BKAPP_CODE_ANNO_KEY,
    ENVIRONMENT_ANNO_KEY,
    MODULE_NAME_ANNO_KEY,
    WLAPP_NAME_ANNO_KEY,
)
from paas_wl.infras.federation.constants import (
    FEDERATION_MANAGED_BY_LABEL_KEY,
    FEDERATION_MANAGED_BY_VALUE,
    FEDERATION_SUB_CATEGORY_LABEL_KEY,
    FEDERATION_SUB_RESOURCE_TYPE_LABEL_KEY,
    SubscriptionCategory,
)
from paas_wl.infras.federation.names import require_non_empty


@define
class SubscriptionOwnerScope:
    """平台自管 Subscription 的归属维度"""

    app_code: str
    module_name: str
    environment: str
    wl_app_name: str

    def __attrs_post_init__(self) -> None:
        self.app_code = require_non_empty(self.app_code, "app_code")
        self.module_name = require_non_empty(self.module_name, "module_name")
        self.environment = require_non_empty(self.environment, "environment")
        self.wl_app_name = require_non_empty(self.wl_app_name, "wl_app_name")


def build_namespace_subscription_labels() -> dict[str, str]:
    """构造联邦命名空间 Subscription 的 label（不带 wl-app-name，防止 env 清理链路误删命名空间）"""
    return {
        FEDERATION_MANAGED_BY_LABEL_KEY: FEDERATION_MANAGED_BY_VALUE,
        FEDERATION_SUB_CATEGORY_LABEL_KEY: SubscriptionCategory.NAMESPACE.value,
    }


def build_subscription_labels(
    scope: SubscriptionOwnerScope,
    category: SubscriptionCategory,
    *,
    resource_type: str = "",
) -> dict[str, str]:
    category = SubscriptionCategory(category)
    if category == SubscriptionCategory.NAMESPACE:
        raise ValueError("Use build_namespace_subscription_labels for Namespace Subscription")
    labels = {
        FEDERATION_MANAGED_BY_LABEL_KEY: FEDERATION_MANAGED_BY_VALUE,
        BKAPP_CODE_ANNO_KEY: scope.app_code,
        MODULE_NAME_ANNO_KEY: scope.module_name,
        ENVIRONMENT_ANNO_KEY: scope.environment,
        WLAPP_NAME_ANNO_KEY: scope.wl_app_name,
        FEDERATION_SUB_CATEGORY_LABEL_KEY: category.value,
    }
    if resource_type.strip():
        labels[FEDERATION_SUB_RESOURCE_TYPE_LABEL_KEY] = resource_type.strip()
    return labels


def build_env_subscription_selector_labels(
    wl_app_name: str,
    *,
    category: SubscriptionCategory | None = None,
    resource_type: str = "",
) -> dict[str, str]:
    """构造按 env（wl_app）批量查询/清理平台自管 Subscription 的 label dict"""
    labels = {
        FEDERATION_MANAGED_BY_LABEL_KEY: FEDERATION_MANAGED_BY_VALUE,
        WLAPP_NAME_ANNO_KEY: require_non_empty(wl_app_name, "wl_app_name"),
    }
    if category is not None:
        labels[FEDERATION_SUB_CATEGORY_LABEL_KEY] = SubscriptionCategory(category).value
    if resource_type.strip():
        labels[FEDERATION_SUB_RESOURCE_TYPE_LABEL_KEY] = resource_type.strip()
    return labels
