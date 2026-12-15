"""Root URL configuration for the workspace application."""

from django.contrib import admin
from django.contrib.auth.decorators import login_not_required
from django.http import HttpRequest, HttpResponse
from django.urls import path


@login_not_required
def ping(_request: HttpRequest) -> HttpResponse:
    """Anonymous liveness endpoint."""
    return HttpResponse("pong", content_type="text/plain")


urlpatterns = [
    path("ping", ping, name="ping"),
    path("admin/", admin.site.urls),
]
