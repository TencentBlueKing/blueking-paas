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

"""发布的各个步骤，按执行顺序各占一个模块，以及驱动它们的地方。

1. binding：发布请求里由 services.start_publish 调 bind_app，首次发布时创建应用，项目用到增强服务时为应用绑定
   对应服务，阶段推进到 packaging。失败原因当场告诉用户。
2. preparing：Celery 准备任务（tasks.prepare_publication_deployment）调 prepare_deployment，打包、上传并提交部署。
   这几步可能要几分钟，所以交给 Celery。
3. polling：提交成功后由 tasks.DeploymentPoller 反复调 poll_deployment，部署结束时写下结果。

下架只有一个模块 archiving：下架请求里由 services.start_unpublish 调 submit_archive 向开发者中心发起归档，
之后由 tasks.ArchivePoller 反复调 poll_archive，归档结束时写下结果。

重做是否安全决定了各步怎么防重复：创建应用之前先查绑定；打包和上传重做也安全，只有提交部署不能发两次，
所以准备任务只做一次；轮询只读，只有写下结果要保证只生效一次。

progress 是各步共用的状态写入（推进阶段、写下结果），errors 是给用户看的失败原因。
"""

from app_spark_api.publication.steps.archiving import poll_archive, submit_archive
from app_spark_api.publication.steps.binding import bind_app, build_app_tenant_kwargs
from app_spark_api.publication.steps.errors import (
    MSG_APP_NAME_TAKEN,
    MSG_APP_NOT_MANAGED,
    MSG_BIND_SERVICE_FAILED,
    MSG_BKPAAS_UNAVAILABLE,
    MSG_DEPLOY_INTERRUPTED,
    MSG_DEPLOY_UNCERTAIN,
    MSG_INTERRUPT_BINDING,
    MSG_INTERRUPT_REQUESTED,
    MSG_INTERRUPT_SUBMITTING,
    MSG_MODULE_NOT_DEFAULT,
    MSG_NOT_AUTHORIZED,
    MSG_NOT_CONFIGURED,
    MSG_POLL_FAILED,
    MSG_PREPARE_FAILED,
    MSG_PREPARE_INTERRUPTED,
    MSG_PROJECT_DELETED,
    MSG_UNPUBLISH_ALREADY_RUNNING,
    MSG_UNPUBLISH_INTERRUPTED,
    MSG_UNPUBLISH_POLL_FAILED,
    AppNameTakenError,
    FailureCause,
    PublicationStepError,
    make_deploy_timeout_message,
    make_unpublish_timeout_message,
    to_step_error,
)
from app_spark_api.publication.steps.polling import PollOutcome, poll_deployment
from app_spark_api.publication.steps.preparing import prepare_deployment
from app_spark_api.publication.steps.progress import FinishGuard, afail_task_by_id, afinish_task

__all__ = [
    "MSG_APP_NAME_TAKEN",
    "MSG_APP_NOT_MANAGED",
    "MSG_BIND_SERVICE_FAILED",
    "MSG_BKPAAS_UNAVAILABLE",
    "MSG_DEPLOY_INTERRUPTED",
    "MSG_DEPLOY_UNCERTAIN",
    "MSG_INTERRUPT_BINDING",
    "MSG_INTERRUPT_REQUESTED",
    "MSG_INTERRUPT_SUBMITTING",
    "MSG_MODULE_NOT_DEFAULT",
    "MSG_NOT_AUTHORIZED",
    "MSG_NOT_CONFIGURED",
    "MSG_POLL_FAILED",
    "MSG_PREPARE_FAILED",
    "MSG_PREPARE_INTERRUPTED",
    "MSG_PROJECT_DELETED",
    "MSG_UNPUBLISH_ALREADY_RUNNING",
    "MSG_UNPUBLISH_INTERRUPTED",
    "MSG_UNPUBLISH_POLL_FAILED",
    "AppNameTakenError",
    "FailureCause",
    "FinishGuard",
    "PollOutcome",
    "PublicationStepError",
    "afail_task_by_id",
    "afinish_task",
    "bind_app",
    "build_app_tenant_kwargs",
    "make_deploy_timeout_message",
    "make_unpublish_timeout_message",
    "poll_archive",
    "poll_deployment",
    "prepare_deployment",
    "submit_archive",
    "to_step_error",
]
