"""Authentication middleware for sandbox preview and BlueKing PaaS production deployments."""

import os
from collections.abc import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import render

from config.auth.backends import AUTH_SERVICE_ERROR_ATTR

GetResponse = Callable[[HttpRequest], HttpResponse]

DEFAULT_PREVIEW_USER = "dev_user"
DEFAULT_PREVIEW_TENANT_ID = "default"


def _is_exempt_path(path: str) -> bool:
    """Return whether path bypasses login enforcement (for example platform health probes)."""
    exempt_prefixes: tuple[str, ...] = getattr(settings, "AUTH_EXEMPT_PATH_PREFIXES", ("/healthz",))
    for prefix in exempt_prefixes:
        normalized = prefix.rstrip("/")
        if not normalized:
            continue
        if path == normalized or path.startswith(f"{normalized}/"):
            return True
    return False


def _is_api_request(request: HttpRequest) -> bool:
    """Return whether request expects a JSON error instead of an HTML redirect/page."""
    if request.path.startswith("/api/"):
        return True
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return True
    accept = request.headers.get("Accept", "")
    return "application/json" in accept and "text/html" not in accept


def build_login_redirect_url(login_url: str, c_url: str) -> str:
    """Append the URL-encoded callback c_url to the BlueKing login page URL."""
    parts = urlsplit(login_url)
    query_params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "c_url"]
    query_params.append(("c_url", c_url))
    return urlunsplit((parts.scheme, parts.netloc, parts.path or "/", urlencode(query_params), parts.fragment))


class PreviewUserMiddleware:
    """Inject a real Django auth.User during sandbox preview and local development.

    Only mounted when BKPAAS_ENVIRONMENT is unset; PaaS deployments never use this middleware.
    """

    def __init__(self, get_response: GetResponse) -> None:
        self.get_response = get_response
        self.username = os.environ.get("APP_SPARK_PREVIEW_USER", "").strip() or DEFAULT_PREVIEW_USER
        self.tenant_id = os.environ.get("APP_SPARK_PREVIEW_TENANT_ID", "").strip() or DEFAULT_PREVIEW_TENANT_ID

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if _is_exempt_path(request.path):
            return self.get_response(request)

        user_model = get_user_model()
        user, _ = user_model._default_manager.get_or_create(**{user_model.USERNAME_FIELD: self.username})
        user.display_name = self.username
        user.tenant_id = self.tenant_id
        request.user = user
        return self.get_response(request)


class BkLoginRequiredMiddleware:
    """Enforce BlueKing login on PaaS deployments.

    - Exempt paths (such as /healthz) always pass through without login.
    - When the login verification service is unavailable or login settings are missing, returns
      HTTP 503 with a clear error instead of treating the caller as logged in or looping redirects.
    - Unauthenticated page requests are redirected (302) to BK_LOGIN_URL with c_url pointing back
      to the originally requested URL; API/AJAX requests receive HTTP 401 with login_url.
    """

    def __init__(self, get_response: GetResponse) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        if _is_exempt_path(request.path):
            return self.get_response(request)

        if getattr(request, AUTH_SERVICE_ERROR_ATTR, False):
            return self._service_unavailable_response(request)

        if getattr(request, "user", None) is not None and request.user.is_authenticated:
            return self.get_response(request)

        login_url = getattr(settings, "BK_LOGIN_URL", "").strip()
        if not login_url:
            return self._service_unavailable_response(request)

        redirect_url = build_login_redirect_url(login_url, request.build_absolute_uri())
        if _is_api_request(request):
            return JsonResponse(
                {
                    "code": "AUTHENTICATION_REQUIRED",
                    "detail": "请先登录蓝鲸账号后再访问。",
                    "login_url": redirect_url,
                },
                status=401,
            )

        return HttpResponseRedirect(redirect_url)

    @staticmethod
    def _service_unavailable_response(request: HttpRequest) -> HttpResponse:
        if _is_api_request(request):
            return JsonResponse(
                {
                    "code": "AUTH_SERVICE_UNAVAILABLE",
                    "detail": "蓝鲸登录服务暂时不可用，请稍后重试。",
                },
                status=503,
            )

        return render(request, "auth/login_unavailable.html", status=503)
