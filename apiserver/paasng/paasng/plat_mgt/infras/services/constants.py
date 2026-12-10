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

# 预分配实例下, TLS 的字符串类型的配置项, 需要进行 Base64 编码/解码 处理
TLS_STRING_FIELDS = ("ca", "cert", "key")

# 方案配置审计日志中需要脱敏的敏感字段关键字（大小写不敏感，命中子串即脱敏）
PLAN_CONFIG_SENSITIVE_KEY_KEYWORDS = ("password", "passwd")

# 方案配置审计日志中按父级字段上下文脱敏的字段映射（key 为父级字段名，value 为其下需脱敏的字段名）
PLAN_CONFIG_NESTED_SENSITIVE_KEYS = {
    "tls": ("key",),
}
