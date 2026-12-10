"""Django project package configuration."""

from django.apps import AppConfig


class ProjectConfig(AppConfig):
    """应用启动就绪后挂接 bkpaas_auth 会话用户恢复补丁。"""

    name = "config"

    def ready(self) -> None:
        from django.conf import settings

        if settings.BKPAAS_ENVIRONMENT:
            # 补丁 Django AuthenticationMiddleware.get_user，使 bkpaas_auth 能从会话恢复用户而不重复验票。
            from bkpaas_auth.monkey import patch_middleware_get_user

            patch_middleware_get_user()
