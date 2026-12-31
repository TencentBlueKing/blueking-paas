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

"""Public API error codes. Names are stable identifiers for callers.

Raise ``error_codes.PROJECT_ID_TAKEN.f(project_id="demo")`` at an API boundary;
keep infrastructure exception messages out of public responses.
"""

from http import HTTPStatus

from blue_krill.web.std_error import ErrorCode
from django.utils.translation import gettext_lazy as _


class ErrorCodes:
    """The service's error vocabulary, backed by blue-krill descriptors."""

    # --- Framework-level failures -----------------------------------------------------------------
    # Raised by django-ninja or Django itself, not by this codebase, and matched in `api.py` by
    # status code rather than by name. Seeing one of these means the request was turned away
    # before any domain operation got to run, so none of them names a resource.
    BAD_REQUEST = ErrorCode(_("Invalid request."), status_code=HTTPStatus.BAD_REQUEST)
    AUTHENTICATION_REQUIRED = ErrorCode(_("Authentication is required."), status_code=HTTPStatus.UNAUTHORIZED)
    PERMISSION_DENIED = ErrorCode(_("Permission denied."), status_code=HTTPStatus.FORBIDDEN)
    RESOURCE_NOT_FOUND = ErrorCode(_("Resource not found."), status_code=HTTPStatus.NOT_FOUND)
    METHOD_NOT_ALLOWED = ErrorCode(_("Method not allowed."), status_code=HTTPStatus.METHOD_NOT_ALLOWED)
    VALIDATION_ERROR = ErrorCode(_("Request validation failed."), status_code=HTTPStatus.UNPROCESSABLE_ENTITY)
    THROTTLED = ErrorCode(_("Too many requests."), status_code=HTTPStatus.TOO_MANY_REQUESTS)
    INTERNAL_SERVER_ERROR = ErrorCode(
        _("An internal server error occurred."), status_code=HTTPStatus.INTERNAL_SERVER_ERROR
    )

    # --- Projects ---------------------------------------------------------------------------------
    PROJECT_ID_TAKEN = ErrorCode(_("Project id `{project_id}` is already taken."), status_code=HTTPStatus.CONFLICT)
    # 手动创建的项目没有自动命名任务；调用方只在用一句话创建之后轮询这个接口。
    PROJECT_INT_RENAMING_NOT_FOUND = ErrorCode(
        _("This project has no automatic naming task."), status_code=HTTPStatus.NOT_FOUND
    )
    # 失败前已完成的步骤不会回滚（会话已结束、部分资源可能已删除），所以只承诺可以重试。
    PROJECT_DELETE_FAILED = ErrorCode(
        _("Failed to delete {category}. Some resources may already be deleted; please retry the deletion."),
        status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
    )
    # A missing Project has no code of its own: `aget_project_or_404` already says it plainly, and
    # the endpoints nested under one only need the *inner* resource to be named. See RESOURCE_NOT_FOUND.

    # --- Conversations ----------------------------------------------------------------------------
    CONVERSATION_NOT_FOUND = ErrorCode(_("No such conversation."), status_code=HTTPStatus.NOT_FOUND)
    CONVERSATION_CLOSED = ErrorCode(_("This conversation has been closed."), status_code=HTTPStatus.CONFLICT)
    # The history cursor is opaque and only this service issues them, so a cursor it does not
    # recognize is the caller having made one up -- not a conversation that moved on.
    INVALID_HISTORY_CURSOR = ErrorCode(_("The history cursor is invalid."), status_code=HTTPStatus.BAD_REQUEST)
    # Two codes, because they ask different things of the client: a run that was never this
    # conversation's is a bug in the caller, one that has already ended is just late.
    RUN_NOT_FOUND = ErrorCode(_("This conversation has no such run."), status_code=HTTPStatus.NOT_FOUND)
    RUN_NOT_RUNNING = ErrorCode(_("This run is not in progress."), status_code=HTTPStatus.CONFLICT)
    PROMPT_NOT_PENDING = ErrorCode(_("This prompt is no longer pending."), status_code=HTTPStatus.CONFLICT)
    PROMPT_QUEUE_FULL = ErrorCode(_("The prompt queue is full."), status_code=HTTPStatus.CONFLICT)

    # --- Conversation attachments -----------------------------------------------------------------
    ATTACHMENT_NOT_FOUND = ErrorCode(_("No such attachment in this conversation."), status_code=HTTPStatus.NOT_FOUND)
    # An attachment rides with exactly one turn; sending it again would put the same file into
    # the context twice under two different user messages.
    ATTACHMENT_ALREADY_USED = ErrorCode(
        _("This attachment has already been sent with another message."), status_code=HTTPStatus.CONFLICT
    )
    # 文案里的 5 MB 与 attachments.MAX_ATTACHMENT_SIZE 对应，改一边要同步改另一边。
    ATTACHMENT_TOO_LARGE = ErrorCode(
        _("The file is too large. Please upload one under 5 MB."), status_code=HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    )
    ATTACHMENT_STORAGE_UNAVAILABLE = ErrorCode(
        _("Attachment storage is unavailable. Please retry later."), status_code=HTTPStatus.SERVICE_UNAVAILABLE
    )
    # Refused rather than sent without the images: the user would get an answer that ignores what
    # they showed it, with nothing saying why.
    MODEL_IMAGE_INPUT_UNSUPPORTED = ErrorCode(
        _("The selected model cannot read images. Please choose a multimodal model."),
        status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
    )

    # --- Conversation state write-back ------------------------------------------------------------
    # The Agent Runtime's replication path. The split that matters: `INVALID_` is the Runtime
    # pushing something this service refuses to store, which it can fix by re-sending; the other
    # two are this side being unable to hold or read the archive, which it cannot.
    INVALID_CONVERSATION_STATE = ErrorCode(
        _("The conversation state is invalid."), status_code=HTTPStatus.UNPROCESSABLE_ENTITY
    )
    CONVERSATION_STATE_UNAVAILABLE = ErrorCode(
        _("The saved conversation state is unavailable."),
        status_code=HTTPStatus.INTERNAL_SERVER_ERROR,
    )
    STORAGE_CONFIGURATION_ERROR = ErrorCode(
        _("Storage is not configured correctly. Please contact an administrator."),
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
    )
    INVALID_JSON_BODY = ErrorCode(_("Invalid JSON body."), status_code=HTTPStatus.UNPROCESSABLE_ENTITY)
    JSON_OBJECT_REQUIRED = ErrorCode(_("Expected a JSON object."), status_code=HTTPStatus.UNPROCESSABLE_ENTITY)

    # --- Git repository ---------------------------------------------------------------------------
    GIT_REPOSITORY_NOT_FOUND = ErrorCode(_("This project has no Git repository."), status_code=HTTPStatus.NOT_FOUND)
    GIT_REPOSITORY_NOT_READY = ErrorCode(
        _("This project's Git repository is not ready."), status_code=HTTPStatus.CONFLICT
    )
    REPO_SERVER_CONFIGURATION_ERROR = ErrorCode(
        _("Git repository service is not configured correctly. Please contact an administrator."),
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
    )
    REPO_SERVER_UNAVAILABLE = ErrorCode(
        _("Git repository service is unavailable. Please retry later."),
        status_code=HTTPStatus.BAD_GATEWAY,
    )

    # --- Publication to the developer center ------------------------------------------------------
    # 同一项目同时只能有一个发布任务；等它结束再发起，原任务不受影响。
    PUBLICATION_TASK_IN_PROGRESS = ErrorCode(
        _("A publish task is already running for this project."),
        status_code=HTTPStatus.CONFLICT,
    )
    PUBLICATION_APP_NAME_INVALID = ErrorCode(
        _("Application name may contain only Chinese characters, letters, digits, hyphens and underscores."),
        status_code=HTTPStatus.BAD_REQUEST,
    )
    # 应用名称在开发者中心租户内唯一，换一个名称再发布即可；没有建任务，也不留失败记录。
    PUBLICATION_APP_NAME_CONFLICT = ErrorCode(
        _("Application name `{name}` is already used by another application in the developer center."),
        status_code=HTTPStatus.CONFLICT,
    )
    PUBLICATION_NO_VERSION = ErrorCode(
        _("This project has no version to publish yet."),
        status_code=HTTPStatus.BAD_REQUEST,
    )
    PUBLICATION_VERSION_NOT_FOUND = ErrorCode(
        _("Version `{version_id}` does not belong to this project or cannot be published."),
        status_code=HTTPStatus.BAD_REQUEST,
    )
    PUBLICATION_VERSION_ALREADY_ONLINE = ErrorCode(
        _("This version is already online."),
        status_code=HTTPStatus.CONFLICT,
    )
    # 下面四个都是创建开发者中心应用失败：任务已记为失败，detail 是给用户看的原因，按该由谁处理分开。
    # 开发者中心按业务规则拒绝了（如应用 ID 已被占用），用户看了原因自己能处理。
    PUBLICATION_SUBMIT_FAILED = ErrorCode(_("{reason}"), status_code=HTTPStatus.BAD_REQUEST)
    # 开发者中心连不上、返回 5xx 或限流，稍后重试。
    PUBLICATION_BKPAAS_UNAVAILABLE = ErrorCode(_("{reason}"), status_code=HTTPStatus.BAD_GATEWAY)
    # 本服务没配好对接或没获得开发者中心授权，要管理员处理。
    PUBLICATION_BKPAAS_MISCONFIGURED = ErrorCode(_("{reason}"), status_code=HTTPStatus.SERVICE_UNAVAILABLE)
    # 本服务自己出错（如应用建好了却没记下来）。
    PUBLICATION_INTERNAL_ERROR = ErrorCode(_("{reason}"), status_code=HTTPStatus.INTERNAL_SERVER_ERROR)
    # 只能中断进行中的发布；没有任务或正在下架时没什么可中断的。
    PUBLICATION_NOT_INTERRUPTIBLE = ErrorCode(
        _("There is no running deployment to interrupt."),
        status_code=HTTPStatus.BAD_REQUEST,
    )
    # 现在中断不了但发布还在继续（已请求过中断、部署正在提交、开发者中心暂不接受），detail 说明原因，稍后再试。
    PUBLICATION_INTERRUPT_CONFLICT = ErrorCode(_("{reason}"), status_code=HTTPStatus.CONFLICT)
    # 没有线上版本（未发布或已下架），没什么可下架的。
    PUBLICATION_NOT_ONLINE = ErrorCode(
        _("This project has no version online to unpublish."),
        status_code=HTTPStatus.BAD_REQUEST,
    )

    # --- Project add-on services -------------------------------------------------------------------
    ADDON_NOT_PROVISIONED = ErrorCode(
        _("This project has no provisioned preview instance for this add-on."),
        status_code=HTTPStatus.NOT_FOUND,
    )
    ADDON_NOT_CONFIGURED = ErrorCode(
        _("This add-on service is not available in this deployment. Please contact an administrator."),
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
    )
    ADDON_UNAVAILABLE = ErrorCode(
        _("This add-on service is temporarily unavailable. Please retry later."),
        status_code=HTTPStatus.BAD_GATEWAY,
    )

    # --- Agent Runtime ----------------------------------------------------------------------------
    AGENT_BUSY = ErrorCode(
        _("The Agent Runtime is already executing a run for this conversation."),
        status_code=HTTPStatus.CONFLICT,
    )
    AGENT_WORKSPACE_BUSY = ErrorCode(
        _("Another conversation already has a running Agent on this project."),
        status_code=HTTPStatus.CONFLICT,
    )
    # Says which layer refused and why, because "busy" would send the reader looking for a
    # run that is not there. The Agent's own escape hatch is not offered here yet: exposing
    # "continue without saving this turn" is a product decision, not an error-handling one.
    AGENT_WORKSPACE_SAVE_PENDING = ErrorCode(
        _("The previous turn's files have not been saved to this project's repository yet."),
        status_code=HTTPStatus.CONFLICT,
    )
    ASK_USER_CONFLICT = ErrorCode(
        _("There are no matching pending questions to answer."),
        status_code=HTTPStatus.CONFLICT,
    )
    ASK_USER_RESPONSE_INVALID = ErrorCode(
        _("The submitted answers do not match the pending questions."),
        status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
    )
    AGENT_UNAVAILABLE = ErrorCode(_("The Agent Runtime is unavailable."), status_code=HTTPStatus.BAD_GATEWAY)

    # --- Model access -----------------------------------------------------------------------------
    # Three failures with three different people to fix them: an operator for the settings, the
    # user for their login, and nobody in particular for a token service that is down.
    MODEL_ACCESS_CONFIGURATION_ERROR = ErrorCode(
        _("Model access is not configured correctly. Please contact an administrator."),
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
    )
    # 401 rather than 400: the session still says who the user is, but the BlueKing login the
    # token is exchanged with is gone, and logging in again is what brings it back.
    MODEL_CREDENTIAL_MISSING = ErrorCode(
        _("Your BlueKing login is unavailable. Please log in again."),
        status_code=HTTPStatus.UNAUTHORIZED,
    )
    MODEL_ACCESS_TOKEN_UNAVAILABLE = ErrorCode(
        _("Could not obtain an access token for the model. Please retry later."),
        status_code=HTTPStatus.BAD_GATEWAY,
    )
    # An error rather than an empty list: an empty list reads as "this deployment has no models",
    # which turns a network failure into what looks like a configuration problem.
    MODEL_CATALOG_UNAVAILABLE = ErrorCode(
        _("The model list is unavailable. Please retry later."),
        status_code=HTTPStatus.BAD_GATEWAY,
    )
    # Refused rather than quietly swapped for the default model: a user who believes they are
    # talking to one model while another answers cannot make sense of the replies.
    MODEL_NOT_AVAILABLE = ErrorCode(
        _("The selected model is not available. Please choose another one."),
        status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
    )

    # --- Workspace application preview --------------------------------------------------------------
    # Two separate failures, because only the first one is the user's to fix. No Runtime means
    # nothing is serving this conversation yet, which a turn of conversation resolves; an
    # unreachable application means the Runtime is up but what the model wrote is not answering.
    PREVIEW_RUNTIME_NOT_RUNNING = ErrorCode(
        _("This conversation has no running Agent Runtime, so its application cannot be opened."),
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
    )
    PREVIEW_APP_UNREACHABLE = ErrorCode(
        _("This conversation's application is not answering."),
        status_code=HTTPStatus.BAD_GATEWAY,
    )
    # 端口被不是 Runtime 拉起的进程占着。不杀它：那可能正是模型自己用 shell 起的应用，预览照样能看。
    PREVIEW_PORT_TAKEN = ErrorCode(
        _("Another process already holds this conversation's application port."),
        status_code=HTTPStatus.CONFLICT,
    )


error_codes = ErrorCodes()
