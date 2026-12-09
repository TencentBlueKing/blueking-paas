"""BlueKing authentication middleware for the workspace application."""

from collections.abc import Callable
from http import HTTPStatus
from typing import Any

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.middleware import LoginRequiredMiddleware
from django.contrib.auth.views import redirect_to_login
from django.http import HttpRequest, HttpResponse, JsonResponse

AUTHENTICATION_REQUIRED_CODE = "AUTHENTICATION_REQUIRED"
AUTHENTICATION_REQUIRED_DETAIL = "请先登录蓝鲸账号后再访问。"
AUTH_SERVICE_UNAVAILABLE_CODE = "AUTH_SERVICE_UNAVAILABLE"
AUTH_SERVICE_UNAVAILABLE_DETAIL = "蓝鲸登录服务暂时不可用，请稍后重试。"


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
        # 约定 JSON/AJAX 接口统一挂在 /api/ 路径下，未登录时返回 401 JSON 而非 302 跳转。
        is_api = request.path.startswith("/api/")
        login_url = (getattr(settings, "LOGIN_URL", None) or "").strip()
        if not login_url:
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
