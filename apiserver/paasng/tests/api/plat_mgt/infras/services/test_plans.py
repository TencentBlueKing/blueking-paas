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

import json

import pytest
from django.urls import reverse
from django_dynamic_fixture import G
from rest_framework import status

from paasng.accessories.services.models import Plan, Service, ServiceCategory
from paasng.core.tenant.user import DEFAULT_TENANT_ID
from paasng.misc.audit.constants import OperationEnum, OperationTarget
from paasng.misc.audit.models import AdminOperationRecord
from paasng.plat_mgt.infras.services.views.plans import _to_audit_data
from paasng.utils.masked_curlify import MASKED_CONTENT

pytestmark = pytest.mark.django_db


class TestUpdatePlan:
    """平台管理-更新增强服务方案"""

    @pytest.fixture()
    def plan(self) -> Plan:
        service = G(Service, name="mysql", category=G(ServiceCategory), logo_b64="dummy")
        return G(
            Plan,
            name="default",
            service=service,
            config=json.dumps({"host": "127.0.0.1"}),
            tenant_id=DEFAULT_TENANT_ID,
        )

    def _update(self, client, plan: Plan, data: dict):
        url = reverse(
            "plat_mgt.infras.services.plans.detail",
            kwargs={"service_id": plan.service.uuid, "tenant_id": plan.tenant_id, "plan_id": plan.uuid},
        )
        return client.put(url, data=data, format="json")

    def test_keep_config_when_absent(self, plat_mgt_api_client, plan):
        """请求中不提供 config（如列表页编辑侧栏只修改名称、简介、可见性）时，应保留原有方案配置"""
        resp = self._update(
            plat_mgt_api_client, plan, {"name": "new-name", "description": "new-desc", "is_active": False}
        )
        assert resp.status_code == status.HTTP_204_NO_CONTENT

        plan.refresh_from_db()
        assert plan.name == "new-name"
        assert plan.is_active is False
        assert json.loads(plan.config) == {"host": "127.0.0.1"}

    def test_update_config(self, plat_mgt_api_client, plan):
        """请求中提供 config 时，应使用新值覆盖原有方案配置"""
        resp = self._update(
            plat_mgt_api_client,
            plan,
            {"name": "default", "description": "desc", "is_active": True, "config": {"host": "10.0.0.1"}},
        )
        assert resp.status_code == status.HTTP_204_NO_CONTENT

        plan.refresh_from_db()
        assert json.loads(plan.config) == {"host": "10.0.0.1"}


class TestPlanAuditDesensitize:
    """平台管理-增强服务方案审计日志脱敏"""

    @pytest.fixture()
    def service(self) -> Service:
        return G(Service, name="mysql", category=G(ServiceCategory), logo_b64="dummy")

    def test_create_masks_password_in_audit_record(self, plat_mgt_api_client, service):
        """创建方案时，审计日志中的密码和 TLS 私钥应脱敏，数据库仍保存真实配置"""
        url = reverse(
            "plat_mgt.infras.services.tenants.plans.bulk",
            kwargs={"service_id": service.uuid, "tenant_id": DEFAULT_TENANT_ID},
        )
        resp = plat_mgt_api_client.post(
            url,
            data={
                "name": "plan-with-secret",
                "description": "desc",
                "is_active": True,
                "config": {
                    "host": "10.0.0.1",
                    "port": 3306,
                    "user": "root",
                    "password": "plain-secret-password",
                    "auth_ip_list": ["%"],
                    "tls": {"ca": "ca-content", "cert": "cert-content", "key": "tls-private-key"},
                },
            },
            format="json",
        )
        assert resp.status_code == status.HTTP_201_CREATED

        plan = Plan.objects.get(service=service, name="plan-with-secret")
        assert json.loads(plan.config)["password"] == "plain-secret-password"

        record = AdminOperationRecord.objects.filter(
            target=OperationTarget.ADDON_PLAN, operation=OperationEnum.CREATE
        ).latest("created")
        audit_config = record.data_after["data"]["config"]
        assert audit_config["password"] == MASKED_CONTENT
        assert audit_config["tls"]["key"] == MASKED_CONTENT
        assert audit_config["tls"]["ca"] == "ca-content"
        assert audit_config["auth_ip_list"] == ["%"]
        assert "plain-secret-password" not in json.dumps(record.data_after)
        assert "tls-private-key" not in json.dumps(record.data_after)

    def test_update_and_delete_mask_password_in_audit_record(self, plat_mgt_api_client, service):
        """更新与删除方案时，变更前后的审计日志均应对密码脱敏"""
        plan = G(
            Plan,
            name="plan-update-secret",
            service=service,
            config=json.dumps(
                {
                    "servers": [
                        {"host": "10.0.0.1", "password": "old-password", "tls": {"key": "old-key"}},
                    ]
                }
            ),
            tenant_id=DEFAULT_TENANT_ID,
        )
        url = reverse(
            "plat_mgt.infras.services.plans.detail",
            kwargs={"service_id": service.uuid, "tenant_id": DEFAULT_TENANT_ID, "plan_id": plan.uuid},
        )
        resp = plat_mgt_api_client.put(
            url,
            data={
                "name": "plan-update-secret",
                "description": "updated",
                "is_active": True,
                "config": {
                    "servers": [
                        {"host": "10.0.0.1", "password": "new-password", "tls": {"key": "new-key"}},
                    ]
                },
            },
            format="json",
        )
        assert resp.status_code == status.HTTP_204_NO_CONTENT

        update_record = AdminOperationRecord.objects.filter(
            target=OperationTarget.ADDON_PLAN, operation=OperationEnum.MODIFY
        ).latest("created")
        assert update_record.data_before["data"]["config"]["servers"][0]["password"] == MASKED_CONTENT
        assert update_record.data_before["data"]["config"]["servers"][0]["tls"]["key"] == MASKED_CONTENT
        assert update_record.data_after["data"]["config"]["servers"][0]["password"] == MASKED_CONTENT
        assert update_record.data_after["data"]["config"]["servers"][0]["tls"]["key"] == MASKED_CONTENT
        assert "old-password" not in json.dumps(update_record.data_before)
        assert "new-password" not in json.dumps(update_record.data_after)

        del_resp = plat_mgt_api_client.delete(url)
        assert del_resp.status_code == status.HTTP_204_NO_CONTENT

        delete_record = AdminOperationRecord.objects.filter(
            target=OperationTarget.ADDON_PLAN, operation=OperationEnum.DELETE
        ).latest("created")
        assert delete_record.data_before["data"]["config"]["servers"][0]["password"] == MASKED_CONTENT
        assert "new-password" not in json.dumps(delete_record.data_before)

    def test_to_audit_data_handles_json_string_and_empty_password(self):
        """远程服务 create_plan 将 config 序列化为 JSON 字符串时也应正确脱敏，不限定 config 字段，空密码保持原值"""
        raw = {
            "name": "remote-plan",
            "properties": {"password": "prop-secret"},
            "config": json.dumps(
                {
                    "host": "10.0.0.2",
                    "password": "remote-secret",
                    "tls": {"key": ""},
                    "other": {"key": "non-sensitive-key"},
                    "my_tls": {"key": "not-tls-key"},
                }
            ),
        }
        masked = _to_audit_data(raw)
        assert masked["properties"] == {"password": MASKED_CONTENT}
        assert masked["config"] == {
            "host": "10.0.0.2",
            "password": MASKED_CONTENT,
            "tls": {"key": ""},
            "other": {"key": "non-sensitive-key"},
            "my_tls": {"key": "not-tls-key"},
        }
