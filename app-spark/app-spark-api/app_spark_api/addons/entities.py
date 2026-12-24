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

"""增强服务查询接口的响应结构。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import attrs
from ninja import Field, Schema

if TYPE_CHECKING:
    from app_spark_api.addons.services import MysqlAddonState, MysqlConnectionState


class MysqlConnectionResponse(Schema):
    """某一环境的 MySQL 连接信息；未就绪时字段为空。"""

    status: str = Field(
        description=(
            "连接状态。preview：not_enabled / requesting / active / released / unavailable；"
            "prod：not_enabled / not_published / not_provisioned / active / unavailable"
        )
    )
    host: str | None = Field(default=None, description="主机地址")
    port: int | None = Field(default=None, description="端口")
    name: str | None = Field(default=None, description="数据库名")
    username: str | None = Field(default=None, description="用户名")
    password: str | None = Field(default=None, description="密码")
    admin_url: str | None = Field(
        default=None, description="增强服务管理入口链接（含时效性凭证，由增强服务动态签发；不支持时为空）"
    )

    @classmethod
    def from_state(cls, state: "MysqlConnectionState") -> "MysqlConnectionResponse":
        return cls(
            status=state.status,
            host=state.host,
            port=state.port,
            name=state.name,
            username=state.username,
            password=state.password,
            admin_url=state.admin_url,
        )


class MysqlAddonResponse(Schema):
    """项目 MySQL 增强服务在预览与正式环境的开通与连接信息。"""

    enabled: bool = Field(description="项目是否已启用 MySQL（发布时会绑定正式实例）")
    preview: MysqlConnectionResponse = Field(description="预览环境连接信息")
    prod: MysqlConnectionResponse = Field(description="正式环境连接信息")

    @classmethod
    def from_state(cls, state: "MysqlAddonState") -> "MysqlAddonResponse":
        return cls(
            enabled=state.enabled,
            preview=MysqlConnectionResponse.from_state(state.preview),
            prod=MysqlConnectionResponse.from_state(state.prod),
        )


@attrs.frozen
class MysqlConnection:
    """从环境变量解析出的 MySQL 连接字段。含密码，不进 repr。"""

    host: str
    port: int
    name: str
    username: str
    password: str = attrs.field(repr=False)
