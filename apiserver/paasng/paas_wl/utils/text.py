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

import base64
import hashlib
import re

# URL path variables
PVAR_REGION = "(?P<region>[a-z0-9_-]{1,32})"
PVAR_NAME = "(?P<name>[a-z0-9_-]{1,64})"
PVAR_CLUSTER_NAME = "(?P<name>[a-z0-9_-]{1,64})"

# This pattern is widely used by kubernetes
DNS_SAFE_PATTERN = r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$"
K8S_NAME_MAX_LENGTH = 63
_K8S_DNS_HASH_LEN = 8
_K8S_DNS_INVALID_RE = re.compile(r"[^a-z0-9-]+")


def normalize_k8s_dns_label(raw: str) -> str:
    """规范化为合法且确定性的 DNS-1123 名称（<= 63 字符，_ 转 0us0 防碰撞）

    未复用 paas_wl.utils.basic.digest_if_length_exceeded：该函数超长时会丢失可读前缀，不利于排障。
    """
    cleaned = _K8S_DNS_INVALID_RE.sub("-", raw.strip().lower().replace("_", "0us0"))
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-")
    if not cleaned:
        raise ValueError("resource identifier must not be empty")
    if len(cleaned) <= K8S_NAME_MAX_LENGTH:
        return cleaned
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:_K8S_DNS_HASH_LEN]  # noqa: S324
    prefix = cleaned[: K8S_NAME_MAX_LENGTH - _K8S_DNS_HASH_LEN - 1].rstrip("-")
    return f"{prefix}-{digest}"


def b64encode(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def b64decode(text: str) -> str:
    return base64.b64decode(text.encode()).decode()
