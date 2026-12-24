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

"""开发者中心为 AppSpark 开放的应用态系统 API 的类型化 HTTP 客户端。

只用应用态凭证（app_code + app_secret）鉴权，不带用户身份：发布在后台推进，用户关掉页面、登录态过期后
仍要继续。operator 放在请求体里，只用于记录操作人。AppSpark 只发布默认模块的生产环境，开发者中心对
AppSpark 角色也只放行 prod。项目发布前预览用的增强服务实例（独立实例，不挂在任何应用下）也从这里申请，
发布时再为应用绑定对应增强服务。
接口文档见 apiserver 的 support-files/apigw/api_doc/。
"""

import json
from http import HTTPStatus
from typing import Any, Self

import httpx2
from django.conf import settings

from app_spark_api.infras.bk_apigw import BKAPI_AUTHORIZATION_HEADER
from app_spark_api.infras.bk_paas.entities import (
    CANNOT_READ_INSTANCE_INFO_CODE,
    STANDALONE_SERVICE_INSTANCE_NOT_FOUND_CODE,
    AppBasicInfoValidation,
    ArchiveOperation,
    ArchiveResult,
    CreatedApp,
    Deployment,
    DeploymentResult,
    ServiceCredentials,
    StandaloneServiceInstance,
    structure_payload,
)
from app_spark_api.infras.bk_paas.exceptions import (
    BkPaaSApiError,
    BkPaaSConfigurationError,
    BkPaaSUnavailableError,
)

# 单次请求的超时秒数。最慢的是上传源码包：开发者中心要先把包下载下来，它对 20MB 以内的包承诺 30 秒内返回。
DEFAULT_TIMEOUT_SECONDS = 60.0


class BkPaaSClient:
    """Call the developer center's system APIs as this service, over the API gateway.

    Example::

        async with BkPaaSClient.from_settings() as client:
            app = await client.create_app(code="demo-a1b2", name="Demo", operator="alice")

    :param base_url: 网关上开发者中心的根地址（含环境），如 https://bkapi.example.com/api/bkpaas3/prod。
    :param app_code: 本服务的应用 ID。
    :param app_secret: 本服务的应用密钥，只进请求头。
    :param timeout: 单次请求超时秒数。
    :param transport: 测试注入的 httpx2 transport。
    """

    def __init__(
        self,
        base_url: str,
        app_code: str,
        app_secret: str,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx2.AsyncClient(
            base_url=self.base_url,
            headers={BKAPI_AUTHORIZATION_HEADER: json.dumps({"bk_app_code": app_code, "bk_app_secret": app_secret})},
            timeout=timeout,
            transport=transport,
        )

    @classmethod
    def from_settings(cls, *, transport: httpx2.AsyncBaseTransport | None = None) -> BkPaaSClient:
        """Build a client from this service's gateway template and app identity.

        :raises BkPaaSConfigurationError: 网关模板、环境或网关名缺失。
        """
        return cls(
            base_url=build_gateway_base_url(),
            app_code=settings.APP_CODE,
            app_secret=settings.APP_SECRET,
            transport=transport,
        )

    async def aclose(self) -> None:
        """Close the underlying connection pool."""
        await self._client.aclose()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def create_app(
        self,
        code: str,
        name: str,
        operator: str,
        app_tenant_mode: str | None = None,
        app_tenant_id: str | None = None,
    ) -> CreatedApp:
        """Create a standard cloud-native application whose default module is sourced from AppSpark.

        :param operator: 应用管理员用户名，必须是开发者中心里的真实用户。
        :param app_tenant_mode: 多租户模式下的应用租户模式；非多租户时开发者中心忽略它。
        :param app_tenant_id: 多租户模式下的租户 ID。
        """
        payload: dict[str, Any] = {"code": code, "name": name, "operator": operator}
        if app_tenant_mode is not None:
            payload["app_tenant_mode"] = app_tenant_mode
            payload["app_tenant_id"] = app_tenant_id or ""

        response = await self._client.post("/system/bkapps/app_spark/", json=payload)
        return CreatedApp.from_payload(read_gateway_json(response))

    async def validate_app_basic_info(
        self,
        name: str,
        code: str | None = None,
        app_tenant_mode: str | None = None,
        app_tenant_id: str | None = None,
    ) -> AppBasicInfoValidation:
        """Ask whether an application could be created with this name and, if given, this ID.

        规则与 create_app 一致。ID、名称不能用时不抛异常，从返回值里读原因。

        :param code: 应用 ID，None 表示只校验名称。
        :param app_tenant_mode: 多租户模式下的应用租户模式，与 create_app 传的一致。
        :param app_tenant_id: 多租户模式下的租户 ID。
        """
        payload: dict[str, Any] = {"name": name}
        if code is not None:
            payload["code"] = code

        if app_tenant_mode is not None:
            payload["app_tenant_mode"] = app_tenant_mode
            payload["app_tenant_id"] = app_tenant_id or ""

        response = await self._client.post("/system/bkapps/applications/validations/", json=payload)
        return AppBasicInfoValidation.from_payload(read_gateway_json(response))

    async def upload_package_via_link(  # noqa: PLR0917
        self,
        code: str,
        module: str,
        package_url: str,
        version: str,
        operator: str,
        build_method: str,
    ) -> None:
        """Have the developer center download a source package from a link and store it as a version.

        :param version: 源码包版本号，之后部署时用同一个值。
        :param build_method: buildpack 或 dockerfile，会同时改掉模块的构建方式。
        """
        # 任务重启后会重做上传这一步，同一版本号再传一次必须成功，所以允许覆盖。
        payload = {
            "package_url": package_url,
            "version": version,
            "operator": operator,
            "build_method": build_method,
            "allow_overwrite": True,
        }
        response = await self._client.post(
            f"{self._build_module_path(code, module)}/source_package/link/", json=payload
        )
        read_gateway_json(response)

    async def deploy(self, code: str, module: str, version: str, operator: str) -> Deployment:
        """Deploy an uploaded source package version to the production environment."""
        payload = {"version_type": "package", "version_name": version, "revision": version, "operator": operator}
        response = await self._client.post(
            f"{self._build_module_path(code, module)}/envs/prod/deployments/", json=payload
        )
        return structure_payload(read_gateway_json(response), Deployment)

    async def get_deployment_result(self, code: str, module: str, deployment_id: str) -> DeploymentResult:
        """Return where a deployment has got to."""
        response = await self._client.get(
            f"{self._build_module_path(code, module)}/deployments/{deployment_id}/result/"
        )
        return structure_payload(read_gateway_json(response), DeploymentResult)

    async def interrupt_deployment(self, code: str, module: str, deployment_id: str, operator: str) -> None:
        """Ask the developer center to interrupt a deployment.

        成功只代表受理，中断通常 1-5 秒后才生效，要继续看部署结果，以 interrupted 为准。
        """
        response = await self._client.post(
            f"{self._build_module_path(code, module)}/deployments/{deployment_id}/interruptions/",
            json={"operator": operator},
        )
        read_gateway_json(response)

    async def archive(self, code: str, module: str, operator: str) -> ArchiveOperation:
        """Archive the module from the production environment.

        环境已经归档时，开发者中心不新建归档操作，直接返回上一次成功的那个。
        """
        # 开发者中心网关路径沿用历史名称 /offlines/，客户端对外统一暴露为 archive。
        response = await self._client.post(
            f"{self._build_module_path(code, module)}/envs/prod/offlines/", json={"operator": operator}
        )
        return ArchiveOperation.from_payload(read_gateway_json(response))

    async def get_archive_result(self, code: str, module: str, archive_operation_id: str) -> ArchiveResult:
        """Return where an archive operation has got to."""
        response = await self._client.get(
            f"{self._build_module_path(code, module)}/offlines/{archive_operation_id}/result/"
        )
        return ArchiveResult.from_payload(read_gateway_json(response))

    async def bind_service(self, code: str, module: str, service_name: str) -> None:
        """Bind an add-on service to the module, succeeding at once if it is already bound.

        只建立绑定关系，实例在下次部署时分配，并以与预览实例相同的环境变量名注入应用。

        :param service_name: 增强服务在开发者中心注册的名字，如 mysql。
        """
        response = await self._client.post(f"{self._build_module_path(code, module)}/service_bindings/{service_name}/")
        # 成功时没有响应体，不能按 JSON 读。
        if not response.is_success:
            raise _build_api_error(response)

    async def get_service_credentials(
        self, code: str, module: str, service_name: str, *, environment: str = "prod"
    ) -> ServiceCredentials | None:
        """Return credentials and config of a bound add-on service in one environment, or None when unbound.

        已绑定但还没分配实例时开发者中心返回 CANNOT_READ_INSTANCE_INFO，按未就绪处理，返回空的 credentials。
        网关自己的 404（数字 code）仍按对接错误抛出，不与「未绑定」混淆。

        :param service_name: 增强服务在开发者中心注册的名字，如 mysql。
        :param environment: 环境名，AppSpark 只支持 prod。
        :return: 连接用的环境变量与实例配置；未绑定为 None；已绑定未分配实例时 credentials 为 {}。
        """
        response = await self._client.get(
            f"{self._build_module_path(code, module)}/envs/{environment}/service_bindings/{service_name}/"
        )
        try:
            payload = read_gateway_json(response)
        except BkPaaSApiError as exc:
            if exc.status_code == HTTPStatus.NOT_FOUND and (exc.code is None or not str(exc.code).isdigit()):
                return None
            if exc.code == CANNOT_READ_INSTANCE_INFO_CODE:
                return ServiceCredentials(credentials={})
            raise

        credentials = payload.get("credentials") if isinstance(payload, dict) else None
        if not isinstance(credentials, dict):
            raise BkPaaSUnavailableError("Unreadable service credentials response: missing credentials object")
        raw_config = payload.get("config")
        config = dict(raw_config) if isinstance(raw_config, dict) else {}
        return ServiceCredentials(
            credentials={str(key): str(value) for key, value in credentials.items()},
            config=config,
        )

    async def ensure_standalone_instance(
        self, service_name: str, *, plan: str, key: str, tenant_id: str, operator: str | None = None
    ) -> StandaloneServiceInstance:
        """获取一个独立增强服务实例，第一次调用时由开发者中心新建。

        独立实例不挂在任何应用下。幂等：同一服务下相同的 key 反复调用、并发调用都对应同一个实例，
        本地记录丢了也能用它找回原来的实例。

        :param service_name: 增强服务在开发者中心注册的名字，如 mysql。
        :param plan: 开发者中心为 AppSpark 配置的方案名，如 default。
        :param key: 幂等键，仅允许小写字母、数字、下划线与连接符，最长 64 个字符。
        :param tenant_id: 实例所属租户。
        :param operator: 操作人用户名，只用于记录。
        """
        payload: dict[str, Any] = {"plan": plan, "key": key, "tenant_id": tenant_id}
        if operator:
            payload["operator"] = operator

        response = await self._client.post(
            f"/system/standalone_services/services/{service_name}/instances/", json=payload
        )
        return structure_payload(read_gateway_json(response), StandaloneServiceInstance)

    async def get_standalone_instance(self, instance_id: str) -> StandaloneServiceInstance | None:
        """按实例 ID 查询独立实例，开发者中心已经没有这个实例时返回 None。"""
        response = await self._client.get(f"/system/standalone_services/instances/{instance_id}/")
        try:
            payload = read_gateway_json(response)
        except BkPaaSApiError as exc:
            if exc.code == STANDALONE_SERVICE_INSTANCE_NOT_FOUND_CODE:
                return None
            raise
        return structure_payload(payload, StandaloneServiceInstance)

    async def release_standalone_instance(self, instance_id: str) -> None:
        """释放独立实例。实例已经不存在时也算成功。"""
        response = await self._client.delete(f"/system/standalone_services/instances/{instance_id}/")
        # 成功时是没有响应体的 204，不能按 JSON 读。
        if not response.is_success:
            raise _build_api_error(response)

    @staticmethod
    def _build_module_path(code: str, module: str) -> str:
        return f"/system/bkapps/applications/{code}/modules/{module}"


def read_gateway_json(response: httpx2.Response) -> Any:
    """Return a 2xx response's JSON body, or raise the error a non-2xx one describes."""

    if response.is_success:
        try:
            return response.json()
        except ValueError as exc:
            raise BkPaaSUnavailableError(
                f"The developer center answered HTTP {response.status_code} with a body that is not JSON"
            ) from exc

    raise _build_api_error(response)


def _build_api_error(response: httpx2.Response) -> BkPaaSApiError:
    """Read the error a non-2xx response describes.

    开发者中心自己的错误体是 {code, detail, fields_detail}；网关层拒绝时是 {code, message}，code 为数字。
    两种都读不出来时退回 HTTP 状态说明。
    """
    try:
        body = response.json()
    except ValueError:
        body = None

    if not isinstance(body, dict):
        return BkPaaSApiError(response.status_code, response.reason_phrase or f"HTTP {response.status_code}")

    raw_code = body.get("code")
    message = body.get("detail") or body.get("message") or response.reason_phrase or f"HTTP {response.status_code}"
    fields_detail = body.get("fields_detail")
    return BkPaaSApiError(
        response.status_code,
        _flatten_message(message),
        code=None if raw_code is None else str(raw_code),
        fields_detail=fields_detail if isinstance(fields_detail, dict) else None,
    )


def _flatten_message(message: Any) -> str:
    # 参数校验错误的 detail 偶尔是列表或字典，统一转成一行文字，方便直接展示。
    if isinstance(message, str):
        return message

    return json.dumps(message, ensure_ascii=False)


def build_gateway_base_url() -> str:
    """Return the developer center's root on the API gateway, stage included.

    :raises BkPaaSConfigurationError: 网关模板不含 {api_name}，或缺少环境、网关名。
    """
    tmpl = _require_setting("BK_API_URL_TMPL", settings.BK_API_URL_TMPL)
    stage = _require_setting("BKPAAS_APIGW_ENVIRONMENT", settings.BKPAAS_APIGW_ENVIRONMENT)
    api_name = _require_setting("BKPAAS_APIGW_NAME", settings.BKPAAS_APIGW_NAME)

    # format 遇到没用上的关键字参数不会报错，模板里没有 {api_name} 时会拼出少了网关名的地址，所以先显式检查。
    if "{api_name}" not in tmpl:
        raise BkPaaSConfigurationError(f"BK_API_URL_TMPL must contain {{api_name}}: {tmpl!r}")

    # 除 {api_name} 之外的占位符或残缺的花括号，format 会抛这几种异常。
    try:
        root = tmpl.format(api_name=api_name).rstrip("/")
    except (KeyError, IndexError, ValueError) as exc:
        raise BkPaaSConfigurationError(
            f"BK_API_URL_TMPL may contain no placeholder other than {{api_name}}: {tmpl!r}"
        ) from exc

    return f"{root}/{stage}"


def _require_setting(name: str, value: object) -> str:
    """Return a non-empty settings string, or say which key the operator must set."""
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        raise BkPaaSConfigurationError(f"{name} is required to call the developer center")

    return text
