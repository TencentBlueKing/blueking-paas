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

"""网关根地址和开发者中心页面链接按配置拼出来；校验应用 ID 和名称、中断、下架、预览库、绑定增强服务的请求按约定发出。"""

import json

import httpx2
import pytest

from app_spark_api.infras.bk_paas import (
    AppFieldError,
    BkPaaSApiError,
    BkPaaSClient,
    BkPaaSConfigurationError,
    BkPaaSUnavailableError,
    build_console_links,
    build_deployment_detail_url,
    build_gateway_base_url,
)

BASE_URL = "https://bkapi.example.com/api/bkpaas3/prod"


def make_client(answer, requests: list[httpx2.Request]) -> BkPaaSClient:
    def handle(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return answer

    return BkPaaSClient(BASE_URL, "bk-app-spark", "secret", transport=httpx2.MockTransport(handle))


async def test_validating_sends_the_tenant_and_reads_each_field():
    requests: list[httpx2.Request] = []
    answer = httpx2.Response(
        200,
        json={
            "is_valid": False,
            "fields_detail": {
                "name": [{"code": "unique", "message": "名称已存在"}],
                "code": [{"code": "max_length", "message": "太长了"}],
            },
        },
    )

    async with make_client(answer, requests) as client:
        result = await client.validate_app_basic_info(
            "Spark", code="spark-demo", app_tenant_mode="single", app_tenant_id="t1"
        )

    assert requests[0].url.path == "/api/bkpaas3/prod/system/bkapps/applications/validations/"
    assert json.loads(requests[0].content) == {
        "name": "Spark",
        "code": "spark-demo",
        "app_tenant_mode": "single",
        "app_tenant_id": "t1",
    }
    assert result.name_error == AppFieldError("unique", "名称已存在")
    assert result.code_error == AppFieldError("max_length", "太长了")


async def test_validating_only_the_name_leaves_out_the_code():
    requests: list[httpx2.Request] = []
    answer = httpx2.Response(200, json={"is_valid": True, "fields_detail": {}})

    async with make_client(answer, requests) as client:
        result = await client.validate_app_basic_info("Spark")

    assert json.loads(requests[0].content) == {"name": "Spark"}
    assert (result.code_error, result.name_error) == (None, None)


async def test_an_unreadable_validation_answer_counts_as_unavailable():
    async with make_client(httpx2.Response(200, json={"is_valid": False}), []) as client:
        with pytest.raises(BkPaaSUnavailableError):
            await client.validate_app_basic_info("Spark")


async def test_interrupting_posts_the_operator_to_the_deployment():
    requests: list[httpx2.Request] = []

    async with make_client(httpx2.Response(200, json={}), requests) as client:
        await client.interrupt_deployment("demo", "default", "d-1", "alice")

    assert requests[0].method == "POST"
    assert requests[0].url.path == (
        "/api/bkpaas3/prod/system/bkapps/applications/demo/modules/default/deployments/d-1/interruptions/"
    )
    assert json.loads(requests[0].content) == {"operator": "alice"}


async def test_archive_targets_prod_and_converts_the_operation_id():
    requests: list[httpx2.Request] = []
    answer = httpx2.Response(201, json={"offline_operation_id": "o-1"})

    async with make_client(answer, requests) as client:
        operation = await client.archive("demo", "default", "alice")

    assert (
        requests[0].url.path == "/api/bkpaas3/prod/system/bkapps/applications/demo/modules/default/envs/prod/offlines/"
    )
    assert json.loads(requests[0].content) == {"operator": "alice"}
    assert operation.archive_operation_id == "o-1"


async def test_get_archive_result_converts_err_detail_to_error_detail():
    requests: list[httpx2.Request] = []
    answer = httpx2.Response(200, json={"status": "failed", "err_detail": "boom"})

    async with make_client(answer, requests) as client:
        result = await client.get_archive_result("demo", "default", "o-1")

    assert (
        requests[0].url.path
        == "/api/bkpaas3/prod/system/bkapps/applications/demo/modules/default/offlines/o-1/result/"
    )
    assert (result.status, result.error_detail, result.is_finished) == ("failed", "boom", True)


async def test_ensuring_a_standalone_instance_posts_the_plan_and_key():
    requests: list[httpx2.Request] = []
    credentials = {"MYSQL_HOST": "10.0.0.1", "MYSQL_PASSWORD": "s3cret"}
    answer = httpx2.Response(200, json={"instance_id": "i-1", "credentials": credentials})

    async with make_client(answer, requests) as client:
        instance = await client.ensure_standalone_instance(
            "mysql", plan="default", key="preview-spark-demo", tenant_id="t1", operator="alice"
        )

    assert requests[0].method == "POST"
    assert requests[0].url.path == "/api/bkpaas3/prod/system/standalone_services/services/mysql/instances/"
    assert json.loads(requests[0].content) == {
        "plan": "default",
        "key": "preview-spark-demo",
        "tenant_id": "t1",
        "operator": "alice",
    }
    assert (instance.instance_id, instance.credentials) == ("i-1", credentials)
    assert "s3cret" not in repr(instance)


async def test_ensuring_without_an_operator_leaves_it_out():
    requests: list[httpx2.Request] = []
    answer = httpx2.Response(200, json={"instance_id": "i-1", "credentials": {}})

    async with make_client(answer, requests) as client:
        await client.ensure_standalone_instance("mysql", plan="default", key="preview-spark-demo", tenant_id="t1")

    assert json.loads(requests[0].content) == {"plan": "default", "key": "preview-spark-demo", "tenant_id": "t1"}


async def test_a_refused_ensure_keeps_the_developer_center_code():
    answer = httpx2.Response(400, json={"code": "STANDALONE_SERVICE_NOT_CONFIGURED", "detail": "未配置"})

    async with make_client(answer, []) as client:
        with pytest.raises(BkPaaSApiError) as exc_info:
            await client.ensure_standalone_instance("mysql", plan="default", key="preview-spark-demo", tenant_id="t1")

    assert (exc_info.value.code, exc_info.value.message) == ("STANDALONE_SERVICE_NOT_CONFIGURED", "未配置")


async def test_getting_a_standalone_instance_reads_its_credentials():
    requests: list[httpx2.Request] = []
    config = {"admin_url": "https://mysql-svc.example.com/authenticate?token=preview-jwt"}
    answer = httpx2.Response(
        200,
        json={"instance_id": "i-1", "credentials": {"MYSQL_HOST": "10.0.0.1"}, "config": config},
    )

    async with make_client(answer, requests) as client:
        instance = await client.get_standalone_instance("i-1")

    assert (requests[0].method, requests[0].url.path) == (
        "GET",
        "/api/bkpaas3/prod/system/standalone_services/instances/i-1/",
    )
    assert instance is not None
    assert instance.credentials == {"MYSQL_HOST": "10.0.0.1"}
    assert instance.config == config
    assert "preview-jwt" not in repr(instance)


async def test_getting_a_standalone_instance_without_config_defaults_to_empty_dict():
    answer = httpx2.Response(200, json={"instance_id": "i-1", "credentials": {"MYSQL_HOST": "10.0.0.1"}})

    async with make_client(answer, []) as client:
        instance = await client.get_standalone_instance("i-1")

    assert instance is not None
    assert instance.config == {}


async def test_an_instance_the_developer_center_no_longer_has_is_none():
    answer = httpx2.Response(404, json={"code": "STANDALONE_SERVICE_INSTANCE_NOT_FOUND", "detail": "not found"})

    async with make_client(answer, []) as client:
        assert await client.get_standalone_instance("i-1") is None


async def test_a_gateway_404_is_not_mistaken_for_a_released_instance():
    """The gateway answers 404 for a resource it does not publish; that is a misconfiguration."""
    answer = httpx2.Response(404, json={"code": 1640401, "message": "resource not found"})

    async with make_client(answer, []) as client:
        with pytest.raises(BkPaaSApiError):
            await client.get_standalone_instance("i-1")


async def test_releasing_a_standalone_instance_accepts_an_empty_204():
    requests: list[httpx2.Request] = []

    async with make_client(httpx2.Response(204), requests) as client:
        await client.release_standalone_instance("i-1")

    assert (requests[0].method, requests[0].url.path) == (
        "DELETE",
        "/api/bkpaas3/prod/system/standalone_services/instances/i-1/",
    )


async def test_binding_a_service_posts_to_the_module_and_accepts_an_empty_body():
    requests: list[httpx2.Request] = []

    async with make_client(httpx2.Response(200), requests) as client:
        await client.bind_service("demo", "default", "mysql")

    assert (requests[0].method, requests[0].url.path) == (
        "POST",
        "/api/bkpaas3/prod/system/bkapps/applications/demo/modules/default/service_bindings/mysql/",
    )


async def test_getting_service_credentials_reads_the_environment_bindings():
    requests: list[httpx2.Request] = []
    credentials = {"MYSQL_HOST": "10.0.0.1", "MYSQL_PASSWORD": "s3cret"}
    config = {"admin_url": "https://mysql-svc.example.com/authenticate?token=secret-jwt"}
    answer = httpx2.Response(200, json={"credentials": credentials, "config": config})

    async with make_client(answer, requests) as client:
        result = await client.get_service_credentials("demo", "default", "mysql")

    assert (requests[0].method, requests[0].url.path) == (
        "GET",
        "/api/bkpaas3/prod/system/bkapps/applications/demo/modules/default/envs/prod/service_bindings/mysql/",
    )
    assert result is not None
    assert result.credentials == credentials
    assert result.config == config
    assert "s3cret" not in repr(result)
    assert "secret-jwt" not in repr(result)


async def test_getting_service_credentials_without_config_defaults_to_empty_dict():
    credentials = {"MYSQL_HOST": "10.0.0.1"}
    answer = httpx2.Response(200, json={"credentials": credentials})

    async with make_client(answer, []) as client:
        result = await client.get_service_credentials("demo", "default", "mysql")

    assert result is not None
    assert result.credentials == credentials
    assert result.config == {}


async def test_unbound_service_credentials_are_none():
    answer = httpx2.Response(404, json={"detail": "Not found."})

    async with make_client(answer, []) as client:
        assert await client.get_service_credentials("demo", "default", "mysql") is None


async def test_unprovisioned_service_credentials_are_an_empty_dict():
    answer = httpx2.Response(400, json={"code": "CANNOT_READ_INSTANCE_INFO", "detail": "未分配实例"})

    async with make_client(answer, []) as client:
        result = await client.get_service_credentials("demo", "default", "mysql")
        assert result is not None
        assert result.credentials == {}
        assert result.config == {}


async def test_a_gateway_404_for_service_credentials_is_not_mistaken_for_unbound():
    answer = httpx2.Response(404, json={"code": 1640401, "message": "resource not found"})

    async with make_client(answer, []) as client:
        with pytest.raises(BkPaaSApiError):
            await client.get_service_credentials("demo", "default", "mysql")


async def test_a_refused_service_binding_raises_the_developer_center_error():
    answer = httpx2.Response(403, json={"code": "APP_SPARK_APP_REQUIRED", "detail": "应用不归 AppSpark 管理"})

    async with make_client(answer, []) as client:
        with pytest.raises(BkPaaSApiError) as exc_info:
            await client.bind_service("demo", "default", "mysql")

    assert (exc_info.value.status_code, exc_info.value.code) == (403, "APP_SPARK_APP_REQUIRED")


async def test_a_failed_release_raises_the_developer_center_error():
    answer = httpx2.Response(400, json={"code": "CANNOT_DESTROY_SERVICE", "detail": "删除失败"})

    async with make_client(answer, []) as client:
        with pytest.raises(BkPaaSApiError) as exc_info:
            await client.release_standalone_instance("i-1")

    assert exc_info.value.code == "CANNOT_DESTROY_SERVICE"


@pytest.mark.parametrize(
    ("tmpl", "expected"),
    [
        ("https://bkapi.example.com/api/{api_name}/", "https://bkapi.example.com/api/paasv3/stag"),
        ("https://{api_name}.apigw.example.com", "https://paasv3.apigw.example.com/stag"),
    ],
)
def test_gateway_base_url_uses_the_configured_gateway_name(settings, tmpl, expected):
    settings.BK_API_URL_TMPL = tmpl
    settings.BKPAAS_APIGW_ENVIRONMENT = "stag"
    settings.BKPAAS_APIGW_NAME = "paasv3"

    assert build_gateway_base_url() == expected


@pytest.mark.parametrize(
    "tmpl", ["", "https://bkapi.example.com/api/bkpaas3/", "https://{api_name}.{zone}.example.com"]
)
def test_gateway_base_url_refuses_an_unusable_template(settings, tmpl):
    settings.BK_API_URL_TMPL = tmpl

    with pytest.raises(BkPaaSConfigurationError):
        build_gateway_base_url()


def test_console_links_point_at_the_cloud_native_pages():
    app = "https://bkpaas.example.com/developer-center/apps/demo-a1b2"

    links = build_console_links("https://bkpaas.example.com/", "demo-a1b2", "default")

    assert links is not None
    assert (links.logs, links.deployments, links.env_vars, links.members) == (
        f"{app}/default/logging",
        f"{app}/deployments/prod",
        f"{app}/default/settings/modules/env",
        f"{app}/settings/application/member",
    )
    assert build_deployment_detail_url("https://bkpaas.example.com", "demo-a1b2", "d-1") == (
        f"{app}/deployments/history?logId=d-1"
    )
    assert build_console_links("", "demo-a1b2", "default") is None
