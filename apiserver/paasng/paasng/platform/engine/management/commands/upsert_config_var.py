# -*- coding: utf-8 -*-
# TencentBlueKing is pleased to support the open source community by making
# 蓝鲸智云 - PaaS 平台 (BlueKing - PaaS System) available.
# Copyright (C) Tencent. All rights reserved.
# Licensed under the MIT License (the "License"); you may not use this file except
# in compliance with the License. You may obtain a copy of the License at
#
#     http://opensource.org/licenses/MIT
#
# Unless required by applicable law or agreed to in writing, software distributed under
# the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
# either express or implied. See the License for the specific language governing permissions and
# limitations under the License.
#
# We undertake not to change the open source license (MIT license) applicable
# to the current version of the project delivered to anyone in the future.

"""
A command for upserting an environment variable (ConfigVar) for an application module.
"""

from django.core.management.base import BaseCommand, CommandError

from paasng.platform.applications.models import Application, ModuleEnvironment
from paasng.platform.engine.constants import AppEnvName
from paasng.platform.engine.models.config_var import ENVIRONMENT_ID_FOR_GLOBAL, ConfigVar
from paasng.platform.modules.models import Module
from paasng.utils.validators import RE_CONFIG_VAR_KEY

ENV_GLOBAL = "global"
ENV_CHOICES = [AppEnvName.STAG.value, AppEnvName.PROD.value, ENV_GLOBAL]
MAX_KEY_LENGTH = 128
MAX_DESCRIPTION_LENGTH = 200


class Command(BaseCommand):
    """为应用模块添加或更新环境变量"""

    help = "Upsert an environment variable (ConfigVar) for an application module"

    def add_arguments(self, parser):
        parser.add_argument("--app-code", required=True, help="应用 code")
        parser.add_argument("--module", required=True, help="模块名称")
        parser.add_argument(
            "--env",
            required=True,
            choices=ENV_CHOICES,
            help="生效环境 (stag: 预发布环境, prod: 生产环境, global: 所有环境)",
        )
        parser.add_argument("--key", required=True, help="环境变量名")
        parser.add_argument("--value", required=True, help="环境变量值")
        parser.add_argument("--description", default=None, help="环境变量描述")
        parser.add_argument("--is-sensitive", action="store_true", help="是否为敏感变量")
        parser.add_argument("--overwrite", action="store_true", help="存在同名变量时是否覆盖")

    @staticmethod
    def _validate_inputs(key: str, value: str, description: str | None) -> None:
        if not RE_CONFIG_VAR_KEY.match(key):
            raise CommandError(
                f"Invalid key format: '{key}'. Key must start with an uppercase letter and consist of "
                "uppercase letters, digits, and underscores only."
            )
        if len(key) > MAX_KEY_LENGTH:
            raise CommandError(f"Key '{key}' exceeds max length of {MAX_KEY_LENGTH}.")
        if not value:
            raise CommandError("Value cannot be empty.")
        if description is not None and len(description) > MAX_DESCRIPTION_LENGTH:
            raise CommandError(f"Description exceeds max length of {MAX_DESCRIPTION_LENGTH}.")

    @staticmethod
    def _resolve_target(app_code: str, module_name: str, env_name: str) -> tuple[Module, bool, int]:
        try:
            application = Application.objects.get(code=app_code)
            module = application.get_module(module_name=module_name)
        except Application.DoesNotExist:
            raise CommandError(f"Application '{app_code}' does not exist.")
        except Module.DoesNotExist:
            raise CommandError(f"Module '{module_name}' does not exist in application '{app_code}'.")

        if env_name == ENV_GLOBAL:
            return module, True, ENVIRONMENT_ID_FOR_GLOBAL

        try:
            environment_id = module.envs.get(environment=env_name).pk
        except ModuleEnvironment.DoesNotExist:
            raise CommandError(f"Environment '{env_name}' does not exist in module '{app_code}/{module_name}'.")
        return module, False, environment_id

    def handle(self, app_code, module, env, key, value, description, is_sensitive, overwrite, *args, **options):
        self._validate_inputs(key, value, description)
        module_obj, is_global, environment_id = self._resolve_target(app_code, module, env)

        existing = ConfigVar.objects.filter(
            module=module_obj,
            is_global=is_global,
            environment_id=environment_id,
            key=key,
        ).first()

        if existing is None:
            ConfigVar.objects.create(
                module=module_obj,
                is_global=is_global,
                environment_id=environment_id,
                key=key,
                value=value,
                description=description or "",
                is_sensitive=is_sensitive,
                tenant_id=module_obj.tenant_id,
            )
            self.stdout.write(
                self.style.SUCCESS(
                    f"Successfully created environment variable '{key}' for {app_code}/{module} ({env})."
                )
            )
            return

        if not overwrite:
            self.stdout.write(
                f"Skipped environment variable '{key}' for {app_code}/{module} ({env}): "
                "already exists (pass --overwrite to update)."
            )
            return

        existing.value = value
        update_fields = ["value", "updated"]
        if description is not None:
            existing.description = description
            update_fields.append("description")
        if is_sensitive and not existing.is_sensitive:
            existing.is_sensitive = True
            update_fields.append("is_sensitive")
        existing.save(update_fields=update_fields)

        self.stdout.write(
            self.style.SUCCESS(f"Successfully updated environment variable '{key}' for {app_code}/{module} ({env}).")
        )
