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

"""模块与增强服务的绑定辅助：按服务名绑定任意增强服务，以及 LessCode / 旧调用方用的数据库服务查找。"""

from paasng.accessories.servicehub.exceptions import ServiceObjNotFound, SvcAttachmentDoesNotExist
from paasng.accessories.servicehub.manager import mixed_service_mgr
from paasng.accessories.servicehub.services import ServiceObj
from paasng.accessories.servicehub.sharing import ServiceSharingManager
from paasng.platform.modules.models import Module

# 按顺序取第一个已注册的服务
DB_SERVICE_NAMES = ("gcs_mysql", "mysql")


def get_db_service() -> ServiceObj:
    """返回本部署的数据库增强服务。

    :raises ServiceObjNotFound: 本部署没有注册数据库增强服务
    """
    for service_name in DB_SERVICE_NAMES:
        try:
            return mixed_service_mgr.find_by_name(name=service_name)
        except ServiceObjNotFound:
            continue
    raise ServiceObjNotFound("DB Service Not Found!")


def ensure_service_bound(module: Module, service: ServiceObj) -> ServiceObj:
    """确保模块用上给定增强服务，已绑定或已共享其他模块的实例时不做任何改动。

    只建立绑定关系，实例在部署时才分配。

    :raises ServiceDisallowedError: 绑定策略不允许该模块使用该增强服务
    :raises BindServicePlanError: 没有为该模块配置可用的方案
    """
    try:
        mixed_service_mgr.get_module_rel(service_id=service.uuid, module_id=module.id)
    except SvcAttachmentDoesNotExist:
        pass
    else:
        return service

    # 共享来的实例同样会注入环境变量，再绑定会被拒绝
    if ServiceSharingManager(module).get_shared_info(service):
        return service

    mixed_service_mgr.bind_service_use_first_plan(service=service, module=module)
    return service


def ensure_service_bound_by_name(module: Module, service_name: str) -> ServiceObj:
    """按注册名确保模块用上增强服务。

    :raises ServiceObjNotFound: 本部署没有注册该增强服务
    :raises ServiceDisallowedError: 绑定策略不允许该模块使用该增强服务
    :raises BindServicePlanError: 没有为该模块配置可用的方案
    """
    service = mixed_service_mgr.find_by_name(name=service_name)
    return ensure_service_bound(module, service)


def ensure_db_service_bound(module: Module) -> ServiceObj:
    """确保模块用上数据库增强服务，已绑定或已共享其他模块的实例时不做任何改动。

    :raises ServiceObjNotFound: 本部署没有注册数据库增强服务
    :raises ServiceDisallowedError: 绑定策略不允许该模块使用数据库增强服务
    :raises BindServicePlanError: 没有为该模块配置可用的方案
    """
    return ensure_service_bound(module, get_db_service())
