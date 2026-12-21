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

from datetime import timedelta
from enum import StrEnum


class InitialRunStatus(StrEnum):
    """从一句话创建项目后，后台启动第一轮对话的任务状态。

    * PENDING：任务排队中，或正在拉起 Runtime 与发起首轮对话；
    * STARTED：Runtime 已接受这一轮对话，后续由会话的 ``running`` / ``run_id`` 与事件流接管；
    * FAILED：启动失败或超时，``error_msg`` 说明原因，用户可重新发送。
    """

    PENDING = "pending"
    STARTED = "started"
    FAILED = "failed"


# 后台首轮启动超过这个时长仍没有结论就判为失败：覆盖排队、E2B 沙箱创建（120s）、Agent 启动与
# 发起首轮请求；worker 被杀或任务丢失时，轮询仍能收束而不是永久卡在「正在准备运行环境」。
INITIAL_RUN_TIMEOUT = timedelta(minutes=6)

INITIAL_RUN_ERROR_MAX_LENGTH = 2000
INITIAL_RUN_START_FAILED_MESSAGE = "Failed to start the initial conversation turn."
INITIAL_RUN_TIMED_OUT_MESSAGE = "Starting the initial conversation turn did not finish in time."
