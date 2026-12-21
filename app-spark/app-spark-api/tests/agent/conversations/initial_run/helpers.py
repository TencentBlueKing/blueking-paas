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

"""Shared factories and constants for background initial-run unit tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app_spark_api.agent.conversations import services
from app_spark_api.core.projects.models import Project

if TYPE_CHECKING:
    from app_spark_api.agent.conversations.models import Conversation

TENANT = "default"
OWNER = "spark-owner"
PROMPT = "做一个番茄钟小工具"


async def make_conversation(*, project_id: str = "p-initialrun") -> Conversation:
    """Create a Project and its first Conversation for initial-run tests."""
    project = await Project.objects.acreate(
        id=project_id,
        name=project_id,
        creator=OWNER,
        owner=OWNER,
        tenant_id=TENANT,
        initial_prompt=PROMPT,
    )
    return await services.create_conversation(project, owner=OWNER)
