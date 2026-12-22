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

from typing import Dict, Optional

from django.core.validators import MaxLengthValidator, MinLengthValidator, RegexValidator
from django.utils.text import format_lazy
from django.utils.translation import gettext_lazy as _
from rest_framework.exceptions import ValidationError

from paas_wl.infras.cluster.serializers import IngressConfigSLZ

# 集群名称规则: 3-32 位, 仅允许大小写字母、数字和连字符
CLUSTER_NAME_PATTERN = r"^[A-Za-z0-9-]+$"
CLUSTER_NAME_MIN_LENGTH = 3
CLUSTER_NAME_MAX_LENGTH = 32
CLUSTER_NAME_MESSAGE = format_lazy(
    _("集群名称必须为 {min_length}-{max_length} 个字符，只能包含大小写字母、数字和连字符(-)"),
    min_length=CLUSTER_NAME_MIN_LENGTH,
    max_length=CLUSTER_NAME_MAX_LENGTH,
)
CLUSTER_NAME_VALIDATORS = [
    RegexValidator(regex=CLUSTER_NAME_PATTERN, message=CLUSTER_NAME_MESSAGE),
    MinLengthValidator(limit_value=CLUSTER_NAME_MIN_LENGTH, message=CLUSTER_NAME_MESSAGE),
    MaxLengthValidator(limit_value=CLUSTER_NAME_MAX_LENGTH, message=CLUSTER_NAME_MESSAGE),
]


def validate_ingress_config(ingress_config: Optional[Dict]):
    if ingress_config is None:
        raise ValidationError("IngressConfig should not be None.")

    IngressConfigSLZ(data=ingress_config).is_valid(raise_exception=True)


def validate_cluster_name(name: str) -> None:
    """校验集群名称, 不合法时抛出 Django ValidationError"""
    for validator in CLUSTER_NAME_VALIDATORS:
        validator(name)
