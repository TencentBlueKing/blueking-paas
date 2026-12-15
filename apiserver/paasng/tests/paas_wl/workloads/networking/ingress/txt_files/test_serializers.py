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

from paas_wl.workloads.networking.ingress.models import TxtFile
from paas_wl.workloads.networking.ingress.txt_files.serializers import (
    MAX_CONTENT_BYTES,
    MAX_FILES_PER_ENV,
    TxtFileSLZ,
)

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])


HOST = "foo.example.com"


def make_slz(env, instance=None, **data):
    data = {"host": HOST, "path": "/verify.txt", "content": "abc", **data}
    return TxtFileSLZ(instance, data=data, context={"env": env, "served_hosts": [HOST, "bar.example.com"]})


@pytest.mark.parametrize(
    ("path", "valid"),
    [
        ("/MP_verify_a-B.1~x.txt", True),
        ("/verify.html", True),
        ("/google123.v1.html", True),
        ("/verify", True),
        ("/MP_verify_a-B_1~x", True),
        ("/", False),
        ("/.txt", False),
        ("/.html", False),
        ("/..txt", False),
        ("/.env", False),
        ("/verify.", False),
        ("/verify.js", False),
        ("/verify.htm", False),
        ("/a/verify.txt", False),
        ("/a/verify", False),
        ("/../verify.txt", False),
        ("/verify.txt?a=1", False),
    ],
)
def test_path(bk_stag_env, path, valid):
    assert make_slz(bk_stag_env, path=path).is_valid() is valid


def test_host_must_be_served(bk_stag_env):
    assert make_slz(bk_stag_env, host="other.example.com").is_valid() is False


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ("google-site-verification: google123.html", "google-site-verification: google123.html"),
        ("abc_1-2=3+4/5\r\ndef\n", "abc_1-2=3+4/5\ndef\n"),
        ("a" * MAX_CONTENT_BYTES, "a" * MAX_CONTENT_BYTES),
        ("price: $1", None),
        ('say "hi"', None),
        ("a'b", None),
        ("a\\b", None),
        ("a;b", None),
        ("a{b}", None),
        ("#comment", None),
        ("<script>alert(1)</script>", None),
        ("中文", None),
        ("a\tb", None),
        ("abc\x00", None),
        ("a" * (MAX_CONTENT_BYTES + 1), None),
    ],
)
def test_content(bk_stag_env, content, expected):
    slz = make_slz(bk_stag_env, content=content)
    assert slz.is_valid() is (expected is not None)
    if expected is not None:
        assert slz.validated_data["content"] == expected


def test_env_constraints(bk_stag_env):
    txt_file = TxtFile.objects.create(environment_id=bk_stag_env.id, host=HOST, path="/verify.txt", content="abc")
    assert make_slz(bk_stag_env).is_valid() is False
    # nginx matches the path case-insensitively
    assert make_slz(bk_stag_env, path="/VERIFY.txt").is_valid() is False
    assert make_slz(bk_stag_env, instance=txt_file).is_valid() is True
    # The same path is allowed on another host
    assert make_slz(bk_stag_env, host="bar.example.com").is_valid() is True

    TxtFile.objects.bulk_create(
        [
            TxtFile(environment_id=bk_stag_env.id, host=HOST, path=f"/{i}.txt", content="abc")
            for i in range(MAX_FILES_PER_ENV - 1)
        ]
    )
    assert make_slz(bk_stag_env, path="/new.txt").is_valid() is False
