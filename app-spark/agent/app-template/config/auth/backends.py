"""Authentication backend wrapping bkpaas-auth to distinguish service outages from invalid cookies."""

import logging
from typing import Any

from bkpaas_auth.backends import DjangoAuthUserCompatibleBackend
from bkpaas_auth.core.exceptions import (
    AccessPermissionDenied,
    InvalidTokenCredentialsError,
    ResponseError,
    ServiceError,
)
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest

logger = logging.getLogger(__name__)

# Set on request when verifying the BlueKing login cookie failed due to an upstream outage or
# missing auth configuration rather than an invalid/expired cookie.
AUTH_SERVICE_ERROR_ATTR = "_bkauth_service_error"


class SparkBkAuthBackend(DjangoAuthUserCompatibleBackend):
    """Verify BlueKing login cookies and sync them to Django's auth.User table.

    Unlike UniversalAuthBackend, upstream outages (ServiceError) and missing auth settings
    (ImproperlyConfigured) are flagged on the request so BkLoginRequiredMiddleware returns HTTP 503
    instead of silently redirecting in a loop.
    """

    def authenticate(self, request: HttpRequest, auth_credentials: dict[str, Any] | None = None, **kwargs: Any) -> Any:
        if not auth_credentials:
            return None

        try:
            user_account = self.request_backend.request_user_account(**auth_credentials)
            bk_user = self._create_user_from_account(user_account)
        except AccessPermissionDenied:
            raise
        except (InvalidTokenCredentialsError, ResponseError) as exc:
            self._log_authentication_error(exc)
            return None
        except (ServiceError, ImproperlyConfigured, KeyError, ValueError) as exc:
            # Never log raw auth_credentials (bk_token / bk_ticket).
            logger.warning("BlueKing login service unavailable during authentication: %s", type(exc).__name__)
            setattr(request, AUTH_SERVICE_ERROR_ATTR, True)
            return None

        return self.connect_to_django_user(bk_user)
