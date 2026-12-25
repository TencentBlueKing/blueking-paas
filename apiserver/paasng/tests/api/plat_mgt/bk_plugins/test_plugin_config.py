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

import pytest
from django.urls import reverse
from rest_framework import status

from paasng.bk_plugins.bk_plugins.models import BkPluginDistributor, BkPluginTag

pytestmark = pytest.mark.django_db


class TestBkPluginTagViewSet:
    """测试平台管理 - 插件分类配置 API"""

    list_url = reverse("plat_mgt.bk_plugins.tags.list_create")

    @staticmethod
    def detail_url(pk: int) -> str:
        return reverse("plat_mgt.bk_plugins.tags.retrieve_update_destroy", kwargs={"pk": pk})

    @pytest.fixture
    def sample_tag(self) -> BkPluginTag:
        return BkPluginTag.objects.create(name="测试分类", code_name="TEST_TAG", priority=10)

    def test_list_and_retrieve(self, plat_mgt_api_client, sample_tag):
        resp = plat_mgt_api_client.get(self.list_url)
        assert resp.status_code == status.HTTP_200_OK
        assert {"id": sample_tag.id, "name": "测试分类", "code_name": "TEST_TAG", "priority": 10} in resp.data

        resp = plat_mgt_api_client.get(self.detail_url(sample_tag.id))
        assert resp.status_code == status.HTTP_200_OK
        assert resp.data["code_name"] == sample_tag.code_name

    def test_create(self, plat_mgt_api_client):
        resp = plat_mgt_api_client.post(self.list_url, data={"name": "新分类", "code_name": "NEW_TAG", "priority": 5})
        assert resp.status_code == status.HTTP_201_CREATED

        tag = BkPluginTag.objects.get(code_name="NEW_TAG")
        assert (tag.name, tag.priority) == ("新分类", 5)

    @pytest.mark.parametrize(
        ("data", "expected_field"),
        [
            ({"name": "测试分类", "code_name": "OTHER_TAG"}, "name"),
            ({"name": "另分类", "code_name": "TEST_TAG"}, "code_name"),
            ({"name": "新分类", "code_name": "NEW_TAG"}, "priority"),
            ({}, "name"),
        ],
    )
    def test_create_invalid(self, plat_mgt_api_client, sample_tag, data, expected_field):
        resp = plat_mgt_api_client.post(self.list_url, data=data)
        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert resp.data["code"] == "VALIDATION_ERROR"
        assert expected_field in resp.data["fields_detail"]

    def test_update(self, plat_mgt_api_client, sample_tag):
        resp = plat_mgt_api_client.put(
            self.detail_url(sample_tag.id), data={"name": "更新分类", "code_name": "UPDATED_TAG", "priority": 3}
        )
        assert resp.status_code == status.HTTP_204_NO_CONTENT

        sample_tag.refresh_from_db()
        assert (sample_tag.name, sample_tag.code_name, sample_tag.priority) == ("更新分类", "UPDATED_TAG", 3)

    def test_update_self_code_name_is_allowed(self, plat_mgt_api_client, sample_tag):
        """更新时使用自身英文名称不算冲突"""
        resp = plat_mgt_api_client.put(
            self.detail_url(sample_tag.id),
            data={"name": "更新分类", "code_name": sample_tag.code_name, "priority": 10},
        )
        assert resp.status_code == status.HTTP_204_NO_CONTENT

        sample_tag.refresh_from_db()
        assert (sample_tag.name, sample_tag.code_name, sample_tag.priority) == ("更新分类", "TEST_TAG", 10)

    def test_destroy(self, plat_mgt_api_client, sample_tag):
        pk = sample_tag.id
        resp = plat_mgt_api_client.delete(self.detail_url(pk))
        assert resp.status_code == status.HTTP_204_NO_CONTENT
        assert not BkPluginTag.objects.filter(pk=pk).exists()


class TestBkPluginDistributorViewSet:
    """测试平台管理 - 插件使用方配置 API"""

    list_url = reverse("plat_mgt.bk_plugins.distributors.list_create")

    @staticmethod
    def detail_url(pk: int) -> str:
        return reverse("plat_mgt.bk_plugins.distributors.retrieve_update_destroy", kwargs={"pk": pk})

    @pytest.fixture
    def sample_distributor(self) -> BkPluginDistributor:
        return BkPluginDistributor.objects.create(
            name="测试使用方", code_name="TEST_DIST", bk_app_code="test_app", introduction="简介"
        )

    def test_list_and_retrieve(self, plat_mgt_api_client, sample_distributor):
        resp = plat_mgt_api_client.get(self.list_url)
        assert resp.status_code == status.HTTP_200_OK
        assert resp.data == [
            {
                "id": sample_distributor.id,
                "name": "测试使用方",
                "code_name": "TEST_DIST",
                "bk_app_code": "test_app",
                "introduction": "简介",
            }
        ]

        resp = plat_mgt_api_client.get(self.detail_url(sample_distributor.id))
        assert resp.status_code == status.HTTP_200_OK
        assert resp.data["code_name"] == sample_distributor.code_name

    def test_create_without_introduction(self, plat_mgt_api_client):
        resp = plat_mgt_api_client.post(
            self.list_url, data={"name": "新使用方", "code_name": "NEW_DIST", "bk_app_code": "new_app"}
        )
        assert resp.status_code == status.HTTP_201_CREATED

        dist = BkPluginDistributor.objects.get(code_name="NEW_DIST")
        assert (dist.name, dist.bk_app_code, dist.introduction) == ("新使用方", "new_app", None)

    @pytest.mark.parametrize(
        ("data", "expected_field"),
        [
            ({"name": "测试使用方", "code_name": "OTHER_DIST", "bk_app_code": "other_app"}, "name"),
            ({"name": "另使用方", "code_name": "TEST_DIST", "bk_app_code": "other_app"}, "code_name"),
            ({"name": "另使用方", "code_name": "OTHER_DIST", "bk_app_code": "test_app"}, "bk_app_code"),
            ({"name": "缺字段", "code_name": "OTHER_DIST"}, "bk_app_code"),
        ],
    )
    def test_create_invalid(self, plat_mgt_api_client, sample_distributor, data, expected_field):
        resp = plat_mgt_api_client.post(self.list_url, data=data)
        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert expected_field in resp.data["fields_detail"]

    def test_update(self, plat_mgt_api_client, sample_distributor):
        data = {
            "name": "更新使用方",
            "code_name": "UPDATED_DIST",
            "bk_app_code": "updated_app",
            "introduction": "更新简介",
        }
        resp = plat_mgt_api_client.put(self.detail_url(sample_distributor.id), data=data)
        assert resp.status_code == status.HTTP_204_NO_CONTENT

        sample_distributor.refresh_from_db()
        assert (
            sample_distributor.name,
            sample_distributor.code_name,
            sample_distributor.bk_app_code,
            sample_distributor.introduction,
        ) == ("更新使用方", "UPDATED_DIST", "updated_app", "更新简介")

    def test_update_resets_omitted_optional_fields(self, plat_mgt_api_client, sample_distributor):
        """更新时使用自身英文标识不算冲突"""
        data = {"name": "更新使用方", "code_name": sample_distributor.code_name, "bk_app_code": "test_app"}
        resp = plat_mgt_api_client.put(self.detail_url(sample_distributor.id), data=data)
        assert resp.status_code == status.HTTP_204_NO_CONTENT

        sample_distributor.refresh_from_db()
        assert (sample_distributor.name, sample_distributor.introduction) == ("更新使用方", None)

    def test_destroy(self, plat_mgt_api_client, sample_distributor):
        pk = sample_distributor.id
        resp = plat_mgt_api_client.delete(self.detail_url(pk))
        assert resp.status_code == status.HTTP_204_NO_CONTENT
        assert not BkPluginDistributor.objects.filter(pk=pk).exists()
