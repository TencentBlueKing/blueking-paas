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

from typing import Union

from bkpaas_auth import get_user_by_user_id
from bkpaas_auth.models import User as RequestUser
from django.utils.translation import gettext_lazy as _
from rest_framework import permissions
from rest_framework.exceptions import ValidationError

from paasng.infras.accounts.constants import AccountFeatureFlag as AFF
from paasng.infras.accounts.models import AccountFeatureFlag
from paasng.platform.applications.constants import AppFeatureFlag as AppFeatureFlagConst
from paasng.platform.applications.models import Application


def app_has_feature(key: AppFeatureFlagConst):
    """A factory function which generates a Permission class for app feature flag"""

    class Permission(permissions.BasePermission):
        def has_object_permission(self, request, view, app: Application):
            return app.feature_flag.has_feature(key)

    return Permission


def ensure_can_create_cloud_native_app(user: Union[RequestUser, str]) -> None:
    """校验用户是否有权限创建云原生应用, 无权限时抛出 ValidationError

    支持传入用户对象或用户 ID 字符串（如 create_application 的 operator 参数）
    """
    if isinstance(user, str):
        user = get_user_by_user_id(user)
    if not AccountFeatureFlag.objects.has_feature(user, AFF.ALLOW_CREATE_CLOUD_NATIVE_APP):
        raise ValidationError(_("你无法创建云原生应用"))
