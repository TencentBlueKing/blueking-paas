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

import json

from paasng.plat_mgt.infras.services.desensitize import desensitize_audit_data
from paasng.utils.masked_curlify import MASKED_CONTENT


class TestDesensitizeAuditData:
    """增强服务方案审计数据脱敏"""

    def test_handles_json_string_and_empty_password(self):
        """远程服务 create_plan 将 config 序列化为 JSON 字符串时也应正确脱敏，不限定 config 字段，空密码保持原值"""
        raw = {
            "name": "remote-plan",
            "properties": {"password": "prop-secret"},
            "config": json.dumps(
                {
                    "host": "10.0.0.2",
                    "password": "remote-secret",
                    "tls": {"key": ""},
                    "other": {"key": "non-sensitive-key"},
                    "my_tls": {"key": "not-tls-key"},
                }
            ),
        }
        masked = desensitize_audit_data(raw)
        assert masked["properties"] == {"password": MASKED_CONTENT}
        assert masked["config"] == {
            "host": "10.0.0.2",
            "password": MASKED_CONTENT,
            "tls": {"key": ""},
            "other": {"key": "non-sensitive-key"},
            "my_tls": {"key": "not-tls-key"},
        }
