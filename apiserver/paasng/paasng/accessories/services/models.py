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
import logging
from typing import TYPE_CHECKING, Any, Dict, NamedTuple, Optional, Set

from blue_krill.models.fields import EncryptField
from django.db import models
from django.utils.translation import gettext as _
from jsonfield import JSONField
from translated_fields import TranslatedField, TranslatedFieldWithFallback

from paasng.accessories.services.constants import PreCreatedInstanceAllocationType
from paasng.core.core.storages.object_storage import service_logo_storage
from paasng.core.tenant.fields import tenant_id_field_factory
from paasng.utils.models import ImageField, UuidAuditedModel

if TYPE_CHECKING:
    from paasng.accessories.services.providers.base import BaseProvider

logger = logging.getLogger(__name__)


class ServiceCategory(models.Model):
    """Service Category

    [multi-tenancy] This model is not tenant-aware.
    """

    name = TranslatedField(models.CharField("分类名称", max_length=64, unique=True))
    sort_priority = models.IntegerField("排序权重", default=0)

    def __str__(self):
        return self.name


class ServiceManager(models.Manager):
    def get_by_natural_key(self, name):
        return self.get(name=name)


class Service(UuidAuditedModel):
    """Service model for PaaS

    [multi-tenancy] This model is not tenant-aware.
    """

    name = models.CharField(verbose_name="服务名称", max_length=64, unique=True)
    display_name = TranslatedFieldWithFallback(models.CharField(verbose_name="服务全称", max_length=128))
    logo = ImageField(storage=service_logo_storage, upload_to="service-logo", verbose_name="服务logo", null=True)
    logo_b64 = models.TextField(verbose_name="服务 logo 的地址, 支持base64格式", null=True, blank=True)
    category = models.ForeignKey(ServiceCategory, on_delete=models.CASCADE, verbose_name="服务分类")
    description = TranslatedFieldWithFallback(models.CharField(verbose_name="服务简介", max_length=1024, blank=True))
    long_description = TranslatedFieldWithFallback(models.TextField(verbose_name="服务详细介绍", blank=True))
    instance_tutorial = TranslatedFieldWithFallback(models.TextField(verbose_name="服务markdown介绍", blank=True))
    available_languages = models.CharField(verbose_name="支持编程语言", max_length=1024, null=True, blank=True)
    config = JSONField(default={})
    is_active = models.BooleanField(verbose_name="是否可用", default=True)

    # When a service's "is_visible" was set to false, it will be hidden in application's service
    # index page. But an already existed binding relationship won't be affected.
    is_visible = models.BooleanField(verbose_name="是否可见", default=True)

    objects = ServiceManager()

    def natural_key(self):
        return (self.name,)

    def __str__(self):
        return self.name

    def _get_service_vendor_instance(self, plan: "Plan") -> "BaseProvider":
        from paasng.accessories.services.providers import get_provider_cls_by_provider_name

        provider_cls = get_provider_cls_by_provider_name(self.provider_name)
        return provider_cls(config=plan.get_config())

    @staticmethod
    def format_credentials(raw_credentials: Dict, prefix: str, protected_keys: Optional[Set] = None) -> Dict:
        """Add prefix to all key of raw_credentials, and make sure all key is UpperCase.

        :param protected_keys: the keys in protected_keys will be skip format.

        >>> Service.format_credentials({'host': 'xxx', 'port': 80}, prefix='rabbitmq')
        {'RABBITMQ_HOST': 'xxx', 'RABBITMQ_PORT': 80}

        >>> Service.format_credentials({'host': 'xxx', 'port': 80}, prefix='rabbitmq', protected_keys={"host"})
        {'host': 'xxx', 'RABBITMQ_PORT': 80}
        """
        credentials = {}
        for raw_key, value in list(raw_credentials.items()):
            if protected_keys is None or raw_key not in protected_keys:
                key = "{prefix}_{key}".format(prefix=prefix, key=raw_key).upper()
            else:
                key = raw_key
            credentials[key] = value
        return credentials

    @staticmethod
    def merge_credentials(credentials: Dict[str, Any], tls_env_vars: Dict[str, str]) -> Dict[str, Any]:
        """合并业务凭证与 TLS 证书路径的环境变量"""
        if conflicting_keys := credentials.keys() & tls_env_vars.keys():
            raise ValueError(
                _("环境变量名冲突: {keys}, 请修改服务的 TLS 环境变量名配置").format(
                    keys=", ".join(sorted(conflicting_keys))
                )
            )
        return {**credentials, **tls_env_vars}

    def create_service_instance_by_plan(self, plan, params: Dict) -> "ServiceInstance":
        """provision service instance"""
        # handler load config
        service_handler_instance = self._get_service_vendor_instance(plan)

        # provision
        instance_data = service_handler_instance.create(params=params)

        credentials = self.format_credentials(instance_data.credentials, prefix=self.name)
        credentials = self.merge_credentials(credentials, instance_data.tls_env_vars or {})

        service_instance_param = {
            "service": self,
            "credentials": json.dumps(credentials),
            "plan": plan,
            "tenant_id": plan.tenant_id,
        }
        if config := instance_data.config:
            service_instance_param["config"] = config

        service_instance, _ = ServiceInstance.objects.get_or_create(**service_instance_param)
        return service_instance

    def delete_service_instance(self, service_instance: "ServiceInstance") -> None:
        # handler load config
        service_handler_instance = self._get_service_vendor_instance(service_instance.plan)

        # delete resource
        instance_data = InstanceData(
            credentials=json.loads(service_instance.credentials),
            config=service_instance.config,
        )
        logger.info(f"going to delete instance resource: {instance_data.credentials}")
        service_handler_instance.delete(instance_data)

        logger.info(f"going to delete service instance<{service_instance.uuid}> from db")
        service_instance.delete()

    def patch_service_instance_by_plan(self, plan, params) -> None:
        service_handler_instance = self._get_service_vendor_instance(plan)
        service_handler_instance.patch(params=params)

    @property
    def prefer_async_delete(self):
        """由于不是所有增强服务都实现了资源回收，所以默认都使用异步删除"""
        return self.config.get("prefer_async_delete", True)

    @property
    def provider_name(self):
        """获取供应商类型"""
        return self.config.get("provider_name", self.name)


class ServiceInstance(UuidAuditedModel):
    """
    specific info of service
    """

    service = models.ForeignKey("Service", on_delete=models.CASCADE)
    plan = models.ForeignKey("Plan", on_delete=models.CASCADE)
    config = JSONField(default={})
    credentials = EncryptField(default="")
    to_be_deleted = models.BooleanField(default=False)
    tenant_id = tenant_id_field_factory()

    def __str__(self):
        return "{service}-{plan}-{id}".format(service=repr(self.service), plan=repr(self.plan), id=self.uuid)


class PreCreatedInstanceManager(models.Manager):
    def select_precreated_instance(self, plan: "Plan", params: dict[str, str]) -> Optional["PreCreatedInstance"]:
        """
        NOTE: 应在事务中调用此函数
        在指定 plan 下选择一个未分配的预创建实例, 根据 `params` 尝试按绑定策略匹配, 未命中策略时回退为普通 FIFO 选择

        :param params: 策略匹配参数, 目前包含 application_code, module_name, env_name 三个维度(均选填)
        :return: 最匹配的预创建实例; 若没有可用实例则返回 None
        """
        unallocated_qs = self.select_for_update().filter(plan=plan, is_allocated=False).order_by("created")

        fifo_allocation_qs = unallocated_qs.filter(allocation_type=PreCreatedInstanceAllocationType.FIFO)

        if all(params.get(k, "") == "" for k in ("application_code", "env_name", "module_name")):
            logger.warning("missing params to match pre-created instance, use plain FIFO match strategy")
            return fifo_allocation_qs.first()

        policy_instances = list(unallocated_qs.filter(allocation_type=PreCreatedInstanceAllocationType.POLICY))
        matched = PreCreatedInstance.match_instances(
            app_code=params.get("application_code"),
            module_name=params.get("module_name"),
            env_name=params.get("env_name"),
            candidates=policy_instances,
        )
        if not matched:
            logger.debug("no matching binding policy found, use plain FIFO match strategy")
            return fifo_allocation_qs.first()

        return matched


class PreCreatedInstance(UuidAuditedModel):
    """预创建的服务实例"""

    plan = models.ForeignKey("Plan", on_delete=models.SET_NULL, db_constraint=False, blank=True, null=True)
    config = JSONField(default=dict, help_text="same of ServiceInstance.config")
    credentials = EncryptField(default="", help_text="same of ServiceInstance.credentials")
    # see constants.PreCreatedInstanceAllocationType
    allocation_type = models.CharField(
        max_length=32, default=PreCreatedInstanceAllocationType.FIFO, help_text="分配类型"
    )

    # binding_policy 中每个维度存储为列表, 例如 {"app_code": ["myapp"], "env_name": ["prod", "stag"]}
    # 值为空列表时表示不匹配, None 表示通配
    binding_policy = JSONField(
        default=dict,
        help_text='绑定策略, 每个维度为列表, 如 {"app_code": ["myapp"], "module_name": ["default"], "env_name": ["prod"]}',
    )
    is_allocated = models.BooleanField(default=False, help_text="实例是否已被分配")
    tenant_id = tenant_id_field_factory()

    objects = PreCreatedInstanceManager()

    def acquire(self):
        self.is_allocated = True
        self.save(update_fields=["is_allocated"])

    def release(self):
        self.is_allocated = False
        self.save(update_fields=["is_allocated"])

    def __str__(self):
        return "{id}-{plan}".format(plan=repr(self.plan), id=self.uuid)

    @staticmethod
    def match_instances(
        app_code: str | None,
        module_name: str | None,
        env_name: str | None,
        candidates: list["PreCreatedInstance"],
    ) -> Optional["PreCreatedInstance"]:
        """
        在给定的 PrecreatedInstance 候选实例中, 找到最匹配绑定策略的实例
        匹配优先级为 app_code(3) > module_name(2) > env_name(1), 相同时按 created 排序取最早的
        """

        def _matches(policy_vals: list | None, param_val: str | None) -> bool:
            """策略字段为 None 表示通配, 否则 param_val 需在列表中"""
            if policy_vals is None:
                return True
            if policy_vals == []:
                logger.warning(
                    "empty policy_val will never match, may is it a mistake?"
                )  # empty list in policy is probably a mistake, log a warning
                return False
            return param_val in policy_vals

        scored: list[tuple[int, "PreCreatedInstance"]] = []
        for ins in candidates:
            bp = ins.binding_policy or {}
            p_app = bp.get("app_code")
            p_mod = bp.get("module_name")
            p_env = bp.get("env_name")

            if not (_matches(p_app, app_code) and _matches(p_mod, module_name) and _matches(p_env, env_name)):
                continue

            score = 0
            if p_app and app_code in p_app:
                score += 3
            if p_mod and module_name in p_mod:
                score += 2
            if p_env and env_name in p_env:
                score += 1
            scored.append((score, ins))

        if not scored:
            return None

        # 按 score 降序, created 升序
        scored.sort(key=lambda x: (-x[0], x[1].created))
        return scored[0][1]


class Plan(UuidAuditedModel):
    """
    Plan model
    contain provider and resource spec
    """

    service = models.ForeignKey("Service", on_delete=models.CASCADE)
    name = models.CharField("方案名称", max_length=64)
    description = models.CharField(verbose_name="方案简介", max_length=1024, blank=True)
    config = EncryptField(verbose_name="方案配置", default="")
    is_active = models.BooleanField(verbose_name="是否可用", default=True)
    tenant_id = tenant_id_field_factory(db_index=False)

    class Meta:
        unique_together = ("tenant_id", "service", "name")

    @property
    def is_eager(self):
        """PlanObj compatible property"""
        return False

    def __str__(self):
        return "{name}-{service}".format(name=self.name, service=self.service.name)

    def get_config(self) -> Dict:
        config = json.loads(self.config or "{}")
        config["__plan__"] = self
        return config


class ResourceId(models.Model):
    """[multi-tenancy] This model is not tenant-aware."""

    namespace = models.CharField(max_length=32)
    uid = models.CharField(max_length=64, null=False, unique=True, db_index=True)

    class Meta:
        unique_together = ("namespace", "uid")

    def __str__(self):
        return "{ns}-{id}".format(ns=self.namespace, id=self.uid)


class InstanceData(NamedTuple):
    credentials: Dict
    # TLS 证书路径的环境变量, 名为最终形态, 与业务凭证分开携带, 落库前合并
    tls_env_vars: Optional[Dict] = None
    # NOTE: config
    # admin_url: will show admin entrance to developer
    # is_pre_created: whether this instance is pre-created（PreCreatedInstance）
    # provider_name: the provider name of this instance（service.provider_name / mysql / rabbitmq ...)
    # enable_tls: whether this instance enable tls (must deploy with tls cert secrets)
    config: Optional[Dict] = None
