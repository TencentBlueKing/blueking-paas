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
from unittest import mock

import pytest
from django.core.management import call_command

from paasng.accessories.publish.market.constant import AppType
from paasng.accessories.publish.market.models import ApplicationExtraInfo, Product, Tag

pytestmark = pytest.mark.django_db


@pytest.fixture()
def old_tag() -> Tag:
    return Tag.objects.create(name="old-tag")


@pytest.fixture()
def new_tag() -> Tag:
    return Tag.objects.create(name="new-tag")


@pytest.fixture()
def make_product(bk_app):
    def _make(tag: Tag | None = None) -> Product:
        return Product.objects.create(
            application=bk_app,
            code=bk_app.code,
            tag=tag,
            type=AppType.PAAS_APP.value,
            tenant_id=bk_app.tenant_id,
        )

    return _make


class TestMigrateProductTags:
    def test_skip_empty_product_tag(self, make_product, new_tag):
        """Product.tag 为空时跳过, 不清空已有分类"""
        product = make_product()
        ApplicationExtraInfo.objects.create(
            application=product.application, tag=new_tag, tenant_id=product.application.tenant_id
        )

        call_command("migrate_product_tags", "--dry-run", "false", stdout=StringIO())

        assert ApplicationExtraInfo.objects.get(application=product.application).tag_id == new_tag.id

    def test_not_overwrite_existing_tag(self, make_product, old_tag, new_tag):
        """ApplicationExtraInfo 已有分类时, 不用旧分类覆盖"""
        product = make_product(old_tag)
        ApplicationExtraInfo.objects.create(
            application=product.application, tag=new_tag, tenant_id=product.application.tenant_id
        )

        call_command("migrate_product_tags", "--dry-run", "false", stdout=StringIO())

        assert ApplicationExtraInfo.objects.get(application=product.application).tag_id == new_tag.id

    def test_fill_missing_extra_info(self, make_product, old_tag):
        """缺少 ApplicationExtraInfo 时补写, 默认 dry-run 不写库"""
        product = make_product(old_tag)

        call_command("migrate_product_tags", stdout=StringIO())
        assert not ApplicationExtraInfo.objects.filter(application=product.application).exists()

        call_command("migrate_product_tags", "--dry-run", "false", stdout=StringIO())
        assert ApplicationExtraInfo.objects.get(application=product.application).tag_id == old_tag.id

    def test_fill_empty_extra_info_tag(self, make_product, old_tag):
        """ApplicationExtraInfo 存在但分类为空时补写"""
        product = make_product(old_tag)
        ApplicationExtraInfo.objects.create(
            application=product.application, tag=None, tenant_id=product.application.tenant_id
        )

        call_command("migrate_product_tags", "--dry-run", "false", stdout=StringIO())

        assert ApplicationExtraInfo.objects.get(application=product.application).tag_id == old_tag.id

    def test_not_overwrite_tag_set_after_empty_check(self, make_product, old_tag, new_tag):
        """空值检查之后另一写入方设置分类, 迁移不应覆盖"""
        product = make_product(old_tag)
        ApplicationExtraInfo.objects.create(
            application=product.application, tag=None, tenant_id=product.application.tenant_id
        )

        original_get_or_create = ApplicationExtraInfo.objects.get_or_create

        def interleaved_get_or_create(*args, **kwargs):
            ApplicationExtraInfo.objects.filter(application=product.application).update(tag_id=new_tag.id)
            return original_get_or_create(*args, **kwargs)

        stdout = StringIO()
        with mock.patch.object(ApplicationExtraInfo.objects, "get_or_create", side_effect=interleaved_get_or_create):
            call_command("migrate_product_tags", "--dry-run", "false", stdout=stdout)

        assert ApplicationExtraInfo.objects.get(application=product.application).tag_id == new_tag.id
        assert "skipped_existing_tag=1" in stdout.getvalue()
