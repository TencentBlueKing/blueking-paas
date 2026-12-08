"""BlueKing authentication backend and middleware for the workspace application."""

import logging
import os
from collections.abc import Callable
from http import HTTPStatus
from typing import Any

from bkpaas_auth.backends import DjangoAuthUserCompatibleBackend
from bkpaas_auth.core.exceptions import (
    AccessPermissionDenied,
    InvalidTokenCredentialsError,
    ResponseError,
    ServiceError,
)
from bkpaas_auth.monkey import patch_middleware_get_user
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.middleware import LoginRequiredMiddleware
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse, JsonResponse

logger = logging.getLogger(__name__)

# 标记当前请求遭遇上游登录服务故障，供登录拦截中间件返回 503 而非盲目 302 跳转。
AUTH_SERVICE_ERROR_ATTR = "_bkauth_service_error"


class SparkBkAuthBackend(DjangoAuthUserCompatibleBackend):
    """区分无效凭据与上游登录服务故障，避免登录服务不可用时陷入 302 重定向死循环。"""

    def authenticate(self, request: HttpRequest, auth_credentials: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        if not auth_credentials:
            return None

        # 父类默认会把 ServiceError 与无效凭据同样吞掉并返回 None；这里单独捕获上游异常并打标记。
        try:
            user_account = self.request_backend.request_user_account(**auth_credentials)
            bk_user = self._create_user_from_account(user_account)
        except AccessPermissionDenied:
            raise
        except (InvalidTokenCredentialsError, ResponseError) as exc:
            self._log_authentication_error(exc)
            return None
        except (ServiceError, ImproperlyConfigured, KeyError, ValueError) as exc:
            # 不记录原始 auth_credentials（bk_token / bk_ticket），避免凭据泄露进日志。
            logger.warning("BlueKing login service unavailable during authentication: %s", type(exc).__name__)
            setattr(request, AUTH_SERVICE_ERROR_ATTR, True)
            return None

        return self.connect_to_django_user(bk_user)


def _is_api_request(request: HttpRequest) -> bool:
    if request.path.startswith("/api/") or request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return True
    accept = request.headers.get("Accept", "")
    return "application/json" in accept and "text/html" not in accept


class PreviewUserMiddleware:
    """沙箱预览与本地开发（未设置 BKPAAS_ENVIRONMENT）下自动注入真实 Django 用户。"""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response
        # AppSpark 控制面拉起沙箱预览时会透传当前开发者的用户名与租户 ID，使预览态与线上行为一致；
        # 开发者本地直接启动未设置这两个环境变量时，回退到默认开发账号。
        self.username = os.environ.get("APP_SPARK_PREVIEW_USER", "").strip() or "dev_user"
        self.tenant_id = os.environ.get("APP_SPARK_PREVIEW_TENANT_ID", "").strip() or "default"

    def __call__(self, request: HttpRequest) -> HttpResponse:
        user_model = get_user_model()
        user, _ = user_model._default_manager.get_or_create(**{user_model.USERNAME_FIELD: self.username})
        user.display_name = self.username
        user.tenant_id = self.tenant_id
        request.user = user
        return self.get_response(request)


class BkLoginRequiredMiddleware(LoginRequiredMiddleware):
    """PaaS 部署环境下默认要求蓝鲸登录；公开视图通过 @login_not_required 豁免。"""

    # 蓝鲸统一登录回调参数固定为 c_url（而非 Django 默认的 next）。
    redirect_field_name = "c_url"

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        # 补丁 Django AuthenticationMiddleware.get_user，使 bkpaas_auth 能从会话恢复用户而不重复验票。
        patch_middleware_get_user()
        super().__init__(get_response)

    def handle_no_permission(self, request: HttpRequest, view_func: Any) -> HttpResponse:
        login_url = getattr(settings, "LOGIN_URL", "").strip()
        if getattr(request, AUTH_SERVICE_ERROR_ATTR, False) or not login_url:
            if _is_api_request(request):
                return JsonResponse(
                    {"code": "AUTH_SERVICE_UNAVAILABLE", "detail": "蓝鲸登录服务暂时不可用，请稍后重试。"},
                    status=HTTPStatus.SERVICE_UNAVAILABLE,
                )
            return HttpResponse(
                "蓝鲸登录服务暂时不可用，请稍后重试。",
                status=HTTPStatus.SERVICE_UNAVAILABLE,
                content_type="text/plain; charset=utf-8",
            )

        response = redirect_to_login(request.build_absolute_uri(), login_url, self.redirect_field_name)
        if _is_api_request(request):
            return JsonResponse(
                {
                    "code": "AUTHENTICATION_REQUIRED",
                    "detail": "请先登录蓝鲸账号后再访问。",
                    "login_url": response["Location"],
                },
                status=HTTPStatus.UNAUTHORIZED,
            )
        return response
