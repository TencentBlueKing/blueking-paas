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

"""Where an Agent Runtime comes from."""

from __future__ import annotations

import abc
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app_spark_api.agent.runtime.entities import (
        AgentRuntimeHandle,
        GitRemote,
        ModelAccessResolver,
        PreviewTarget,
        StateCallback,
    )


class AgentRuntimeProvider(abc.ABC):
    """Brings an Agent Runtime up for a conversation, and takes it down again.

    This is the seam the deployment story moves along. One implementation spawns a process on
    this host; a sandbox implementation owns the remote sandbox. Both hand back the same
    :class:`~app_spark_api.agent.runtime.entities.AgentRuntimeHandle` and the Runtime behind it
    speaks the same HTTP either way.
    """

    @property
    def supports_cross_process_runtimes(self) -> bool:
        """Whether a Runtime started in another process (such as a Celery worker) is reachable here.

        Providers that keep process handles only in local memory return ``False``, so background
        startup must run inside the API process itself. Database-backed remote sandbox providers
        override this to ``True``.
        """
        return False

    @abc.abstractmethod
    async def ensure(
        self,
        *,
        project_id: str,
        conversation_id: str,
        state_callback: StateCallback | None = None,
        git_remote: GitRemote | None = None,
        model_access: ModelAccessResolver | None = None,
    ) -> AgentRuntimeHandle:
        """Return a live Runtime for ``conversation_id``, starting one if needed.

        Only identity is passed in. Where the workspace and the durable state actually sit is
        the implementation's own business -- local directories here, something with no local
        path at all in a sandbox -- so deciding that is exactly what does not belong above this
        line.

        Implementations must be idempotent: a second call for a conversation that is already
        served has to return the running Runtime rather than start a rival one. A consequence
        worth stating: ``state_callback``, ``git_remote`` and ``model_access`` are only read when
        a Runtime is actually started, so a caller cannot use any of them to re-point a Runtime
        that is already up. ``model_access`` in particular must be called only then, and under the
        same guard that keeps two requests from starting rival Runtimes: a Runtime that is already
        up must not cost a token exchange, and one that died since the caller last looked must
        still get its credential.

        :param project_id: Project being developed; its workspace is shared by every one of its
            conversations.
        :param conversation_id: Conversation the Runtime is bound to, one per Runtime.
        :param state_callback: Where the Runtime should replicate its durable state, and the
            token to do it with. Omitted for a Runtime that is to keep its state to itself.
        :param git_remote: Where the Runtime should persist its workspace files. Omitted for a
            Runtime whose workspace is to live only on local disk.
        :param model_access: Returns how the Runtime calls its model. Required by any provider
            that starts an agent; its errors propagate unchanged.
        :return: Where the Runtime can be reached.
        :raises AgentProvisionError: If no Runtime could be brought up.
        :raises AgentWorkspaceBusyError: If another conversation of the same Project already
            holds a Runtime, which would put two agents in one workspace.
        """

    @abc.abstractmethod
    async def peek(self, conversation_id: str) -> AgentRuntimeHandle | None:
        """Return the Runtime already serving ``conversation_id``, without starting one.

        The counterpart to :meth:`ensure`, for the questions that must not cost a Runtime.
        Reporting whether a conversation has a run in flight is one; so is deciding whether a
        cold start needs its context injected. Answering those through ``ensure`` is what turns
        merely looking at a conversation into provisioning an agent for it.

        :param conversation_id: Conversation to look for.
        :return: Where the Runtime can be reached, or ``None`` if none is serving it.
        """

    @abc.abstractmethod
    async def preview_target(self, conversation_id: str) -> PreviewTarget | None:
        """Return where the conversation's preview is served, and how to reach it.

        The workspace application, not the Runtime's own API: what a user opens when they want
        to look at what the agent built. Asking the provider is the whole point -- where that
        application is reachable from is as provider-specific as where the Runtime lives, and
        it is the one thing the sandbox itself cannot say, since nothing inside it knows how
        the outside addresses it.

        The same answer serves both ways of opening it: when ``public`` is set the browser goes
        to ``base_url`` itself, otherwise this service proxies there with ``http_headers``.

        This never starts anything, for the same reason :meth:`peek` does not: looking at a
        conversation must not provision an agent for it.

        :param conversation_id: Conversation whose application is to be previewed.
        :return: The application's address plus the transport it needs, or ``None`` when no
            Runtime is serving the conversation and there is therefore nothing to open.
        """

    async def extend_lifetime(self, conversation_id: str) -> None:  # noqa: B027
        """Push back when the Runtime serving conversation_id is reclaimed for idleness.

        Called at the start of a turn and again when it ends. Only turns count as activity.
        Never raises: a failed renewal must not fail the turn. A provider whose Runtimes have
        no deadline of their own has nothing to do here.

        :param conversation_id: Conversation whose Runtime was just used.
        """

    async def needs_replacement(self, conversation_id: str) -> bool:
        """Tell whether the next turn would replace the Runtime serving conversation_id.

        Read-only, like peek. A provider that never retires a healthy Runtime on its own always
        answers False.

        :param conversation_id: Conversation to look at.
        :return: Whether the next ensure is going to start a new Runtime anyway.
        """
        return False

    @abc.abstractmethod
    async def terminate(self, conversation_id: str) -> None:
        """Shut down the Runtime serving ``conversation_id``, if there is one.

        Terminating an unknown conversation is not an error: callers clean up after failures
        they may not have caused.
        """

    @abc.abstractmethod
    async def delete_project_resources(self, project_id: str, conversation_ids: list[str]) -> None:
        """Stop a Project's Runtimes and delete provider-owned storage and credentials.

        :param project_id: Project whose provider resources are being deleted.
        :param conversation_ids: Every stored conversation identity of the Project.
        """

    @abc.abstractmethod
    async def shutdown(self) -> None:
        """Shut down every Runtime this provider is responsible for.

        For a service going down in an orderly way, and for tests that must not leak a Runtime
        into the next one.
        """
