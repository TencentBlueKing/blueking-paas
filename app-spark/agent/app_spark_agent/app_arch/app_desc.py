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

"""Developer Center deployment manifest for an Agent-built application."""

from pathlib import Path

from app_spark_agent.app_arch.addons import AddonKind
from app_spark_agent.app_arch.files import FileSyncResult, sync_text_files
from app_spark_agent.app_arch.pyproject import WorkspacePyproject
from app_spark_agent.app_arch.python import build_proc_command
from app_spark_agent.app_arch.stacks import DEFAULT_APP_STACK, AppStack, resolve_workspace_stack

# Format references:
# https://github.com/TencentBlueKing/blueking-paas/blob/main/apiserver/paasng/paasng/platform/bkapp_model/serializers/v1alpha2.py
# https://github.com/TencentBlueKing/blueking-paas/blob/main/apiserver/paasng/tests/paasng/platform/smart_app/assets/cnb-image/app_desc.yaml
APP_DESC_FILENAME = "app_desc.yaml"

# 平台规范约定的部署端口，与预览端口（settings.APP_PORT）是两个概念：app_desc.yaml 随源码保存，
# 写进去的只能是部署常量。按预览端口写，换个 Runtime 或运行模式 launch 一次就会在 Git 里留下
# 与用户改动无关的 diff。
DEPLOY_PORT = 5000

_MIGRATE_PROC = "python manage.py migrate --noinput"


def render_app_desc(*, stack: AppStack = DEFAULT_APP_STACK, mysql_enabled: bool = False) -> str:
    """Return the complete platform-owned app_desc.yaml document for stack.

    When mysql_enabled is True on a Django workspace, declare a preRelease migrate hook so the
    formal MySQL instance is migrated once before the new release goes live. The web process
    command stays a single-line gunicorn invoke either way.
    """
    command = build_proc_command(DEPLOY_PORT, stack=stack)
    hooks = ""
    if mysql_enabled and stack is AppStack.DJANGO:
        hooks = f"""
    hooks:
      preRelease:
        procCommand: {_MIGRATE_PROC}
"""
    return f"""specVersion: 3
module:
  language: Python
  spec:
    processes:
      - name: web
        procCommand: {command}
        services:
          - name: web
            exposedType:
              name: bk/http
            targetPort: {DEPLOY_PORT}
            port: 80
{hooks}"""


def sync_app_desc(
    workspace: Path, *, stack: AppStack | None = None, pyproject: WorkspacePyproject | None = None
) -> FileSyncResult:
    """Create or repair the Developer Center application description for workspace."""
    project = pyproject or WorkspacePyproject(workspace)
    resolved = resolve_workspace_stack(workspace, pyproject=project) if stack is None else stack
    mysql_enabled = AddonKind.MYSQL in project.addons
    return sync_text_files(
        workspace,
        {APP_DESC_FILENAME: render_app_desc(stack=resolved, mysql_enabled=mysql_enabled)},
    )
