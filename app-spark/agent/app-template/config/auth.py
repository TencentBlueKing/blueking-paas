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


DEFAULT_STATIC_USERNAME = "dev_user"
DEFAULT_STATIC_TENANT_ID = "default"


class ImpersonateStaticUserMiddleware:
    """将请求统一伪装为配置的静态 Django 用户（当前用于沙箱预览与本地开发）。"""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        username = getattr(settings, "IMPERSONATE_STATIC_USERNAME", DEFAULT_STATIC_USERNAME)
        tenant_id = getattr(settings, "IMPERSONATE_STATIC_TENANT_ID", DEFAULT_STATIC_TENANT_ID)
        user_model = get_user_model()
        user, _ = user_model._default_manager.get_or_create(**{user_model.USERNAME_FIELD: username})
        # Django 内置 auth.User 无这两个数据库字段，不能合并进 get_or_create(defaults=...)；
        # 运行时动态挂载，对齐 bkpaas_auth（DjangoAuthUserCompatibleBackend）在生产态提供的属性。
        user.display_name = username
        user.tenant_id = tenant_id
        request.user = user
        return self.get_response(request)


class BkLoginRequiredMiddleware(LoginRequiredMiddleware):
    """PaaS 部署环境下默认要求蓝鲸登录；公开视图通过 @login_not_required 豁免。"""

    # 蓝鲸统一登录回调参数固定为 c_url（而非 Django 默认的 next）。
    redirect_field_name = "c_url"

    def handle_no_permission(self, request: HttpRequest, view_func: Any) -> HttpResponse:
        # 按 HTTP Accept 头协商响应格式（对齐 DRF 默认渲染器优先级）：浏览器导航带 text/html 走 302，
        # 客户端偏好 JSON 或未指定偏好（如 fetch/curl 的 Accept: */*）时返回 JSON。
        expects_json = request.get_preferred_type(["application/json", "text/html"]) == "application/json"
        login_url = (getattr(settings, "LOGIN_URL", None) or "").strip()
        if not login_url:
            if expects_json:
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
        if expects_json:
            return JsonResponse(
                {
                    "code": AUTHENTICATION_REQUIRED_CODE,
                    "detail": AUTHENTICATION_REQUIRED_DETAIL,
                    "login_url": response["Location"],
                },
                status=HTTPStatus.UNAUTHORIZED,
            )
        return response
