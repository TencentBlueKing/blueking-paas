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
from pytest_django.fixtures import SettingsWrapper

from paas_wl.workloads.networking.ingress.models import TxtFile
from paas_wl.workloads.networking.ingress.txt_files.serializers import MAX_FILES_PER_ENV
from paas_wl.workloads.networking.ingress.txt_files.sync import TxtFileHostNotServed
from paasng.platform.modules.constants import ExposedURLType

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])


@pytest.fixture()
def url(bk_cnative_app, bk_module) -> str:
    """Return the txt files API endpoint for the staging environment"""
    return f"/api/bkapps/applications/{bk_cnative_app.code}/modules/{bk_module.name}/envs/stag/txt_files/"


VIEWS_MODULE = "paas_wl.workloads.networking.ingress.txt_files.views"
HOST = "foo.example.com"


@pytest.fixture(autouse=True)
def _served_hosts():
    """Mock the live addresses of the environment"""
    with mock.patch(f"{VIEWS_MODULE}.get_served_hosts", return_value=[HOST]):
        yield


@pytest.fixture(autouse=True)
def _enable_txt_files(settings: SettingsWrapper, bk_module) -> None:
    """Enable domain txt verification feature flag and configure module to use sub-domains"""
    settings.ENABLE_DOMAIN_TXT_VERIFICATION = True
    bk_module.exposed_url_type = ExposedURLType.SUBDOMAIN
    bk_module.save(update_fields=["exposed_url_type"])


@mock.patch(f"{VIEWS_MODULE}.sync_txt_file_ingresses")
def test_create_and_list(mocked_sync, api_client, bk_user, bk_stag_env, url):
    resp = api_client.post(url, data={"host": HOST, "path": "/verify.txt", "content": "abc"})
    assert resp.status_code == 201
    assert resp.data["operator"] == bk_user.username
    # The saved file is required to be mounted
    env, saved_file = mocked_sync.call_args.args
    assert env == bk_stag_env
    assert (saved_file.host, saved_file.path) == (HOST, "/verify.txt")

    resp = api_client.get(url)
    assert [(f["host"], f["path"]) for f in resp.data["files"]] == [(HOST, "/verify.txt")]


@pytest.mark.parametrize(
    ("sync_error", "code"),
    [
        (RuntimeError("boom"), "SYNC_TXT_FILE_FAILED"),
        # The operator hasn't generated the Ingress of the host yet
        (TxtFileHostNotServed(HOST), "TXT_FILE_HOST_NOT_READY"),
    ],
)
def test_rollback_when_sync_failed(api_client, bk_stag_env, url, sync_error, code):
    with mock.patch(f"{VIEWS_MODULE}.sync_txt_file_ingresses", side_effect=sync_error):
        resp = api_client.post(url, data={"host": HOST, "path": "/verify.txt", "content": "abc"})
    assert resp.status_code == 400
    assert resp.data["code"] == code
    assert not TxtFile.objects.filter(environment_id=bk_stag_env.id).exists()


@pytest.mark.parametrize("reason", ["feature_disabled", "subpath_module"])
def test_unsupported(api_client, settings: SettingsWrapper, bk_module, bk_stag_env, url, reason):
    if reason == "feature_disabled":
        settings.ENABLE_DOMAIN_TXT_VERIFICATION = False
    else:
        bk_module.exposed_url_type = ExposedURLType.SUBPATH
        bk_module.save(update_fields=["exposed_url_type"])

    resp = api_client.get(url)
    assert resp.status_code == 200
    assert resp.data["supported"] is False
    assert resp.data["hosts"] == []

    resp = api_client.post(url, data={"host": HOST, "path": "/verify.txt", "content": "abc"})
    assert resp.status_code == 400
    assert resp.data["code"] == "TXT_FILE_UNSUPPORTED_IN_ENV"
    assert not TxtFile.objects.filter(environment_id=bk_stag_env.id).exists()


@mock.patch(f"{VIEWS_MODULE}.sync_txt_file_ingresses")
def test_max_files_limit(mocked_sync, api_client, bk_stag_env, url):
    for i in range(MAX_FILES_PER_ENV):
        resp = api_client.post(url, data={"host": HOST, "path": f"/verify-{i}.txt", "content": "abc"})
        assert resp.status_code == 201

    resp = api_client.post(url, data={"host": HOST, "path": "/overflow.txt", "content": "abc"})
    assert resp.status_code == 400
    assert TxtFile.objects.filter(environment_id=bk_stag_env.id).count() == MAX_FILES_PER_ENV


def test_frontend_feature_flag(api_client):
    resp = api_client.get("/api/platform/frontend_features/")
    assert resp.status_code == 200
    assert resp.data["DOMAIN_TXT_VERIFICATION"] is True
