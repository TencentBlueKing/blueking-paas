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

"""项目增强服务查询接口：前端查看 MySQL 等是否已开通及连接信息。"""

# django-ninja 在运行时读取视图签名，HttpRequest 只在类型检查时导入，必须让注解保持为字符串。
from __future__ import annotations

from http import HTTPStatus
from typing import TYPE_CHECKING

from ninja import Path, Router

from app_spark_api.addons.entities import MysqlAddonResponse
from app_spark_api.addons.services import aget_mysql_addon
from app_spark_api.core.shortcuts import aget_project_or_404
from app_spark_api.entities import ERROR_RESPONSES
from app_spark_api.infras.accounts.auth import login_required

if TYPE_CHECKING:
    from django.http import HttpRequest

router = Router(tags=["addons"], auth=login_required)

PROJECT_ID = Path(..., description="项目 ID")


@router.get(
    "mysql/",
    response={**ERROR_RESPONSES, HTTPStatus.OK: MysqlAddonResponse},
    url_name="addons-mysql-retrieve",
    summary="查看项目 MySQL 增强服务的开通与连接信息",
)
async def get_mysql_addon(request: HttpRequest, project_id: str = PROJECT_ID):
    """返回项目是否启用了 MySQL，以及预览、正式环境的 host / port / name / username / password / admin_url。

    只读查询，不会申请实例。未启用、申请中、已释放、未发布、未分配正式实例时，对应环境的 status
    会标明原因，连接字段为空。
    """
    project = await aget_project_or_404(request, project_id)
    return MysqlAddonResponse.from_state(await aget_mysql_addon(project))
