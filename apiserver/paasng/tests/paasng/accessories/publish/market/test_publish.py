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

from unittest import mock

import pytest
from django_dynamic_fixture import G

from paasng.accessories.publish.market.models import ApplicationExtraInfo, Product, Tag
from paasng.accessories.publish.market.protections import AppPublishPreparer
from paasng.platform.engine.constants import JobStatus
from tests.paasng.platform.engine.setup_utils import create_fake_deployment

pytestmark = pytest.mark.django_db


def test_create_default_product(bk_app):
    product = Product.objects.create_default_product(bk_app)
    assert product == bk_app.get_product()


def test_create_default_product_does_not_overwrite_existing_tag(bk_app):
    parent = Tag.objects.create(name="parent")
    selected_tag = Tag.objects.create(name="selected", parent=parent)
    default_tag = Tag.objects.create(name="default", parent=parent)
    ApplicationExtraInfo.objects.create(application=bk_app, tag=selected_tag, tenant_id=bk_app.tenant_id)

    Product.objects.create_default_product(bk_app)

    extra_info = ApplicationExtraInfo.objects.get(application=bk_app)
    assert extra_info.tag_id == selected_tag.id
    assert extra_info.tag_id != default_tag.id


def test_create_default_product_not_overwrite_tag_set_after_empty_check(bk_app):
    selected_tag = Tag.objects.create(name="selected")
    default_tag = Tag.objects.create(name="default")
    ApplicationExtraInfo.objects.create(application=bk_app, tag=None, tenant_id=bk_app.tenant_id)

    original_get_or_create = ApplicationExtraInfo.objects.get_or_create

    def interleaved_get_or_create(*args, **kwargs):
        ApplicationExtraInfo.objects.filter(application=bk_app).update(tag_id=selected_tag.id)
        return original_get_or_create(*args, **kwargs)

    with mock.patch.object(ApplicationExtraInfo.objects, "get_or_create", side_effect=interleaved_get_or_create):
        Product.objects.create_default_product(bk_app)

    extra_info = ApplicationExtraInfo.objects.get(application=bk_app)
    assert extra_info.tag_id == selected_tag.id
    assert extra_info.tag_id != default_tag.id


@pytest.fixture(autouse=True)
def _setup_deployed_statuses():
    """Set up the deployed statuses of the application, use false result by default."""
    with mock.patch("paasng.accessories.publish.market.protections.env_is_deployed", return_value=False):
        yield


@pytest.fixture()
def _with_all_deployed():
    """Make sure the application has completed deployment in all environments."""
    with mock.patch("paasng.accessories.publish.market.protections.env_is_deployed", return_value=True):
        yield


class TestAppPublishPreparer:
    """Test cases for AppPublishPreparer"""

    app_extra_fields = {"source_init_template": "dj18_with_auth"}

    def test_fresh_app(self, bk_app):
        preparer = AppPublishPreparer(bk_app)
        status = preparer.perform()
        action_names = [item.action_name for item in status.failed_conditions]

        assert status.activated
        assert "fill_product_info" in action_names
        assert "deploy_prod_env" in action_names

    def test_app_with_product(self, bk_app):
        _ = G(Product, application=bk_app)
        preparer = AppPublishPreparer(bk_app)
        status = preparer.perform()
        action_names = [item.action_name for item in status.failed_conditions]

        assert status.activated
        assert "fill_product_info" not in action_names
        assert "deploy_prod_env" in action_names

    @pytest.mark.usefixtures("_with_all_deployed")
    def test_app_with_product_prod_env(self, bk_app, bk_module):
        _ = G(Product, application=bk_app)
        deployment = create_fake_deployment(bk_module)
        deployment.status = JobStatus.SUCCESSFUL.value
        deployment.save()

        preparer = AppPublishPreparer(bk_app)
        status = preparer.perform()
        assert not status.activated
