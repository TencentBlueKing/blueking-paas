"""Django AppConfig that wires bkpaas-auth session user restoration."""

from django.apps import AppConfig


class AuthConfig(AppConfig):
    """Register bkpaas-auth's request-aware user loader on startup."""

    name = "config.auth"
    # Avoid colliding with django.contrib.auth's default "auth" label.
    label = "spark_auth"

    def ready(self) -> None:
        from bkpaas_auth.monkey import patch_middleware_get_user

        patch_middleware_get_user()
