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
from collections.abc import Mapping
from typing import Any

from paasng.plat_mgt.infras.services.constants import PLAN_CONFIG_SENSITIVE_KEYS
from paasng.utils.masked_curlify import MASKED_CONTENT


def _is_sensitive_key(key_lower: str, key_path: str) -> bool:
    for pattern in PLAN_CONFIG_SENSITIVE_KEYS:
        if "." in pattern:
            if key_path == pattern or key_path.endswith(f".{pattern}"):
                return True
        elif pattern in key_lower:
            return True
    return False


def desensitize_audit_data(value: Any, *, parent_path: str = "") -> Any:
    """递归脱敏审计数据中的密码及 TLS 私钥字段，避免敏感凭证写入审计日志"""
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            key_lower = str(key).lower()
            key_path = f"{parent_path}.{key_lower}" if parent_path else key_lower
            if _is_sensitive_key(key_lower, key_path) and item not in (None, ""):
                result[key] = MASKED_CONTENT
            else:
                result[key] = desensitize_audit_data(item, parent_path=key_path)
        return result
    if isinstance(value, list):
        return [desensitize_audit_data(item, parent_path=parent_path) for item in value]
    if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            parsed = json.loads(value)
        except (ValueError, TypeError):
            return value
        if isinstance(parsed, (dict, list)):
            return desensitize_audit_data(parsed, parent_path=parent_path)
    return value
