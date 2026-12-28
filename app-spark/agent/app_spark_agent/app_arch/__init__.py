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

"""Reusable definitions for the technical architecture of Agent-built applications.

files defines the shared write/result protocol. stacks registers supported framework stacks and
detects which stack a workspace uses. python owns the language runtime and Python project layout.
pyproject owns pyproject.toml reads and edits. addons defines add-on kinds and their workspace
markers. app_desc owns the Developer Center deployment manifest. architecture exposes the
AppArchitecture entry point used by model tools and the application supervisor.
"""
