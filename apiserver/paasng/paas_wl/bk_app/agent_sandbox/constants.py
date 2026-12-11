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

from blue_krill.data_types.enum import EnumField, StrStructuredEnum

# ================================
# Constants for "K8s Pod Sandbox"
# ================================

# The default termination grace period seconds for sandbox pod
DEFAULT_TERMINATION_GRACE_PERIOD_SECONDS = 3
# The default resource specification for sandbox pod
# Only requests are used, limits are imported from the platform default.
DEFAULT_RESOURCES = {
    "requests": {"cpu": "50m", "memory": "128Mi"},
}


# The name of the container running the sandbox daemon and user workload
SANDBOX_MAIN_CONTAINER_NAME = "main"

# The command for sandbox daemon
DAEMON_BINARY_PATH = "/usr/local/bin/daemon"
DAEMON_COMMAND = [DAEMON_BINARY_PATH]
# The bind port for sandbox daemon
DAEMON_BIND_PORT = 30000

# Default of sandbox/daemon PRE_START_TIMEOUT. The daemon does not listen until
# pre_start.sh finishes, so the Pod startupProbe and the create API must cover it.
PRE_START_TIMEOUT_SECONDS = 300
# Schedule and image pull before the container process is Running.
WORKLOAD_START_MARGIN_SECONDS = 120
# EndpointSlice, kube-proxy and router DNS after the Pod is Ready.
ROUTE_READY_MARGIN_SECONDS = 30
# startupProbe period. failureThreshold is PRE_START_TIMEOUT_SECONDS / this value.
STARTUP_PROBE_PERIOD_SECONDS = 1

# ================================
# Constants for SandboxInstance CR (cube)
# ================================

SANDBOX_INSTANCE_API_VERSION = "advanced.bkbcs.tencent.com/v1beta1"
SANDBOX_INSTANCE_DESIRED_STATE_RUNNING = "Running"
SANDBOX_INSTANCE_RUNTIME_CLASS_NAME = "cube"
SANDBOX_INSTANCE_NETWORK_MODE = "direct-cni"


class SandboxInstancePhase(StrStructuredEnum):
    """SandboxInstance CR ``status.phase``."""

    PENDING = EnumField("Pending", label="等待中")
    CREATING = EnumField("Creating", label="创建中")
    RUNNING = EnumField("Running", label="运行中")
    FAILED = EnumField("Failed", label="失败")


# The prefix for 'agent sandbox router' domain, the full domain is expected to be "{prefix}.{root_domain}"
# "agent-sandbox-router" (length > 16) will not conflict with app_code
AGENT_SANDBOX_ROUTER_SUBDOMAIN_PREFIX = "agent-sandbox-router"


# ================================
# Shared Volume (CFS inline)
# ================================


# The fixed name used for the single CSI inline volume inside the sandbox Pod spec.
# Multiple logical mount points share this single volume and are distinguished by subPath.
SHARED_VOLUME_NAME_IN_POD = "cfs"
