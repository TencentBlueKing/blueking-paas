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

"""Authoritative mapping from domain/infrastructure exceptions to public ``error_codes``.

Shared by the HTTP API boundary (:mod:`app_spark_api.api`), background tasks (such as message
delivery), and mid-stream SSE error reporting so user-facing error descriptions never drift or
leak internal URLs, credentials, or process logs.

Imports only leaf ``exceptions`` modules so loading this module has no ORM or router side effects.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app_spark_api.addons.exceptions import AddonNotConfiguredError, AddonUnavailableError
from app_spark_api.agent.conversations.exceptions import (
    AttachmentStorageError,
    ConversationClosedError,
    ConversationStateError,
    InvalidHistoryCursorError,
    ModelImageInputUnsupportedError,
    RunNotFoundError,
    RunNotInProgressError,
)
from app_spark_api.agent.runtime.exceptions import (
    AgentAskUserConflictError,
    AgentAskUserValidationError,
    AgentBusyError,
    AgentPreviewPortTakenError,
    AgentRuntimeError,
    AgentWorkspaceBusyError,
    AgentWorkspaceSavePendingError,
    ModelAccessConfigurationError,
    ModelCredentialMissingError,
    ModelNotAvailableError,
)
from app_spark_api.infras.bk_access_token.exceptions import AccessTokenError
from app_spark_api.infras.bkaidev.exceptions import BkAidevGatewayError
from app_spark_api.infras.forgejo.exceptions import ForgejoError
from app_spark_api.repository.git.exceptions import GitRepositoryNotReadyError, RepoServerConfigurationError
from app_spark_api.repository.storage.exceptions import StorageConfigurationError
from app_spark_api.utils.api_errors.error_codes import error_codes
from app_spark_api.utils.api_errors.translator import CapturedError, ErrorTranslator

if TYPE_CHECKING:
    from collections.abc import Mapping
    from contextlib import AbstractContextManager

    from blue_krill.web.std_error import APIError

# Translate integration and domain failures to public error codes. The original message is
# for operators, not callers: it may name a sibling conversation, quote the Agent's own body,
# or include a process log tail.
DOMAIN_ERROR_TRANSLATOR = ErrorTranslator(
    {
        RepoServerConfigurationError: error_codes.REPO_SERVER_CONFIGURATION_ERROR,
        ForgejoError: error_codes.REPO_SERVER_UNAVAILABLE,
        GitRepositoryNotReadyError: error_codes.GIT_REPOSITORY_NOT_READY,
        # Both closing and advancing a conversation can fail this way; retrying
        # cannot reopen a closed conversation.
        ConversationClosedError: error_codes.CONVERSATION_CLOSED,
        InvalidHistoryCursorError: error_codes.INVALID_HISTORY_CURSOR,
        RunNotFoundError: error_codes.RUN_NOT_FOUND,
        RunNotInProgressError: error_codes.RUN_NOT_RUNNING,
        AttachmentStorageError: error_codes.ATTACHMENT_STORAGE_UNAVAILABLE,
        ModelImageInputUnsupportedError: error_codes.MODEL_IMAGE_INPUT_UNSUPPORTED,
        ConversationStateError: error_codes.CONVERSATION_STATE_UNAVAILABLE,
        StorageConfigurationError: error_codes.STORAGE_CONFIGURATION_ERROR,
        AddonNotConfiguredError: error_codes.ADDON_NOT_CONFIGURED,
        AddonUnavailableError: error_codes.ADDON_UNAVAILABLE,
        AgentBusyError: error_codes.AGENT_BUSY,
        AgentWorkspaceBusyError: error_codes.AGENT_WORKSPACE_BUSY,
        AgentWorkspaceSavePendingError: error_codes.AGENT_WORKSPACE_SAVE_PENDING,
        AgentAskUserConflictError: error_codes.ASK_USER_CONFLICT,
        AgentAskUserValidationError: error_codes.ASK_USER_RESPONSE_INVALID,
        AgentPreviewPortTakenError: error_codes.PREVIEW_PORT_TAKEN,
        ModelAccessConfigurationError: error_codes.MODEL_ACCESS_CONFIGURATION_ERROR,
        ModelCredentialMissingError: error_codes.MODEL_CREDENTIAL_MISSING,
        ModelNotAvailableError: error_codes.MODEL_NOT_AVAILABLE,
        AccessTokenError: error_codes.MODEL_ACCESS_TOKEN_UNAVAILABLE,
        BkAidevGatewayError: error_codes.MODEL_CATALOG_UNAVAILABLE,
        AgentRuntimeError: error_codes.AGENT_UNAVAILABLE,
    }
)


def lookup_domain_error(exc: Exception) -> APIError | None:
    """Resolve a domain/infrastructure exception to its public :class:`APIError`, or ``None``.

    :param exc: Exception instance to look up.
    :return: Matching :class:`APIError` descriptor/instance, or ``None`` if unmatched.
    """
    return DOMAIN_ERROR_TRANSLATOR.lookup(exc)


def safe_error_message(exc: Exception, *, fallback: str) -> str:
    """Return a user-safe message for ``exc`` using :data:`DOMAIN_ERROR_TRANSLATOR`.

    Example::

        try:
            await submit_turn()
        except Exception as exc:
            logger.exception("Turn failed")
            await record_failure(safe_error_message(exc, fallback="The message could not be sent."))

    :param exc: Exception instance to describe.
    :param fallback: User-safe message returned when ``exc`` has no domain mapping.
    :return: Public error message without internal details.
    """
    return DOMAIN_ERROR_TRANSLATOR.safe_message(exc, fallback=fallback)


def translate_domain_errors(
    *,
    fallback: APIError | None = None,
    overrides: Mapping[type[Exception], APIError] | None = None,
) -> AbstractContextManager[None]:
    """Context manager re-raising matched domain exceptions as :class:`APIError`.

    :param fallback: Optional :class:`APIError` raised for unmatched ``Exception`` instances.
    :param overrides: Optional per-block rules layered on top of :data:`DOMAIN_ERROR_TRANSLATOR`.
    """
    return DOMAIN_ERROR_TRANSLATOR.translate(fallback=fallback, overrides=overrides)


def capture_safe_error(
    *,
    fallback: str,
    overrides: Mapping[type[Exception], APIError] | None = None,
    passthrough: type[Exception] | tuple[type[Exception], ...] = (),
) -> AbstractContextManager[CapturedError]:
    """Context manager capturing any ``Exception`` into a user-safe :class:`CapturedError`.

    Example::

        with capture_safe_error(fallback="The Agent Runtime stopped responding.") as captured:
            async for chunk in chunks:
                yield chunk
        if captured.failed:
            logger.error("Stream broke", exc_info=captured.exc)
            yield make_error_event(captured.message)

    :param fallback: Safe message recorded when the caught exception has no domain mapping.
    :param overrides: Optional per-block rules layered on top of :data:`DOMAIN_ERROR_TRANSLATOR`.
    :param passthrough: Exception type(s) that should propagate instead of being captured.
    """
    return DOMAIN_ERROR_TRANSLATOR.capture(fallback=fallback, overrides=overrides, passthrough=passthrough)
