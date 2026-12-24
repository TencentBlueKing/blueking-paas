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

from paasng.utils.basic import re_path

from .views import BkPluginDistributorViewSet, BkPluginTagViewSet

urlpatterns = [
    re_path(
        r"^api/plat_mgt/bk_plugins/tags/$",
        BkPluginTagViewSet.as_view({"get": "list", "post": "create"}),
        name="plat_mgt.bk_plugins.tags.list_create",
    ),
    re_path(
        r"^api/plat_mgt/bk_plugins/tags/(?P<pk>[^/]+)/$",
        BkPluginTagViewSet.as_view({"get": "retrieve", "put": "update", "delete": "destroy"}),
        name="plat_mgt.bk_plugins.tags.retrieve_update_destroy",
    ),
    re_path(
        r"^api/plat_mgt/bk_plugins/distributors/$",
        BkPluginDistributorViewSet.as_view({"get": "list", "post": "create"}),
        name="plat_mgt.bk_plugins.distributors.list_create",
    ),
    re_path(
        r"^api/plat_mgt/bk_plugins/distributors/(?P<pk>[^/]+)/$",
        BkPluginDistributorViewSet.as_view({"get": "retrieve", "put": "update", "delete": "destroy"}),
        name="plat_mgt.bk_plugins.distributors.retrieve_update_destroy",
    ),
]
