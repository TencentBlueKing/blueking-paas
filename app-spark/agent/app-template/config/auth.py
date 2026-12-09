"""BlueKing authentication backend and middleware for the workspace application."""

import logging
from collections.abc import Callable
from http import HTTPStatus
from typing import Any

from bkpaas_auth.backends import DjangoAuthUserCompatibleBackend
from bkpaas_auth.core.exceptions import ServiceError
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.middleware import LoginRequiredMiddleware
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse, JsonResponse

logger = logging.getLogger(__name__)

# 标记当前请求遭遇上游登录服务故障，供登录拦截中间件返回 503 而非盲目 302 跳转。
AUTH_SERVICE_ERROR_ATTR = "_bkauth_service_error"
AUTH_SERVICE_UNAVAILABLE_CODE = "AUTH_SERVICE_UNAVAILABLE"
AUTH_SERVICE_UNAVAILABLE_DETAIL = "蓝鲸登录服务暂时不可用，请稍后重试。"
AUTHENTICATION_REQUIRED_CODE = "AUTHENTICATION_REQUIRED"
AUTHENTICATION_REQUIRED_DETAIL = "请先登录蓝鲸账号后再访问。"


class _RequestBackendProxy:
    """透传 bkpaas_auth 的 request_backend，仅在验票服务异常或响应畸形时向当前请求打标。"""

    def __init__(self, inner: Any, request: HttpRequest | None) -> None:
        self._inner = inner
        self._request = request

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def request_user_account(self, **credentials: Any) -> Any:
        try:
            return self._inner.request_user_account(**credentials)
        except (ServiceError, KeyError, ValueError) as exc:
            # 仅窄化捕获验票阶段的网络/响应解析异常，不记录原始 credentials 避免凭据泄露。
            logger.warning("BlueKing login service unavailable during authentication: %s", type(exc).__name__)
            if self._request is not None:
                setattr(self._request, AUTH_SERVICE_ERROR_ATTR, True)
            if isinstance(exc, ServiceError):
                raise
            raise ServiceError("malformed login service response") from exc


class SparkBkAuthBackend(DjangoAuthUserCompatibleBackend):
    """区分无效凭据与上游登录服务故障，避免登录服务不可用时陷入 302 重定向死循环。"""

    def authenticate(
        self, request: HttpRequest | None, auth_credentials: dict[str, Any] | None = None, **kwargs: Any
    ) -> Any:
        if not auth_credentials:
            return None

        # 复用父类完整认证与用户关联流程，不依赖 bkpaas_auth 私有方法；
        # 注意：APIGW 模式下过期/无效 bk_token 会抛 ResponseError（bkpaas_auth 未区分为 InvalidTokenCredentialsError），
        # 交由父类按未登录（返回 None -> 302/401）处理，否则用户凭据过期后会卡在 503。
        raw_backend = self.request_backend
        self.request_backend = _RequestBackendProxy(raw_backend, request)
        try:
            return super().authenticate(request, auth_credentials)  # type: ignore[arg-type]
        except ImproperlyConfigured:
            logger.exception("BlueKing authentication configuration error")
            if request is not None:
                setattr(request, AUTH_SERVICE_ERROR_ATTR, True)
            return None
        finally:
            self.request_backend = raw_backend


class PreviewUserMiddleware:
    """沙箱预览与本地开发（未设置 BKPAAS_ENVIRONMENT）下自动注入默认 Django 预览用户。"""

    PREVIEW_USERNAME = "dev_user"
    PREVIEW_TENANT_ID = "default"

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        user_model = get_user_model()
        user, _ = user_model._default_manager.get_or_create(**{user_model.USERNAME_FIELD: self.PREVIEW_USERNAME})
        # Django 内置 auth.User 无这两个数据库字段，不能合并进 get_or_create(defaults=...)；
        # 运行时动态挂载，对齐 bkpaas_auth（DjangoAuthUserCompatibleBackend）在生产态提供的属性。
        user.display_name = self.PREVIEW_USERNAME
        user.tenant_id = self.PREVIEW_TENANT_ID
        request.user = user
        return self.get_response(request)


class BkLoginRequiredMiddleware(LoginRequiredMiddleware):
    """PaaS 部署环境下默认要求蓝鲸登录；公开视图通过 @login_not_required 豁免。"""

    # 蓝鲸统一登录回调参数固定为 c_url（而非 Django 默认的 next）。
    redirect_field_name = "c_url"

    def handle_no_permission(self, request: HttpRequest, view_func: Any) -> HttpResponse:
        # 约定 JSON/AJAX 接口统一挂在 /api/ 路径下，未登录或上游故障时返回 JSON 而非重定向/纯文本。
        is_api = request.path.startswith("/api/")
        login_url = (getattr(settings, "LOGIN_URL", None) or "").strip()
        if getattr(request, AUTH_SERVICE_ERROR_ATTR, False) or not login_url:
            if is_api:
                return JsonResponse(
                    {"code": AUTH_SERVICE_UNAVAILABLE_CODE, "detail": AUTH_SERVICE_UNAVAILABLE_DETAIL},
                    status=HTTPStatus.SERVICE_UNAVAILABLE,
                )
            return HttpResponse(
                AUTH_SERVICE_UNAVAILABLE_DETAIL,
                status=HTTPStatus.SERVICE_UNAVAILABLE,
                content_type="text/plain; charset=utf-8",
            )

        # 依赖 settings.USE_X_FORWARDED_HOST=True 与 SECURE_PROXY_SSL_HEADER 还原 Ingress 转发前的原始回调地址。
        response = redirect_to_login(request.build_absolute_uri(), login_url, self.redirect_field_name)
        if is_api:
            return JsonResponse(
                {
                    "code": AUTHENTICATION_REQUIRED_CODE,
                    "detail": AUTHENTICATION_REQUIRED_DETAIL,
                    "login_url": response["Location"],
                },
                status=HTTPStatus.UNAUTHORIZED,
            )
        return response
