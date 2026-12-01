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
from abc import ABCMeta, abstractmethod
from typing import ClassVar, Dict, Set

from django.db import transaction
from django.utils.translation import gettext as _

from paasng.accessories.services.exceptions import InsufficientResourceError
from paasng.accessories.services.models import InstanceData, PreCreatedInstance
from paasng.accessories.services.tls import TLSConfig, has_cert_contents

logger = logging.getLogger(__name__)


class BaseProvider(metaclass=ABCMeta):
    display_name: ClassVar[str]

    @property
    def protected_keys(self) -> Set[str]:
        """凭证中不需要追加 `{SERVICE_NAME}_` 前缀的 key"""
        return set()

    @abstractmethod
    def __init__(self, config: Dict):
        raise NotImplementedError

    @abstractmethod
    def create(self, params: Dict) -> InstanceData:
        raise NotImplementedError

    @abstractmethod
    def delete(self, instance_data: InstanceData) -> None:
        raise NotImplementedError

    @abstractmethod
    def patch(self, params: Dict) -> None:
        raise NotImplementedError

    @abstractmethod
    def stats(self, resource):
        """[Deprecated]
        return True, message, {'status': 'ok', 'usage': '100M / 1G'}
        """
        raise NotImplementedError


class ResourcePoolProvider(BaseProvider):
    display_name = "资源池算法(FIFO)"
    instance_credentials_schema: ClassVar[Dict]

    def __init__(self, config: Dict):
        self.plan = config["__plan__"]
        self.recyclable = config.get("recyclable", True)

    @property
    def protected_keys(self) -> Set[str]:
        """证书路径的环境变量名由增强服务配置决定, 因此不做 {SERVICE_NAME}_ 前缀改写"""
        service = self.plan.service
        return set(TLSConfig.build(service.config, service.name, service.provider_name).protected_keys)

    def create(self, params: Dict) -> InstanceData:
        with transaction.atomic():
            instance = PreCreatedInstance.objects.select_precreated_instance(self.plan, params)
            if instance is None:
                raise InsufficientResourceError(_("资源不足, 配置资源实例失败."))

            instance.acquire()

            creds = json.loads(instance.credentials)
            # 兼容不同格式的历史数据
            if isinstance(instance.config, str):
                cfg = json.loads(instance.config)
            else:
                cfg = instance.config

            tls = cfg.get("tls") or {}
            service = instance.plan.service
            tls_config = TLSConfig.build(service.config, service.name, service.provider_name)

            # 如果实例配置中有证书，则在凭证部分中添加挂载证书的路径
            # 证书内容会在部署时候以 Secret 形式挂载到容器中
            if tls:
                if has_cert_contents(tls):
                    creds.update(tls_config.build_env_vars(tls))
                # 兼容各类 True 的情况
                if tls.get("insecure_skip_verify") in [True, "true", "True"]:
                    creds["insecure_skip_verify"] = "true"

            return InstanceData(
                credentials=creds,
                config={
                    "__pk__": str(instance.pk),
                    "is_pre_created": True,
                    "provider_name": service.provider_name,
                    "enable_tls": has_cert_contents(tls),
                    "recyclable": cfg.get("recyclable", False),
                    # 固化开通时的布局, 服务后续修改 tls_config 不影响已分配实例
                    "tls_layout": tls_config.to_snapshot(),
                },
            )

    def delete(self, instance_data: InstanceData) -> None:
        """如果实例可回收, 则将实例重新放回资源池."""
        recyclable = self.recyclable or getattr(instance_data, "config", {}).get("recyclable", False)
        if not recyclable:
            return

        pk = instance_data.config.get("__pk__") if instance_data.config else None
        if pk:
            PreCreatedInstance.objects.get(pk=pk).release()
        else:
            # no test cover
            logger.warning("`__pk__` is missing, recreate a new PreCreatedInstance by given credentials and config.")
            PreCreatedInstance.objects.create(
                plan=self.plan,
                credentials=json.dumps(instance_data.credentials),
                config=instance_data.config,
                tenant_id=self.plan.tenant_id,
            )

    def patch(self, params: Dict) -> None:
        raise NotImplementedError

    def stats(self, resource):
        raise NotImplementedError
