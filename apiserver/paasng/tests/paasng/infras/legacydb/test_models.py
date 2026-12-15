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

import importlib
import sys
from typing import Any
from unittest import mock

import pytest
from sqlalchemy import Column, Integer, String, create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

from paasng.core.core.storages.sqlalchemy import legacy_db

Base: Any = declarative_base()


class FakeLApplication(Base):
    __tablename__ = "paas_app"

    id = Column(Integer, primary_key=True)
    code = Column(String(64), unique=True, nullable=False)
    is_saas = Column(Integer, default=0, nullable=False)
    from_paasv3 = Column(Integer, default=0, nullable=False)


@pytest.mark.parametrize(
    ("sql_filters", "allowed_manage_smart", "expected_codes"),
    [
        ("paas_app.code IN ('my-app', 'my-v3-app')", False, {"my-app"}),
        ("1 = 0", False, set()),
        (None, False, set()),
        ("paas_app.code = 'my-app'", True, {"my-app", "smart-app"}),
    ],
)
def test_get_v2_application_by_developer(sql_filters, allowed_manage_smart, expected_codes):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    session.add_all(
        [
            FakeLApplication(id=1, code="my-app", is_saas=0, from_paasv3=0),
            FakeLApplication(id=2, code="other-app", is_saas=0, from_paasv3=0),
            FakeLApplication(id=3, code="smart-app", is_saas=1, from_paasv3=0),
            FakeLApplication(id=4, code="my-v3-app", is_saas=0, from_paasv3=1),
        ]
    )
    session.commit()

    mod_name = "paasng.infras.legacydb.models"
    preloaded = mod_name in sys.modules
    mock_perm = mock.MagicMock(
        app_filters=mock.MagicMock(return_value=sql_filters),
        allowed_manage_smart=mock.MagicMock(return_value=allowed_manage_smart),
    )
    try:
        with mock.patch.object(legacy_db, "get_model", return_value=FakeLApplication):
            legacy_models = importlib.import_module(mod_name)
        with (
            mock.patch.object(legacy_models, "LApplication", FakeLApplication),
            mock.patch.object(legacy_models, "Permission", return_value=mock_perm),
        ):
            apps = legacy_models.get_v2_application_by_developer("alice", session=session)
        assert {app.code for app in apps} == expected_codes
    finally:
        session.close()
        engine.dispose()
        if not preloaded:
            sys.modules.pop(mod_name, None)
