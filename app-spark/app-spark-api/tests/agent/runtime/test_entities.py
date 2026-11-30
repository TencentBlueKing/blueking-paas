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

"""Configuration that cannot be trusted, and responses that cannot be believed."""

from __future__ import annotations

import pytest

from app_spark_api.agent.runtime.entities import (
    AskUserOption,
    AskUserQuestion,
    DirectModelAccess,
    EventPage,
    PendingQuestion,
    RuntimeHealth,
    structure_bkaidev_model_config,
    structure_direct_model_config,
    structure_e2b_config,
    structure_local_process_config,
)
from app_spark_api.agent.runtime.exceptions import (
    AgentConfigurationError,
    AgentUnavailableError,
    ModelAccessConfigurationError,
)

MINIMAL_CONFIG = {
    "agent_project_dir": "/srv/app-spark/agent",
    "workspace_root": "/var/lib/app-spark/workspaces",
    "state_root": "/var/lib/app-spark/agent-state",
}

HEALTHY_PAYLOAD = {
    "status": "ok",
    "model": "fake:write-file",
    "conversation_id": "3f2b",
    "context_version": 2,
    "log_seq": 8,
    "ui_event_seq": 18,
    "running": False,
    "replication_pending": False,
    "dev_server_status": "ready",
    "run_id": None,
    "model_ready": True,
}


def test_a_minimal_configuration_gets_workable_defaults():
    config = structure_local_process_config(MINIMAL_CONFIG)

    assert config.agent_project_dir == "/srv/app-spark/agent"
    assert config.extra_env == {}
    assert config.startup_timeout_seconds > 0


def test_every_setting_can_be_given():
    config = structure_local_process_config(
        {
            **MINIMAL_CONFIG,
            "startup_timeout_seconds": 5.0,
            "extra_env": {"APP_SPARK_AGENT_FAKE_DELAY_SECONDS": "1"},
        }
    )

    assert config.startup_timeout_seconds == 5.0
    assert config.extra_env == {"APP_SPARK_AGENT_FAKE_DELAY_SECONDS": "1"}


@pytest.mark.parametrize(
    ("raw_config", "reason"),
    [
        pytest.param(
            {k: v for k, v in MINIMAL_CONFIG.items() if k != "state_root"},
            "state_root",
            id="a-missing-field",
        ),
        pytest.param(
            {**MINIMAL_CONFIG, "workspace_root": ""},
            "workspace_root",
            id="an-empty-path",
        ),
        pytest.param(
            {**MINIMAL_CONFIG, "startup_timeout_seconds": "soon"},
            "startup_timeout_seconds",
            id="an-unparseable-number",
        ),
        # A typo in a settings file is otherwise silently ignored, and the operator is left
        # wondering why the value they wrote had no effect.
        pytest.param(
            {**MINIMAL_CONFIG, "workspce_root": "/tmp"},
            "workspce_root",
            id="a-misspelled-key",
        ),
        pytest.param("just a string", "LocalProcessConfig", id="not-a-mapping"),
        # The model moved to the model source settings; still accepting it here would leave two
        # places that disagree about which key a Runtime gets.
        pytest.param({**MINIMAL_CONFIG, "model_api_key": "a-key"}, "model_api_key", id="a-model-key"),
        # extra_env is a door into the Runtime's environment, and the Runtime hands most of that
        # environment to the application the model writes.
        pytest.param(
            {**MINIMAL_CONFIG, "extra_env": {"APP_SPARK_API_SECRET_KEY": "platform-secret"}},
            "APP_SPARK_API_SECRET_KEY",
            id="a-variable-that-is-not-the-agents",
        ),
        pytest.param(
            {**MINIMAL_CONFIG, "extra_env": {"APP_SPARK_AGENT_MODEL_API_KEY": "shared-key"}},
            "APP_SPARK_AGENT_MODEL_API_KEY",
            id="a-model-variable",
        ),
    ],
)
def test_an_unusable_configuration_is_refused_by_name(raw_config, reason):
    with pytest.raises(AgentConfigurationError) as exc_info:
        structure_local_process_config(raw_config)

    assert reason in str(exc_info.value)


MINIMAL_E2B_CONFIG = {
    "api_key": "e2b-key",
    "api_url": "https://e2b.example",
    "callback_base_url": "https://app-spark.example",
    "template": "app-spark-agent",
}


@pytest.mark.parametrize(
    ("raw_config", "reason"),
    [
        # A sandbox has no loopback route back to this service, so there is no default to fall
        # back on the way the local provider has one.
        pytest.param(
            {k: v for k, v in MINIMAL_E2B_CONFIG.items() if k != "callback_base_url"},
            "callback_base_url",
            id="no-callback-address",
        ),
        # No default: a template without the Agent would create sandboxes and only time out
        # starting it, so a missing name has to be refused before any sandbox exists.
        pytest.param(
            {k: v for k, v in MINIMAL_E2B_CONFIG.items() if k != "template"},
            "template",
            id="no-template",
        ),
        pytest.param({**MINIMAL_E2B_CONFIG, "agent_user": ""}, "agent_user", id="empty-agent-user"),
        pytest.param(
            {**MINIMAL_E2B_CONFIG, "workspace_dir": "/data", "state_dir": "/data/state"},
            "state_dir",
            id="state-inside-the-workspace",
        ),
        pytest.param(
            {**MINIMAL_E2B_CONFIG, "workspace_dir": "/data/state/ws", "state_dir": "/data/state"},
            "state_dir",
            id="workspace-inside-the-state",
        ),
        # Compared literally, this would pass as a sibling of the workspace.
        pytest.param(
            {**MINIMAL_E2B_CONFIG, "workspace_dir": "/data/workspace", "state_dir": "/data/x/../workspace/state"},
            "state_dir",
            id="state-inside-the-workspace-through-dot-dot",
        ),
        pytest.param({**MINIMAL_E2B_CONFIG, "workspace_dir": "data/workspace"}, "workspace_dir", id="relative-ws"),
        pytest.param({**MINIMAL_E2B_CONFIG, "state_dir": "state"}, "state_dir", id="relative-state"),
        # 0 would mean the sandbox is never reclaimed for idleness, and the Agent never exits on its own.
        pytest.param({**MINIMAL_E2B_CONFIG, "idle_timeout_seconds": 0}, "idle_timeout_seconds", id="no-idle-timeout"),
        pytest.param(
            {**MINIMAL_E2B_CONFIG, "max_lifetime_seconds": 0}, "max_lifetime_seconds", id="no-maximum-lifetime"
        ),
        # Replaced by idle_timeout_seconds: a fixed lifetime from creation is what cut long conversations off.
        pytest.param({**MINIMAL_E2B_CONFIG, "timeout_seconds": 3600}, "timeout_seconds", id="retired-timeout"),
    ],
)
def test_an_unusable_e2b_configuration_is_refused_by_name(raw_config, reason):
    with pytest.raises(AgentConfigurationError) as exc_info:
        structure_e2b_config(raw_config)

    assert reason in str(exc_info.value)


def test_the_idle_timeout_is_the_sandbox_deadline():
    """空闲 30 分钟后回收，沙箱存活期就是这个秒数，最长活 24 小时。"""
    config = structure_e2b_config(MINIMAL_E2B_CONFIG)

    assert (config.idle_timeout_seconds, config.max_lifetime_seconds) == (1800, 86400)


def test_an_unset_available_list_offers_every_model():
    config = structure_bkaidev_model_config({})

    assert config.available_models == []


def test_an_available_list_including_the_default_model_is_accepted():
    config = structure_bkaidev_model_config(
        {"default_model_id": "hy3", "available_models": ["deepseek-v4-flash", "hy3"]}
    )

    assert config.available_models == ["deepseek-v4-flash", "hy3"]


def test_an_available_list_leaving_out_the_default_model_is_accepted():
    """默认模型不在列表里时顺延到列表第一个，网关的模型会变，启动时判断不了。"""
    config = structure_bkaidev_model_config(
        {"default_model_id": "deepseek-v4-flash", "available_models": ["hy4-*", "hy3"]}
    )

    assert config.available_models == ["hy4-*", "hy3"]


@pytest.mark.parametrize(
    ("raw_config", "reasons"),
    [
        pytest.param(
            {"default_model_id": "hy3", "available_models": ["hy3", "kimi-26", "hy3"]},
            ["hy3", "more than once"],
            id="a-duplicated-entry",
        ),
        pytest.param(
            {"default_model_id": "hy3", "available_models": ["hy3", ""]},
            ["available_models"],
            id="an-empty-entry",
        ),
        # 字符串不能被拆成单个字符再去比对，要直接说明类型不对。
        pytest.param(
            {"default_model_id": "hy3", "available_models": "hy3"},
            ["available_models", "Expected list, got str"],
            id="not-a-list",
        ),
    ],
)
def test_an_unusable_available_list_is_refused_by_name(raw_config, reasons):
    with pytest.raises(ModelAccessConfigurationError) as exc_info:
        structure_bkaidev_model_config(raw_config)

    for reason in reasons:
        assert reason in str(exc_info.value)


def test_the_direct_display_fields_never_reach_a_runtime():
    config = structure_direct_model_config(
        {"model": "deepseek:deepseek-v4-flash", "api_key": "vendor-key", "name": "DeepSeek V4 Flash"}
    )

    assert config.name == "DeepSeek V4 Flash"
    assert config.to_access() == DirectModelAccess(model="deepseek:deepseek-v4-flash", api_key="vendor-key")


def test_a_misspelled_direct_display_field_is_refused_by_name():
    with pytest.raises(ModelAccessConfigurationError, match="nmae"):
        structure_direct_model_config({"model": "deepseek:deepseek-v4-flash", "nmae": "DeepSeek"})


def test_a_health_snapshot_is_read_from_the_runtimes_own_words():
    health = RuntimeHealth.from_payload(HEALTHY_PAYLOAD)

    assert health.model == "fake:write-file"
    assert health.conversation_id == "3f2b"
    assert health.context_version == 2
    assert health.running is False


def test_the_application_status_is_forwarded_as_the_runtime_worded_it():
    """本服务对这些名字没有意见，原样转发。换一个它不认识的词也必须照样过。"""
    health = RuntimeHealth.from_payload({**HEALTHY_PAYLOAD, "dev_server_status": "starting"})

    assert health.dev_server_status == "starting"


def test_a_runtime_that_reports_no_application_status_is_not_given_one():
    """null 就是没有状态，不能折成 not_started 那几档里的任何一个。"""
    health = RuntimeHealth.from_payload({**HEALTHY_PAYLOAD, "dev_server_status": None})

    assert health.dev_server_status is None


def test_a_runtime_that_has_never_run_has_no_conversation_yet():
    health = RuntimeHealth.from_payload({**HEALTHY_PAYLOAD, "conversation_id": None})

    assert health.conversation_id is None


def test_pending_questions_are_structured_and_ignore_extra_keys():
    health = RuntimeHealth.from_payload(
        {
            **HEALTHY_PAYLOAD,
            "pending_questions": [
                {
                    "tool_call_id": "tc-1",
                    "extra_call_field": True,
                    "questions": [
                        {
                            "header": "Database",
                            "question": "Which database?",
                            "options": [
                                {"label": "SQLite", "extra_opt_field": 1},
                                {"label": "PostgreSQL", "description": "Production ready"},
                            ],
                            "multi_select": True,
                            "extra_question_field": "ignored",
                        }
                    ],
                }
            ],
        }
    )

    assert health.pending_questions == (
        PendingQuestion(
            tool_call_id="tc-1",
            questions=(
                AskUserQuestion(
                    header="Database",
                    question="Which database?",
                    options=(
                        AskUserOption(label="SQLite", description=""),
                        AskUserOption(label="PostgreSQL", description="Production ready"),
                    ),
                    multi_select=True,
                ),
            ),
        ),
    )


@pytest.mark.parametrize(
    "pending_questions",
    [
        pytest.param("not-a-list", id="pending-questions-str"),
        pytest.param({}, id="pending-questions-dict"),
        pytest.param([{"tool_call_id": "tc-1"}], id="missing-questions"),
        pytest.param(
            [
                {
                    "tool_call_id": "tc-1",
                    "questions": [{"header": "H", "question": "Q", "options": {}}],
                }
            ],
            id="options-dict",
        ),
        pytest.param(
            [
                {
                    "tool_call_id": "tc-1",
                    "questions": [
                        {
                            "header": "H",
                            "question": "Q",
                            "options": [{"label": "A"}],
                            "multi_select": "false",
                        }
                    ],
                }
            ],
            id="multi-select-str",
        ),
    ],
)
def test_malformed_pending_questions_degrade_to_empty_with_warning(pending_questions, caplog):
    """Schema drift in pending_questions must not break /health and lock the user out."""
    with caplog.at_level("WARNING"):
        health = RuntimeHealth.from_payload({**HEALTHY_PAYLOAD, "pending_questions": pending_questions})

    assert health.pending_questions == ()
    assert health.context_version == HEALTHY_PAYLOAD["context_version"]
    assert any(record.levelname == "WARNING" for record in caplog.records)


def test_malformed_pending_question_entry_is_skipped_without_dropping_valid_ones(caplog):
    valid_entry = {
        "tool_call_id": "tc-valid",
        "questions": [
            {
                "header": "Style",
                "question": "Which style?",
                "options": [{"label": "Clean", "description": "Minimal"}],
            }
        ],
    }
    with caplog.at_level("WARNING"):
        health = RuntimeHealth.from_payload(
            {
                **HEALTHY_PAYLOAD,
                "pending_questions": [{"tool_call_id": "tc-broken"}, valid_entry],
            }
        )

    assert health.pending_questions == (
        PendingQuestion(
            tool_call_id="tc-valid",
            questions=(
                AskUserQuestion(
                    header="Style",
                    question="Which style?",
                    options=(AskUserOption(label="Clean", description="Minimal"),),
                ),
            ),
        ),
    )
    assert any(record.levelname == "WARNING" for record in caplog.records)


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({k: v for k, v in HEALTHY_PAYLOAD.items() if k != "log_seq"}, id="truncated"),
        pytest.param(
            {k: v for k, v in HEALTHY_PAYLOAD.items() if k != "dev_server_status"}, id="no-dev-server-status"
        ),
        pytest.param({**HEALTHY_PAYLOAD, "context_version": "two"}, id="wrongly-typed"),
        pytest.param(["not", "an", "object"], id="not-an-object"),
    ],
)
def test_an_unreadable_health_response_is_not_passed_on(payload):
    """Something is answering on that port, but it is not an Agent Runtime.

    Worth its own error rather than an AttributeError three frames later: this is what a stale
    port or a proxy in the way actually looks like.
    """
    with pytest.raises(AgentUnavailableError):
        RuntimeHealth.from_payload(payload)


def test_a_page_knows_whether_it_reached_the_end_of_the_channel():
    assert EventPage.from_payload({"since": 0, "last_seq": 2, "records": []}).exhausted is True
    assert EventPage.from_payload({"since": 0, "last_seq": 2, "records": [{"seq": 1}, {"seq": 2}]}).exhausted is True
    assert EventPage.from_payload({"since": 0, "last_seq": 9, "records": [{"seq": 1}]}).exhausted is False


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"since": 0, "last_seq": 2}, id="no-records"),
        pytest.param({"since": 0, "last_seq": 2, "records": {}}, id="records-not-a-list"),
        pytest.param("nonsense", id="not-an-object"),
    ],
)
def test_an_unreadable_drain_response_is_not_passed_on(payload):
    with pytest.raises(AgentUnavailableError):
        EventPage.from_payload(payload)
