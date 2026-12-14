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

from rest_framework.filters import BaseFilterBackend

from paasng.plat_admin.admin42.serializers.application import ApplicationFilterSLZ
from paasng.platform.applications.models import Application, BaseApplicationFilter


class ApplicationFilterBackend(BaseFilterBackend):
    """应用过滤器
    使用场景：应用资源方案（普通应用可以在 Admin42 页面上调整）
    """

    def filter_queryset(self, request, queryset, view):
        if queryset.model != Application:
            raise ValueError("ApplicationFilterBackend only support to filter Application")

        # 校验 filter 参数
        query_slz = ApplicationFilterSLZ(data=request.query_params)
        query_slz.is_valid(raise_exception=True)
        query_params = query_slz.data

        return BaseApplicationFilter.filter_queryset(queryset=queryset, **query_params)
