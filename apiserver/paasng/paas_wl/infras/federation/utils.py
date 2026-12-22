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

"""联邦集群模块复用的基础工具函数（K8s 对象转换、时间解析、BCS ID 提取与 DNS 名称规范化）"""

import hashlib
import re
from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.parse import urlparse

from django.utils.dateparse import parse_datetime

K8S_NAME_MAX_LENGTH = 63
_HASH_LEN = 8
_DNS_INVALID_RE = re.compile(r"[^a-z0-9-]+")
_BCS_CLUSTER_ID_RE = re.compile(r"^BCS-[A-Z0-9]+-[A-Z0-9-]+$", re.IGNORECASE)


def to_k8s_dict(obj: Any) -> dict[str, Any]:
    """将 dict 或 kubernetes dynamic client 的 ResourceInstance 统一转为 dict"""
    if isinstance(obj, Mapping):
        return dict(obj)
    return obj.to_dict() if hasattr(obj, "to_dict") else {}


def parse_rfc3339_utc(raw: Any) -> datetime | None:
    """解析 K8s status 中的 RFC3339 时间戳为 UTC datetime，非法输入返回 None"""
    if not isinstance(raw, str) or not raw.strip():
        return None
    dt = parse_datetime(raw.strip())
    if dt is None:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def extract_bcs_cluster_id(apiserver_url: str, cluster_name: str = "") -> str:
    """从 apiserverURL（如 .../clusters/BCS-K8S-10001/）或集群名提取规范化 BCS Cluster ID"""
    if apiserver_url:
        segments = [seg for seg in urlparse(apiserver_url).path.split("/") if seg]
        for idx, seg in enumerate(segments):
            if seg.lower() == "clusters" and idx + 1 < len(segments):
                return segments[idx + 1].upper()
    if _BCS_CLUSTER_ID_RE.match(cluster_name):
        return cluster_name.upper()
    return ""


def normalize_k8s_dns_label(raw: str) -> str:
    """规范化为合法且确定性的 DNS-1123 名称（<= 63 字符，_ 转 0us0 防碰撞）

    未复用 paas_wl.utils.basic.digest_if_length_exceeded：该函数超长时会丢失可读前缀，不利于排障。
    """
    cleaned = _DNS_INVALID_RE.sub("-", raw.strip().lower().replace("_", "0us0"))
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-")
    if not cleaned:
        raise ValueError("resource identifier must not be empty")
    if len(cleaned) <= K8S_NAME_MAX_LENGTH:
        return cleaned
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:_HASH_LEN]  # noqa: S324
    prefix = cleaned[: K8S_NAME_MAX_LENGTH - _HASH_LEN - 1].rstrip("-")
    return f"{prefix}-{digest}"
