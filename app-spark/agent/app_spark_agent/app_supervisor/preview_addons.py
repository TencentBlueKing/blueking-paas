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

"""按当前版本声明确定可用的增强服务、连接字段和启动前命令。"""

from __future__ import annotations

from collections.abc import Mapping

from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.app_arch.pyproject import WorkspacePyproject
from app_spark_agent.app_arch.stacks import AppStack, get_stack_spec
from app_spark_agent.app_supervisor.project_env import ADDON_CONNECTION_KEYS

ADDON_DISPLAY_NAMES: dict[AddonKind, str] = {AddonKind.MYSQL: "MySQL"}


def get_preview_addons(project: WorkspacePyproject, stack: AppStack) -> frozenset[AddonKind]:
    """Return the declared add-ons whose credentials this runtime can inject."""
    if stack is not AppStack.DJANGO:
        return frozenset()
    declared = project.addons
    return frozenset(kind for kind in ADDON_CONNECTION_KEYS if kind in declared)


def filter_addon_env(kind: AddonKind, env: Mapping[str, str]) -> dict[str, str]:
    """Keep only the connection fields allowed for this add-on."""
    allowed = ADDON_CONNECTION_KEYS[kind]
    return {key: value for key, value in env.items() if key in allowed}


def get_addon_pre_start_args(stack: AppStack, addons: frozenset[AddonKind]) -> tuple[str, ...] | None:
    """Run Django migrations only for versions that use MySQL."""
    if AddonKind.MYSQL in addons:
        return get_stack_spec(stack).pre_start_args
    return None
