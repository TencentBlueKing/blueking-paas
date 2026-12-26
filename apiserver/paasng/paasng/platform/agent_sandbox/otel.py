# -*- coding: utf-8 -*-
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

"""从应用已开通的蓝鲸 APM 增强服务解析沙箱要内置的 OTEL 环境变量。"""

import logging

from django.core.exceptions import ObjectDoesNotExist

from paasng.accessories.servicehub.exceptions import ServiceObjNotFound
from paasng.accessories.servicehub.manager import mixed_service_mgr
from paasng.accessories.servicehub.sharing import ServiceSharingManager
from paasng.platform.agent_sandbox.constants import OTEL_ADDON_SERVICE_NAME
from paasng.platform.applications.models import Application
from paasng.platform.engine.constants import AppEnvName
from paasng.platform.modules.models import Module

logger = logging.getLogger(__name__)


def resolve_otel_env_vars(application: Application) -> dict[str, str]:
    """Return OTEL env vars when the application has the BlueKing APM addon enabled.

    Looks up the default module's provisioned production APM instance. Staging
    credentials are ignored. Shared APM bindings are included, matching how addon
    env vars are injected into application processes.

    Lookup failures are swallowed so sandbox creation is not blocked by APM.

    :param application: The application that the sandbox belongs to.
    :returns: Prefixed env vars such as ``OTEL_TRACE``, or an empty dict when APM
        is not enabled, not provisioned, or credentials are disabled.
    """
    try:
        return _resolve_otel_env_vars(application)
    except Exception:  # noqa: BLE001
        logger.warning("failed to resolve APM env vars for application %s", application.code, exc_info=True)
        return {}


def _resolve_otel_env_vars(application: Application) -> dict[str, str]:
    try:
        service = mixed_service_mgr.find_by_name(OTEL_ADDON_SERVICE_NAME)
    except ServiceObjNotFound:
        return {}

    try:
        module = application.get_default_module()
    except Module.DoesNotExist:
        return {}

    try:
        env = module.get_envs(AppEnvName.PROD.value)
    except ObjectDoesNotExist:
        return {}

    shared_info = ServiceSharingManager(module).get_shared_info(service)
    if shared_info is not None:
        env = shared_info.ref_module.get_envs(env.environment)

    env_vars = mixed_service_mgr.get_env_vars(env.engine_app, service=service, filter_enabled=True)
    return {key: _stringify_env_value(value) for key, value in env_vars.items()}


def _stringify_env_value(value: object) -> str:
    """Convert addon credential values into sandbox env strings.

    Kubernetes env values must be strings. Booleans use JSON spelling (``true`` /
    ``false``) to match the APM credential payload shown in the developer center.
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)
