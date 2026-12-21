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

"""在内存中保存允许注入预览工作区的增强服务连接信息。"""

from __future__ import annotations

from collections.abc import Mapping

from app_spark_agent.app_supervisor.project_env import MYSQL_CONNECTION_KEYS


class PreviewAddonEnv:
    """Mutable bag of add-on environment variables for one Runtime."""

    def __init__(self) -> None:
        self._values: dict[str, str] = {}

    def replace(self, values: Mapping[str, str]) -> None:
        """Replace the credentials for subsequent commands, dropping stale keys."""

        # 工作区注入发生在 Shell 的 denied_env_patterns 过滤之后，只允许预览库连接字段。
        self._values = {key: value for key, value in values.items() if key in MYSQL_CONNECTION_KEYS}

    def as_dict(self) -> dict[str, str]:
        """Return a copy of the cached credentials."""

        return dict(self._values)
