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

"""Background delivery of pre-persisted user messages and its read-only state resolution.

Split into three submodules to keep dependencies acyclic:

* :mod:`~app_spark_api.agent.conversations.delivery.hint`: timeout constant and pure
  ``delivery_hint`` resolution used by :func:`~app_spark_api.agent.conversations.services.get_state`.
* :mod:`~app_spark_api.agent.conversations.delivery.state`: read-only guards such as
  :func:`~app_spark_api.agent.conversations.delivery.state.is_delivery_pending` and
  :func:`~app_spark_api.agent.conversations.delivery.state.is_awaiting_initial_workspace_delivery`.
* :mod:`~app_spark_api.agent.conversations.delivery.deliverer`: in-process background execution
  and task deduplication (:class:`~app_spark_api.agent.conversations.delivery.deliverer.UserMessageDeliverer`,
  :class:`~app_spark_api.agent.conversations.delivery.deliverer.MessageDeliveryScheduler`).
"""
