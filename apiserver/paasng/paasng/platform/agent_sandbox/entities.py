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
"""Common entities used in agent sandbox."""

from attrs import define


@define(frozen=True)
class ExecResult:
    """单次命令执行结果"""

    stdout: str
    stderr: str
    exit_code: int


@define(frozen=True)
class WebConsoleSession:
    """BCS 提供的 WebConsole 会话"""

    session_id: str
    web_console_url: str


@define(frozen=True)
class CodeRunResult:
    """单次代码执行结果"""

    stdout: str
    stderr: str
    exit_code: int
