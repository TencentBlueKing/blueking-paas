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

"""Unit tests for initial-run task dispatch and credential round-trip."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app_spark_api.agent.conversations.initial_run import tasks
from app_spark_api.agent.conversations.initial_run.constants import (
    INITIAL_RUN_START_FAILED_MESSAGE,
    InitialRunStatus,
)
from app_spark_api.agent.conversations.models import ConversationInitialRun
from app_spark_api.agent.runtime.entities import BkAidevModelAccess
from app_spark_api.infras.bk_access_token import UserCredential, UserCredentialType
from tests.agent.conversations.initial_run.helpers import PROMPT, TENANT, make_conversation

pytestmark = pytest.mark.django_db(transaction=True)


class TestTaskDispatch:
    async def test_bkaidev_token_and_default_model_round_trip_through_worker(self, settings, monkeypatch):
        settings.AGENT_MODEL_SOURCE = "bkaidev"
        settings.BK_API_URL_TMPL = "https://apigw.example.com/api/{api_name}"
        settings.BKAIDEV_APIGW_ENVIRONMENT = "prod"
        conversation = await make_conversation()
        credential = UserCredential(
            type=UserCredentialType.BK_TOKEN, value="cookie-val", username="alice", tenant_id="tenant-a"
        )
        enqueued: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

        class CrossProcessProvider:
            supports_cross_process_runtimes = True

        async def fake_resolve_model_access(cred):
            assert cred == credential
            return BkAidevModelAccess(
                base_url="https://apigw.example.com/api/bkaidev/prod/openapi/aidev/gateway/llm/v1",
                access_token="user-access-token",
                model_id="deepseek-v4",
                tenant_id="tenant-a",
            )

        monkeypatch.setattr(tasks, "get_agent_runtime_provider", CrossProcessProvider)
        monkeypatch.setattr(tasks, "resolve_model_access", fake_resolve_model_access)
        monkeypatch.setattr(
            tasks.start_initial_run_task,
            "apply_async",
            lambda *, args, kwargs: enqueued.append((args, kwargs)),
        )

        await tasks.start_initial_run(conversation, prompt=PROMPT, model_id="claude-sonnet", credential=credential)

        assert len(enqueued) == 1
        args, kwargs = enqueued[0]
        assert args == (str(conversation.id),)
        assert kwargs == {
            "access_token": "user-access-token",
            "tenant_id": "tenant-a",
            "default_model_id": "deepseek-v4",
        }

        # Verify worker reconstructs BkAidevModelAccess without needing a live HTTP credential.
        seen_access: list[Any] = []

        async def fake_execute(conv_id, *, model_access):
            assert conv_id == conversation.id
            seen_access.append(await model_access())

        monkeypatch.setattr(tasks, "execute_initial_run", fake_execute)

        await tasks.arun_initial_run(args[0], **kwargs)

        assert seen_access == [
            BkAidevModelAccess(
                base_url="https://apigw.example.com/api/bkaidev/prod/openapi/aidev/gateway/llm/v1",
                access_token="user-access-token",
                model_id="deepseek-v4",
                tenant_id="tenant-a",
            )
        ]

    async def test_start_initial_run_records_failure_when_cancelled_before_dispatch(self, monkeypatch):
        """Cancellation during token prep / enqueue must immediately mark initial_run failed instead of pending."""
        conversation = await make_conversation()
        await ConversationInitialRun.objects.acreate(conversation=conversation, prompt=PROMPT, tenant_id=TENANT)
        entered = asyncio.Event()

        async def hang_prep(_credential):
            entered.set()
            await asyncio.sleep(60)

        monkeypatch.setattr(tasks, "_prepare_bkaidev_task_args", hang_prep)

        dispatch_task = asyncio.create_task(tasks.start_initial_run(conversation, prompt=PROMPT))
        await entered.wait()
        dispatch_task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await dispatch_task

        record = await ConversationInitialRun.objects.aget(conversation=conversation)
        assert record.status == InitialRunStatus.FAILED
        assert record.error_msg == INITIAL_RUN_START_FAILED_MESSAGE
