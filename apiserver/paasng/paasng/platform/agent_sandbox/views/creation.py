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

"""用户态与应用态 (系统 API) 创建沙箱接口的共享编排

参数组装与异常 -> 错误码映射由两个入口 (用户态 `views.api`, 应用态 `views.sys_api`) 共用;
入口只保留各自不同的部分: 鉴权 / 应用获取方式 / creator 取值.
"""

import logging
from typing import Any

from django.http import HttpRequest

from paasng.platform.agent_sandbox.exceptions import (
    SandboxActiveCountLimitExceeded,
    SandboxAlreadyExists,
    SandboxCreateError,
    SandboxError,
    SandboxImageValidateError,
    SandboxResourceLimitExceeded,
    VolumeNotFound,
    VolumeNotMountable,
)
from paasng.platform.agent_sandbox.models import Sandbox
from paasng.platform.agent_sandbox.sandbox import create_sandbox
from paasng.platform.agent_sandbox.utils import public_detail
from paasng.utils.error_codes import error_codes

logger = logging.getLogger(__name__)


def assemble_create_sandbox_params(data: dict[str, Any]) -> dict[str, Any]:
    """把创建接口的请求参数组装成 `create_sandbox` 的关键字参数.

    :param data: `SandboxCreateInputSLZ.validated_data`
    """
    return {
        "name": data.get("name"),
        "env_vars": data.get("env_vars"),
        "snapshot": data.get("snapshot"),
        "snapshot_entrypoint": data.get("snapshot_entrypoint"),
        "workspace": data.get("workspace"),
        "ttl_seconds": data.get("ttl_seconds"),
        "idle_timeout_seconds": data.get("idle_timeout_seconds"),
        "volume_mounts": data.get("volume_mounts"),
        "workload_type": data.get("workload_type"),
        "cpu": data["cpu"],
        "memory": data["memory"],
    }


def create_sandbox_or_raise(
    request: HttpRequest,
    *,
    application,
    creator: str | None = None,
    **create_kwargs: Any,
) -> Sandbox:
    """调用底层创建并做异常 -> 错误码映射, 用户态与应用态创建接口共用.

    :param request: 当前请求, 异常冒泡时用于记录调用方标识
    :param application: 目标应用, 由入口先通过各自的鉴权逻辑获取
    :param creator: 用户态创建者的 user.pk, 应用态不传 (为空)
    :param create_kwargs: 其余创建参数, 由 `assemble_create_sandbox_params` 组装, 原样转发给 `create_sandbox`
    :return: 创建完成的 Sandbox 对象
    """
    try:
        return create_sandbox(application=application, creator=creator, **create_kwargs)
    except SandboxAlreadyExists:
        raise error_codes.AGENT_SANDBOX_ALREADY_EXISTS
    except SandboxActiveCountLimitExceeded as e:
        raise error_codes.AGENT_SANDBOX_ACTIVE_COUNT_LIMIT_EXCEEDED.f(limit=e.limit)
    except SandboxResourceLimitExceeded as e:
        raise error_codes.AGENT_SANDBOX_RESOURCE_LIMIT_EXCEEDED.f(cpu=e.max_cpu, memory=e.max_memory)
    except SandboxImageValidateError as e:
        logger.exception("Failed to validate snapshot image")
        # 仅透出安全的 detail (str(e) 会带出仓库地址等内部信息)
        raise error_codes.AGENT_SANDBOX_IMAGE_VALIDATE_FAILED.f(public_detail(e))
    except (VolumeNotFound, VolumeNotMountable):
        # 未授权与不存在返回同一错误码，避免用 volume_id 探测其他应用的 Volume
        raise error_codes.AGENT_SANDBOX_VOLUME_NOT_FOUND
    except SandboxCreateError as e:
        raise error_codes.AGENT_SANDBOX_CREATE_FAILED.set_data({"logs": e.logs})
    except SandboxError:
        logger.exception("Failed to create agent sandbox, caller: %s", _caller_desc(request))
        raise error_codes.AGENT_SANDBOX_CREATE_FAILED


def _caller_desc(request: HttpRequest) -> str:
    """构造日志用调用方描述, 用户态为 user.pk, 应用态为 sysapi client 名"""
    user = getattr(request, "user", None)
    if user is not None and getattr(user, "is_authenticated", False):
        return str(user.pk)
    client = getattr(request, "sysapi_client", None)
    return client.name if client else ""
