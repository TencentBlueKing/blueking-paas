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

"""Client for the bkaidev LLM gateway, the one a bkaidev-sourced Runtime calls its model through."""

from app_spark_api.infras.bkaidev.client import (
    BK_TENANT_ID_HEADER,
    BKAPI_AUTHORIZATION_HEADER,
    BkAidevGatewayClient,
    build_authorization_headers,
)
from app_spark_api.infras.bkaidev.entities import GatewayModel, GatewayModelProperty
from app_spark_api.infras.bkaidev.exceptions import BkAidevGatewayError

__all__ = [
    "BKAPI_AUTHORIZATION_HEADER",
    "BK_TENANT_ID_HEADER",
    "BkAidevGatewayClient",
    "BkAidevGatewayError",
    "GatewayModel",
    "GatewayModelProperty",
    "build_authorization_headers",
]
