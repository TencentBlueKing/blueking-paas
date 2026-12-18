"""BlueKing authentication middleware for the workspace application."""

import re
from collections.abc import Callable
from http import HTTPStatus
from typing import Any

from bkpaas_auth.core.constants import ProviderType
from bkpaas_auth.models import BasicUser
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.middleware import LoginRequiredMiddleware
from django.contrib.auth.views import redirect_to_login
from django.http import HttpRequest, HttpResponse, JsonResponse

AUTHENTICATION_REQUIRED_CODE = "AUTHENTICATION_REQUIRED"
AUTHENTICATION_REQUIRED_DETAIL = "请先登录蓝鲸账号后再访问。"
AUTH_SERVICE_UNAVAILABLE_CODE = "AUTH_SERVICE_UNAVAILABLE"
AUTH_SERVICE_UNAVAILABLE_DETAIL = "蓝鲸登录服务暂时不可用，请稍后重试。"


class ImpersonateStaticUserMiddleware:
    """沙箱和本地开发优先读取 bk_uid cookie，否则使用静态用户；启用 MySQL 时使用 Django 用户模型。"""

    USERNAME = "dev_user"
    TENANT_ID = "default"
    UID_COOKIE_NAME = "bk_uid"
    # 与 Django auth.User.username 的字符集与 150 字符长度上限对齐，避免非法 cookie 写入或报错。
    _USERNAME_PATTERN = re.compile(r"^[\w.@+-]{1,150}$")

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def _resolve_username(self, request: HttpRequest) -> str:
        raw = request.COOKIES.get(self.UID_COOKIE_NAME, "").strip()
        if raw and self._USERNAME_PATTERN.fullmatch(raw):
            return raw
        return self.USERNAME

    def __call__(self, request: HttpRequest) -> HttpResponse:
        username = self._resolve_username(request)
        if settings.MYSQL_ENABLED:
            user_model = get_user_model()
            user, _ = user_model._default_manager.get_or_create(**{user_model.USERNAME_FIELD: username})
        else:
            user = BasicUser(ProviderType.BK, username)

        user.display_name = username
        user.tenant_id = self.TENANT_ID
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
