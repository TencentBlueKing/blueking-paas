"""An omitted Helm value must preserve application defaults, without losing explicit overrides."""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from dynaconf.base import LazySettings
from dynaconf.vendor.ruamel.yaml import YAML

HELM = shutil.which("helm")
CHART = Path(__file__).resolve().parents[1] / "charts" / "app-spark-api"
pytestmark = pytest.mark.skipif(HELM is None, reason="Helm is required for chart rendering tests")


def _render_configmap(overrides: dict[str, Any] | None = None) -> dict[str, str]:
    command = [HELM or "helm", "template", "spark-test", str(CHART)]
    command.extend(["--show-only", "templates/general-envs-configmap.yaml"])
    for key, value in (overrides or {}).items():
        command.extend(["--set-json", f"{key}={json.dumps(value)}"])
    rendered = subprocess.run(command, check=True, capture_output=True, text=True)
    return YAML(typ="safe").load(rendered.stdout)["data"]


def test_default_configmap_omits_optional_settings():
    data = _render_configmap()
    for setting in ("DEBUG", "LANGUAGE_CODE", "LANGUAGES", "TIME_ZONE", "STATIC_URL", "AGENT_RUNTIME_PROVIDER"):
        assert f"APP_SPARK_API_{setting}" not in data
    assert "APP_SPARK_API_DATABASE_HOST" in data
    assert "APP_SPARK_API_RABBITMQ_HOST" in data
    assert "APP_SPARK_API_RABBITMQ_PORT" in data
    assert "APP_SPARK_API_RABBITMQ_USER" in data
    assert "APP_SPARK_API_RABBITMQ_PASSWORD" in data
    assert "APP_SPARK_API_RABBITMQ_VHOST" in data
    assert "APP_SPARK_API_APP_CODE" in data
    assert "APP_SPARK_API_AGENT_RUNTIME_PROVIDER_CONFIG" in data
    assert "APP_SPARK_API_FORCE_SCRIPT_NAME" in data


def test_default_force_script_name_matches_ingress_prefix(monkeypatch):
    data = _render_configmap()
    monkeypatch.setenv("CHART_TEST_FORCE_SCRIPT_NAME", data["APP_SPARK_API_FORCE_SCRIPT_NAME"])
    loaded = LazySettings(environments=False, envvar_prefix="CHART_TEST", settings_files=[])
    assert loaded.get("FORCE_SCRIPT_NAME") == "/api-svc"


def test_default_app_code_matches_the_gateway_grant(monkeypatch):
    """开发者中心网关按 bk-app-spark 预授权，chart 默认值要和它对上。"""
    data = _render_configmap()
    monkeypatch.setenv("CHART_TEST_APP_CODE", data["APP_SPARK_API_APP_CODE"])
    loaded = LazySettings(environments=False, envvar_prefix="CHART_TEST", settings_files=[])
    assert loaded.get("APP_CODE") == "bk-app-spark"


def test_null_groups_and_values_are_omitted():
    data = _render_configmap(
        dict.fromkeys(
            [
                "django",
                "externalDatabase",
                "externalRabbitmq",
                "bkAuth",
                "agent",
                "enableMultiTenantMode",
                "loginFull",
                "appCode",
                "appSecret",
            ]
        )
    )
    assert not any(key.startswith("APP_SPARK_API_") for key in data)


@pytest.mark.parametrize(
    ("key", "value", "setting"),
    [
        ("django.debug", False, "DEBUG"),
        ("django.dataUploadMaxMemorySize", 0, "DATA_UPLOAD_MAX_MEMORY_SIZE"),
        ("django.secretKey", "", "SECRET_KEY"),
        ("django.allowedHosts", [], "ALLOWED_HOSTS"),
        ("django.forceScriptName", "/svc", "FORCE_SCRIPT_NAME"),
        ("defaultCacheConfig", {}, "DEFAULT_CACHE_CONFIG"),
        ("django.languageCode", "en", "LANGUAGE_CODE"),
        ("externalDatabase.password", "00123", "DATABASE_PASSWORD"),
        ("externalRabbitmq.password", "00123", "RABBITMQ_PASSWORD"),
        ("blobstoreBkrepoConfig", {"PROJECT": "test", "PASSWORD": "true"}, "BLOBSTORE_BKREPO_CONFIG"),
        ("blobstoreBucketSourcePackages", "source-packages", "BLOBSTORE_BUCKET_SOURCE_PACKAGES"),
        ("django.encryptSecretKey", "Q3NyY0V3cFpTUlVNbHp3RUZMYWtXaEdOdXp3eWZNSkc=", "BKKRILL_ENCRYPT_SECRET_KEY"),
        ("repoServer", {"type": "forgejo", "org": "app-spark"}, "REPO_SERVER"),
        ("bkAuth.tokenAuthEndpoint", "https://bkssm.example.com/api/v1/auth/access-tokens", "TOKEN_AUTH_ENDPOINT"),
        ("bkAuth.authEnvName", "test", "AUTH_ENV_NAME"),
        ("bkpaasApigwName", "paasv3", "BKPAAS_APIGW_NAME"),
        ("bkpaasUrl", "https://bkpaas.example.com", "BKPAAS_URL"),
        ("bkpaasAddons", {"mysql": {"service_name": "gcs_mysql", "plan": "default"}}, "BKPAAS_ADDONS"),
        ("userAccessTokenAppCode", "bk-app-spark-pub", "USER_ACCESS_TOKEN_APP_CODE"),
        ("userAccessTokenAppSecret", "00123", "USER_ACCESS_TOKEN_APP_SECRET"),
    ],
)
def test_explicit_values_survive_dynaconf(monkeypatch, key, value, setting):
    data = _render_configmap({key: value})
    monkeypatch.setenv(f"CHART_TEST_{setting}", data[f"APP_SPARK_API_{setting}"])
    loaded = LazySettings(environments=False, envvar_prefix="CHART_TEST", settings_files=[])
    assert loaded.get(setting) == value


def test_an_e2b_config_leaves_out_the_local_process_defaults(monkeypatch):
    """values.yaml ships local_process fields as defaults; merged into an e2b config, they would be refused."""
    e2b_config = {
        "api_key": "e2b-key",
        "api_url": "https://bkapi.example.com/api/agent_sandbox/prod/e2b",
        "callback_base_url": "https://app-spark-api.example.com/api-svc",
        "template": "app-spark-agent",
        "agent_user": "user",
    }
    data = _render_configmap({"agent.runtimeProvider": "e2b", "agent.runtimeProviderConfig": e2b_config})

    monkeypatch.setenv("CHART_TEST_CONFIG", data["APP_SPARK_API_AGENT_RUNTIME_PROVIDER_CONFIG"])
    loaded = LazySettings(environments=False, envvar_prefix="CHART_TEST", settings_files=[])
    assert dict(loaded.get("CONFIG")) == e2b_config


def test_the_local_process_defaults_stay_for_local_process():
    data = _render_configmap()

    for field in ("agent_project_dir", "workspace_root", "state_root"):
        assert field in data["APP_SPARK_API_AGENT_RUNTIME_PROVIDER_CONFIG"]


def test_attachment_storage_reaches_the_application(monkeypatch):
    data = _render_configmap()

    monkeypatch.setenv("CHART_TEST_STORAGE", data["APP_SPARK_API_AGENT_ATTACHMENT_STORAGE"])
    loaded = LazySettings(environments=False, envvar_prefix="CHART_TEST", settings_files=[])
    assert dict(loaded.get("STORAGE")) == {"backend": "host_tmp_path", "root": "/data/app-spark/agent-attachments"}


def test_null_leaf_preserves_application_fallback(monkeypatch):
    data = _render_configmap({"django.secretKey": None, "django.languageCode": None, "django.forceScriptName": None})
    assert "APP_SPARK_API_SECRET_KEY" not in data
    assert "APP_SPARK_API_LANGUAGE_CODE" not in data
    assert "APP_SPARK_API_FORCE_SCRIPT_NAME" not in data
    for key, value in data.items():
        if key.startswith("APP_SPARK_API_"):
            monkeypatch.setenv(key.replace("APP_SPARK_API_", "CHART_TEST_", 1), value)
    loaded = LazySettings(environments=False, envvar_prefix="CHART_TEST", settings_files=[])
    assert loaded.get("LANGUAGE_CODE", "zh-hans") == "zh-hans"
