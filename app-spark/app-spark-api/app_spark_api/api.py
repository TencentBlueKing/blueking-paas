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

from __future__ import annotations

import logging
from functools import partial
from http import HTTPStatus
from typing import TYPE_CHECKING

from blue_krill.web.std_error import APIError
from django.core.exceptions import PermissionDenied
from django.db import connections
from django.http import Http404
from ninja import Router
from ninja.errors import AuthenticationError, HttpError, ValidationError

from app_spark_api.addons.api import router as addons_router
from app_spark_api.agent.conversations.api import router as conversations_router
from app_spark_api.agent.conversations.internal_api import router as conversation_state_router
from app_spark_api.agent.model_catalog.api import router as model_catalog_router
from app_spark_api.core.projects.api import router as projects_router
from app_spark_api.error_mappings import DOMAIN_ERROR_TRANSLATOR
from app_spark_api.infras.accounts.api import router as accounts_router
from app_spark_api.publication.api import router as publication_router
from app_spark_api.publication.api import versions_router
from app_spark_api.repository.git.api import router as git_repository_router
from app_spark_api.utils.api_errors.error_codes import error_codes
from app_spark_api.utils.api_errors.hooks import AppSparkNinjaAPI, handle_validation_error

if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponse

logger = logging.getLogger(__name__)

root_router = Router()
root_router.add_router("/accounts/", accounts_router)
root_router.add_router("/models/", model_catalog_router)
root_router.add_router("/projects/", projects_router)
root_router.add_router("/projects/{project_id}/git-repository/", git_repository_router)
root_router.add_router("/projects/{project_id}/conversations/", conversations_router)
root_router.add_router("/projects/{project_id}/versions/", versions_router)
root_router.add_router("/projects/{project_id}/publication/", publication_router)
root_router.add_router("/projects/{project_id}/addons/", addons_router)
# Mounted under `/internal/` and addressed by conversation id rather than by project and
# number: the caller is an Agent Runtime this service started, it has no user and no project
# context, and the token it holds names exactly one conversation. Keeping it off the
# project-scoped prefix is also what keeps it visibly out of the user-facing surface.
root_router.add_router("/internal/conversations/", conversation_state_router)

api = AppSparkNinjaAPI(title="App Spark API", urls_namespace="api")
api.add_router("", root_router)


# Layer HTTP framework exceptions and the 500 fallback onto the authoritative domain mapping.
_API_ERROR_TRANSLATOR = DOMAIN_ERROR_TRANSLATOR.extend(
    {
        AuthenticationError: error_codes.AUTHENTICATION_REQUIRED,
        PermissionDenied: error_codes.PERMISSION_DENIED,
        Http404: error_codes.RESOURCE_NOT_FOUND,
        Exception: error_codes.INTERNAL_SERVER_ERROR,
    }
)
_HTTP_ERROR_CODES: dict[int, APIError] = {
    error.status_code: error
    for error in (
        error_codes.BAD_REQUEST,
        error_codes.AUTHENTICATION_REQUIRED,
        error_codes.PERMISSION_DENIED,
        error_codes.RESOURCE_NOT_FOUND,
        error_codes.METHOD_NOT_ALLOWED,
        error_codes.VALIDATION_ERROR,
        error_codes.THROTTLED,
    )
}


@api.exception_handler(APIError)
def handle_api_error(request: HttpRequest, exc: APIError) -> HttpResponse:
    """Serialize a public error and preserve request-transaction rollback.

    Like DRF's set_rollback, only mark an active ATOMIC_REQUESTS transaction.
    Async operations keep their explicit transactions in synchronous services;
    those unwind before reaching this handler.
    """
    for connection in connections.all(initialized_only=True):
        if connection.settings_dict["ATOMIC_REQUESTS"] and connection.in_atomic_block:
            connection.set_rollback(True)
    data = {"code": exc.code, "detail": str(exc.message)}
    if exc.data is not None:
        data["data"] = exc.data
    return api.create_response(request, data, status=exc.status_code)


def handle_exception(request: HttpRequest, exc: Exception) -> HttpResponse:
    """Translate a domain/framework exception, then use the APIError handler.

    This only covers failures before a response begins. Once an event stream
    is underway, its status is already sent and errors remain AG-UI RUN_ERROR
    events instead.
    """
    if isinstance(exc, HttpError):
        error = _HTTP_ERROR_CODES.get(exc.status_code, error_codes.INTERNAL_SERVER_ERROR)
    else:
        # Match the nearest base class via MRO: a busy Runtime must stay a conflict even though
        # it is also an integration error.
        error = _API_ERROR_TRANSLATOR.lookup(exc) or error_codes.INTERNAL_SERVER_ERROR
    if error.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR:
        logger.error("API request failed (%s)", error.code, exc_info=exc)
    return handle_api_error(request, error.format())


for exception_type in (*_API_ERROR_TRANSLATOR.exception_types, HttpError):
    api.exception_handler(exception_type)(handle_exception)

api.exception_handler(ValidationError)(partial(handle_validation_error, api=api))
