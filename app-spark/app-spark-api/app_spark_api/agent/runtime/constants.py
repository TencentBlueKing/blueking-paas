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

from enum import StrEnum

# The agent reads its whole configuration from variables under this prefix.
ENV_PREFIX = "APP_SPARK_AGENT_"

# 模型相关的 agent 变量只能由模型来源决定。extra_env 里不许出现：否则一份配置就能把固定 key
# 塞给本该拿用户态 token 的 Runtime，或者让 bkaidev 的 Runtime 回落到共享密钥。
MODEL_ENV_NAMES = frozenset(
    f"{ENV_PREFIX}{name}"
    for name in ("MODEL", "MODEL_API_KEY", "BK_AIDEV_ACCESS_TOKEN", "BK_AIDEV_TENANT_ID", "MODEL_BASE_URL", "MODEL_ID")
)


class AgentRuntimeProviderType(StrEnum):
    """How an Agent Runtime is obtained for a conversation."""

    # 在本机 spawn 一个 agent 进程。开发与测试用，进程句柄只存在内存里。
    LOCAL_PROCESS = "local_process"
    # 每个会话分配一个远程沙箱，并在沙箱内启动 Agent Runtime；Agent 由沙箱模板预装。
    # 预览直接打开 get_host 查回来的域名，不经过本服务。
    E2B = "e2b"


class ModelSource(StrEnum):
    """Where an Agent Runtime's model calls go."""

    # bkaidev 的 OpenAI 兼容 LLM 网关，凭当前用户换来的 access_token 调用。
    BKAIDEV = "bkaidev"
    # 直连模型厂商，用 AGENT_DIRECT_MODEL_CONFIG 里固定的 api_key。
    DIRECT = "direct"


class PreviewStartOutcome(StrEnum):
    """What the Runtime did with a request to start the workspace application for preview."""

    # 已在拉起，或本来就在跑。是否起来了不在这里等，看 /health 的 dev_server_status。
    STARTING = "starting"
    # 工作区里还没有能启动的项目，比如项目刚建、模型还没写出代码。不是失败：等模型写完，它自己会拉起。
    NO_PROJECT = "no_project"


class PromptPriority(StrEnum):
    WHEN_IDLE = "when_idle"
    ASAP = "asap"


class PromptEditAction(StrEnum):
    PROMOTE = "promote"
    REMOVE = "remove"


class PromptChangeFailure(StrEnum):
    """修改消息队列失败的原因。"""

    RUN_ENDED = "ended"
    PROMPT_NOT_PENDING = "not_pending"
    QUEUE_FULL = "full"
