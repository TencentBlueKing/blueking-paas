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

"""Unit tests for :mod:`app_spark_api.error_mappings`."""

from __future__ import annotations

import pytest
from blue_krill.web.std_error import APIError

from app_spark_api.agent.runtime.exceptions import (
    AgentProvisionError,
    AgentWorkspaceSavePendingError,
    ModelAccessConfigurationError,
)
from app_spark_api.error_mappings import (
    capture_safe_error,
    lookup_domain_error,
    safe_error_message,
    translate_domain_errors,
)
from app_spark_api.infras.forgejo.exceptions import ForgejoError
from app_spark_api.utils.api_errors.error_codes import error_codes

SECRET = "http://secret.internal:9000/token=abc"


def _code_of(error: APIError | None) -> str | None:
    return error.code if error is not None else None


class TestDomainErrorMappings:
    def test_authoritative_helpers_cover_domain_hierarchy(self):
        assert (
            _code_of(lookup_domain_error(ModelAccessConfigurationError(SECRET)))
            == error_codes.MODEL_ACCESS_CONFIGURATION_ERROR.code
        )
        assert (
            _code_of(lookup_domain_error(AgentWorkspaceSavePendingError(SECRET)))
            == error_codes.AGENT_WORKSPACE_SAVE_PENDING.code
        )
        assert _code_of(lookup_domain_error(AgentProvisionError(SECRET))) == error_codes.AGENT_UNAVAILABLE.code
        assert _code_of(lookup_domain_error(ForgejoError(SECRET))) == error_codes.REPO_SERVER_UNAVAILABLE.code

        assert safe_error_message(ForgejoError(SECRET), fallback="Fallback.") == str(
            error_codes.REPO_SERVER_UNAVAILABLE.message
        )
        assert safe_error_message(RuntimeError(SECRET), fallback="Fallback.") == "Fallback."

        with pytest.raises(APIError) as exc_info, translate_domain_errors():
            raise AgentWorkspaceSavePendingError(SECRET)
        assert exc_info.value.code == error_codes.AGENT_WORKSPACE_SAVE_PENDING.code

        with capture_safe_error(fallback="Fallback.") as captured:
            raise ModelAccessConfigurationError(SECRET)
        assert captured.failed is True
        assert captured.message == str(error_codes.MODEL_ACCESS_CONFIGURATION_ERROR.message)
