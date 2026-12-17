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

"""In-memory preview add-on credentials shared by Shell and the app process.

Credentials are fetched from the control plane on enable_mysql / launch and never written to
disk. The Shell env dict is mutated in place so mid-turn enable_mysql is visible to later
`uv run` commands without rebuilding the agent.
"""

from __future__ import annotations

from collections.abc import Mapping


class PreviewAddonEnv:
    """Mutable bag of add-on environment variables for one Runtime."""

    def __init__(self) -> None:
        self._values: dict[str, str] = {}
        self._shell_env: dict[str, str] | None = None
        self._shell_keys: set[str] = set()

    def attach_shell(self, shell_env: dict[str, str]) -> None:
        """Keep a reference to the Shell capability's env dict and apply any cached values."""

        self._shell_env = shell_env
        self._apply_shell()

    def replace(self, values: Mapping[str, str]) -> None:
        """Replace the cached credentials and push them into the attached Shell env."""

        if self._shell_env is not None:
            for key in self._shell_keys:
                self._shell_env.pop(key, None)

        self._values = dict(values)
        self._shell_keys = set(values)
        self._apply_shell()

    def as_dict(self) -> dict[str, str]:
        """Return a copy of the cached credentials."""

        return dict(self._values)

    def merge_into(self, env: dict[str, str]) -> None:
        """Copy cached credentials onto env (used when spawning the app process)."""

        env.update(self._values)

    def _apply_shell(self) -> None:
        if self._shell_env is None:
            return
        self._shell_env.update(self._values)
