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

"""Domain errors this package raises instead of leaking httpx or cattrs failures."""


class AgentRuntimeError(Exception):
    """Base class for every failure of the Agent Runtime integration."""


class AgentConfigurationError(AgentRuntimeError, ValueError):
    """The configured Agent Runtime provider or its settings are invalid."""


class ModelAccessConfigurationError(AgentConfigurationError):
    """The configured model source, or the bkaidev settings it needs, are invalid."""


class ModelNotAvailableError(AgentRuntimeError):
    """A turn asked for a model this deployment does not offer."""


class ModelCredentialMissingError(AgentRuntimeError):
    """A Runtime calling bkaidev needs the user's login to get a token, and the request had none."""


class AgentProvisionError(AgentRuntimeError):
    """An Agent Runtime could not be brought up for a conversation."""


class AgentResourceDeletionError(AgentRuntimeError):
    """A provider could not delete one category of Project-owned resource."""

    def __init__(self, category: str):
        self.category = category
        super().__init__(f"Could not delete {category}")


class AgentWorkspaceBusyError(AgentRuntimeError):
    """Another conversation already holds a live Runtime on the same workspace.

    A workspace belongs to a Project while a Runtime belongs to a conversation, so two
    conversations of one Project would otherwise have two agents editing the same files.
    """


class AgentUnavailableError(AgentRuntimeError):
    """The Agent Runtime could not be reached, or answered in a way it never should."""


class AgentRunSubmissionUncertainError(AgentUnavailableError):
    """A transport failure occurred before response headers arrived, so run acceptance is unknown."""


class AgentRunStartTimeout(AgentRunSubmissionUncertainError):
    """The Runtime may have accepted the run, but its response headers did not arrive in time."""


class AgentBusyError(AgentRuntimeError):
    """The Agent Runtime is already executing a run for this conversation."""


class AgentPreviewPortTakenError(AgentRuntimeError):
    """A process the Runtime did not start holds the port the workspace application must listen on.

    Not retried and not forced: the Runtime never kills a process it did not start, and whatever
    holds the port may well be the application itself, started by the model through its shell.
    """


class AgentWorkspaceSavePendingError(AgentRuntimeError):
    """The previous turn's files have not reached the Project's Git repository yet.

    Deliberately not a kind of :class:`AgentBusyError`, even though the Runtime reports both as
    409: no run is in progress, waiting a moment is not necessarily enough, and the way out is a
    different one. Collapsing the two would tell the user their agent is busy while it is in fact
    idle and unable to save.
    """


class AgentAskUserConflictError(AgentRuntimeError):
    """The conversation is no longer waiting on the referenced pending question(s) (HTTP 409)."""


class AgentAskUserValidationError(AgentRuntimeError):
    """The submitted answers do not satisfy the pending question schema or options (HTTP 422)."""
