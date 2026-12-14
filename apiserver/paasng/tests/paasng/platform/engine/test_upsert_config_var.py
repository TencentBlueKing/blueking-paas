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

from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from paasng.platform.engine.constants import ConfigVarEnvName
from paasng.platform.engine.models.config_var import ENVIRONMENT_ID_FOR_GLOBAL, ConfigVar

pytestmark = pytest.mark.django_db


class TestUpsertConfigVarCommand:
    @pytest.mark.parametrize(
        ("env_name", "expected_env_name", "expected_is_global"),
        [
            ("stag", ConfigVarEnvName.STAG.value, False),
            ("prod", ConfigVarEnvName.PROD.value, False),
            ("global", ConfigVarEnvName.GLOBAL.value, True),
        ],
    )
    def test_create_for_each_env(self, bk_app, bk_module, env_name, expected_env_name, expected_is_global):
        out = StringIO()
        call_command(
            "upsert_config_var",
            app_code=bk_app.code,
            module=bk_module.name,
            env=env_name,
            key="FOO_BAR",
            value="secret-val",
            description="test desc",
            is_sensitive=True,
            stdout=out,
        )

        var = ConfigVar.objects.get(module=bk_module, key="FOO_BAR")
        assert var.value == "secret-val"
        assert var.description == "test desc"
        assert var.is_sensitive is True
        assert var.is_global is expected_is_global
        assert var.environment_name == expected_env_name
        assert var.tenant_id == bk_module.tenant_id
        if expected_is_global:
            assert var.environment_id == ENVIRONMENT_ID_FOR_GLOBAL
        assert "secret-val" not in out.getvalue()

    def test_skip_existing_without_overwrite(self, bk_app, bk_module):
        call_command(
            "upsert_config_var",
            app_code=bk_app.code,
            module=bk_module.name,
            env="prod",
            key="APP_KEY",
            value="old-val",
            description="old desc",
        )
        out = StringIO()
        call_command(
            "upsert_config_var",
            app_code=bk_app.code,
            module=bk_module.name,
            env="prod",
            key="APP_KEY",
            value="new-val",
            stdout=out,
        )

        var = ConfigVar.objects.get(module=bk_module, key="APP_KEY")
        assert var.value == "old-val"
        assert var.description == "old desc"
        assert "Skipped" in out.getvalue()

    def test_overwrite_existing(self, bk_app, bk_module):
        call_command(
            "upsert_config_var",
            app_code=bk_app.code,
            module=bk_module.name,
            env="global",
            key="APP_KEY",
            value="v1",
            description="keep me",
            is_sensitive=True,
        )
        # Overwrite value without passing description / is_sensitive -> keep existing metadata
        call_command(
            "upsert_config_var",
            app_code=bk_app.code,
            module=bk_module.name,
            env="global",
            key="APP_KEY",
            value="v2",
            overwrite=True,
        )
        var = ConfigVar.objects.get(module=bk_module, key="APP_KEY")
        assert var.value == "v2"
        assert var.description == "keep me"
        assert var.is_sensitive is True

        # Overwrite with explicit description
        call_command(
            "upsert_config_var",
            app_code=bk_app.code,
            module=bk_module.name,
            env="global",
            key="APP_KEY",
            value="v3",
            description="new desc",
            overwrite=True,
        )
        var.refresh_from_db()
        assert var.value == "v3"
        assert var.description == "new desc"

    def test_overwrite_upgrades_is_sensitive(self, bk_app, bk_module):
        call_command(
            "upsert_config_var",
            app_code=bk_app.code,
            module=bk_module.name,
            env="stag",
            key="TOKEN",
            value="v1",
        )
        call_command(
            "upsert_config_var",
            app_code=bk_app.code,
            module=bk_module.name,
            env="stag",
            key="TOKEN",
            value="v2",
            is_sensitive=True,
            overwrite=True,
        )
        var = ConfigVar.objects.get(module=bk_module, key="TOKEN")
        assert var.value == "v2"
        assert var.is_sensitive is True

    @pytest.mark.parametrize(
        ("overrides", "match"),
        [
            ({"key": "invalid_key"}, "Invalid key format"),
            ({"key": "A" * 129}, "exceeds max length"),
            ({"value": ""}, "Value cannot be empty"),
            ({"description": "d" * 201}, "Description exceeds max length"),
            ({"app_code": "not-exist-app"}, "Application .* does not exist"),
            ({"module": "not-exist-mod"}, "Module .* does not exist"),
        ],
    )
    def test_validation_errors(self, bk_app, bk_module, overrides, match):
        kwargs = {
            "app_code": bk_app.code,
            "module": bk_module.name,
            "env": "prod",
            "key": "VALID_KEY",
            "value": "val",
            **overrides,
        }
        with pytest.raises(CommandError, match=match):
            call_command("upsert_config_var", **kwargs)
