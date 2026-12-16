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

from typing import Iterator
from unittest import mock

import pytest
from django_dynamic_fixture import G

from paasng.accessories.servicehub.binding_policy.manager import SvcBindingPolicyManager
from paasng.accessories.servicehub.db_service import (
    ensure_db_service_bound,
    ensure_service_bound_by_name,
    get_db_service,
)
from paasng.accessories.servicehub.exceptions import ServiceDisallowedError, ServiceObjNotFound
from paasng.accessories.servicehub.manager import mixed_service_mgr
from paasng.accessories.servicehub.services import ServiceObj
from paasng.accessories.servicehub.sharing import ServiceSharingManager
from paasng.accessories.services.models import Plan, Service, ServiceCategory
from paasng.platform.modules.models import Module
from tests.utils.basic import generate_random_string
from tests.utils.helpers import initialize_module
from tests.utils.mocks.services import provision_with_credentials

pytestmark = pytest.mark.django_db(databases=["default", "workloads"])


@pytest.fixture()
def db_service(bk_app) -> Iterator[ServiceObj]:
    """A local DB service with 2 plans, the first plan is allowed for all modules.

    A random name is registered as the only DB service name, so that services stored by
    other tests won't be picked up.
    """
    service = G(Service, name=generate_random_string(), category=G(ServiceCategory), logo_b64="dummy")
    G(Plan, name="plan-1", service=service)
    G(Plan, name="plan-2", service=service)
    svc = mixed_service_mgr.get(service.uuid)
    plan1 = next(p for p in svc.get_plans() if p.name == "plan-1")
    SvcBindingPolicyManager(svc, bk_app.tenant_id).set_uniform(plans=[plan1.uuid])
    with mock.patch("paasng.accessories.servicehub.db_service.DB_SERVICE_NAMES", ("not-registered", service.name)):
        yield svc


class TestGetDBService:
    def test_first_registered(self, db_service):
        assert get_db_service() == db_service

    def test_not_registered(self):
        with (
            mock.patch("paasng.accessories.servicehub.db_service.DB_SERVICE_NAMES", ("not-registered",)),
            pytest.raises(ServiceObjNotFound),
        ):
            get_db_service()


class TestEnsureServiceBoundByName:
    def test_bind(self, db_service, bk_module, bk_stag_env):
        ensure_service_bound_by_name(bk_module, db_service.name)

        assert mixed_service_mgr.module_is_bound_with(db_service, bk_module)
        rels = list(mixed_service_mgr.list_all_rels(bk_stag_env.engine_app, db_service.uuid))
        assert [rel.get_plan().name for rel in rels] == ["plan-1"]

    def test_not_registered(self, bk_module):
        with pytest.raises(ServiceObjNotFound):
            ensure_service_bound_by_name(bk_module, "not-registered")


class TestEnsureDBServiceBound:
    def test_bind(self, db_service, bk_module, bk_stag_env):
        ensure_db_service_bound(bk_module)

        assert mixed_service_mgr.module_is_bound_with(db_service, bk_module)
        rels = list(mixed_service_mgr.list_all_rels(bk_stag_env.engine_app, db_service.uuid))
        assert [rel.get_plan().name for rel in rels] == ["plan-1"]

    def test_already_bound(self, db_service, bk_module, bk_stag_env):
        """已绑定时不重复绑定，也不更换已分配的实例。"""
        ensure_db_service_bound(bk_module)
        rel_pks = {rel.db_obj.pk for rel in mixed_service_mgr.list_all_rels(bk_stag_env.engine_app, db_service.uuid)}

        ensure_db_service_bound(bk_module)

        rels = list(mixed_service_mgr.list_all_rels(bk_stag_env.engine_app, db_service.uuid))
        assert {rel.db_obj.pk for rel in rels} == rel_pks

    def test_already_shared(self, db_service, bk_app, bk_module):
        """模块已共享其他模块的实例时不再绑定。"""
        ref_module = Module.objects.create(
            region=bk_app.region, application=bk_app, name="ref", creator=bk_app.creator, tenant_id=bk_app.tenant_id
        )
        initialize_module(ref_module)
        provision_with_credentials(ref_module, db_service, credentials={"MYSQL_HOST": "127.0.0.1"})
        ServiceSharingManager(bk_module).create(db_service, ref_module)

        ensure_db_service_bound(bk_module)

        assert not mixed_service_mgr.module_is_bound_with(db_service, bk_module)

    def test_disallowed(self, db_service, bk_module):
        with (
            mock.patch("paasng.accessories.servicehub.manager.is_service_disallowed", return_value=True),
            pytest.raises(ServiceDisallowedError),
        ):
            ensure_db_service_bound(bk_module)
