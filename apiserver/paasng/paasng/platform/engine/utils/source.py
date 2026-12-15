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

import logging
from pathlib import Path
from typing import Dict, Optional

import cattr
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from paasng.accessories.smart_advisor.models import cleanup_module, tag_module
from paasng.accessories.smart_advisor.tagging import dig_tags_local_repo
from paasng.platform.applications.constants import AppFeatureFlag, ApplicationType
from paasng.platform.applications.models import Application
from paasng.platform.declarative.handlers import DeployDescHandler, get_deploy_desc_handler, get_source_dir_from_desc
from paasng.platform.declarative.models import DeploymentDescription
from paasng.platform.engine.configurations.building import get_dockerfile_path
from paasng.platform.engine.configurations.source_file import get_metadata_reader
from paasng.platform.engine.constants import RuntimeType
from paasng.platform.engine.exceptions import InitDeployDescHandlerError
from paasng.platform.engine.models import Deployment, EngineApp
from paasng.platform.engine.models.deployment import ProcessTmpl
from paasng.platform.engine.utils.output import DeployStream, Style
from paasng.platform.engine.utils.patcher import patch_source_dir_procfile
from paasng.platform.modules.constants import SourceOrigin
from paasng.platform.modules.models import Module
from paasng.platform.modules.specs import ModuleSpecs
from paasng.platform.sourcectl.controllers.package import PackageController
from paasng.platform.sourcectl.exceptions import (
    GetAppYamlError,
    GetAppYamlFormatError,
    GetDockerIgnoreError,
    GetProcfileError,
    GetProcfileFormatError,
)
from paasng.platform.sourcectl.models import SourcePackage, VersionInfo
from paasng.platform.sourcectl.repo_controller import get_repo_controller
from paasng.platform.sourcectl.utils import DockerIgnore
from paasng.utils.file import validate_source_dir_str
from paasng.utils.validators import PROC_TYPE_MAX_LENGTH, PROC_TYPE_PATTERN

logger = logging.getLogger(__name__)

# go.mod 只需读 module 声明 (必在文件头部), 限制读取字节数以防异常大文件占满内存
_GO_MODULE_HEAD_LIMIT = 8 * 1024
TypeProcesses = Dict[str, ProcessTmpl]


def validate_processes(processes: Dict[str, Dict[str, str]]) -> TypeProcesses:
    """Validate proc type format

    :param processes:
    :return: validated processes, which all key is lower case.
    :raise: django.core.exceptions.ValidationError
    """

    if len(processes) > settings.MAX_PROCESSES_PER_MODULE:
        raise ValidationError(
            f"The number of processes exceeded: maximum {settings.MAX_PROCESSES_PER_MODULE} processes per module, "
            f"but got {len(processes)}"
        )

    for proc_type in processes:
        if not PROC_TYPE_PATTERN.match(proc_type):
            raise ValidationError(f"Invalid proc type: {proc_type}, must match pattern {PROC_TYPE_PATTERN.pattern}")
        if len(proc_type) > PROC_TYPE_MAX_LENGTH:
            raise ValidationError(
                f"Invalid proc type: {proc_type}, must not longer than {PROC_TYPE_MAX_LENGTH} characters"
            )

    # Formalize processes data and return
    try:
        return cattr.structure(
            {name.lower(): {"name": name.lower(), **v} for name, v in processes.items()}, TypeProcesses
        )
    except KeyError as e:
        raise ValidationError(f"Invalid process data, missing: {e}")
    except ValueError as e:
        raise ValidationError(f"Invalid process data, {e}")


def get_dockerignore(deployment: Deployment) -> Optional[DockerIgnore]:
    """Get the DockerIgnore from SourceCode"""
    module: Module = deployment.app_environment.module
    operator = deployment.operator
    version_info = deployment.version_info
    relative_source_dir = deployment.get_source_dir()

    try:
        metadata_reader = get_metadata_reader(module, operator=operator, source_dir=relative_source_dir)
        content = metadata_reader.get_dockerignore(version_info)
    except GetDockerIgnoreError:
        # 源码中无 dockerignore 文件, 忽略异常
        return None
    except NotImplementedError:
        # 对于不支持从源码读取 .dockerignore 的应用, 忽略异常
        return None

    # should not ignore dockerfile for kaniko builder
    dockerfile_path = get_dockerfile_path(module)
    return DockerIgnore(content, whitelist=[dockerfile_path])


def get_source_dir(module: Module, operator: str, version_info: VersionInfo) -> str:
    """A helper to get source_dir.
    For package App, we should parse source_dir from Application Description File.
    Otherwise,  we must get source_dir from property of module.
    """
    # NOTE: 对于非源码包类型的应用, 只有产品上配置的部署目录会生效
    if not ModuleSpecs(module).deploy_via_package:
        if source_obj := module.get_source_obj():
            return source_obj.get_source_dir()
        # 模块未绑定 source_obj, 可能是仅托管镜像的云原生应用
        return ""

    # NOTE: 对于源码包类型的应用, 部署目录需要从源码包根目录下的 app_desc.yaml 中读取
    desc_data = get_desc_data_by_version(module, operator, version_info)
    if not desc_data:
        return ""
    return get_source_dir_from_desc(desc_data, module.name)


_current_path = Path(".")


def _description_flag_disabled(application: Application) -> bool:
    """Check if the description feature is disabled for the application"""
    # 仅非云原生应用可以禁用应用描述文件
    return application.type != ApplicationType.CLOUD_NATIVE and not application.feature_flag.has_feature(
        AppFeatureFlag.APPLICATION_DESCRIPTION
    )


def get_desc_data_by_version(module: Module, operator: str, version_info: VersionInfo) -> Optional[Dict]:
    """Get the app description data by version.

    :param module: The module object
    :param operator: The operator name
    :param version_info: The version info, will be used to read the description file
    :return: the app description data, or None if the file cannot be found
    """
    try:
        metadata_reader = get_metadata_reader(module, operator=operator, source_dir=_current_path)
    except NotImplementedError:
        return None

    if _description_flag_disabled(module.application):
        return None

    try:
        return metadata_reader.get_app_desc(version_info)
    except GetAppYamlError:
        return None
    except SourcePackage.DoesNotExist:
        # 历史镜像部署(指定 build_id)时, version_info.revision 取自 build.image_tag
        # (如 "0.0.1-2607241137", 含构建时间戳); 而 SourcePackage.version 是上传包时的
        # 纯版本号(如 "0.0.1"), 两者不匹配导致查询抛 DoesNotExist
        # 历史镜像部署无需读 app_desc(进程信息从历史 deployment 复制), 视为无描述文件即可
        return None


def get_deploy_desc_handler_by_version(
    module: Module, operator: str, version_info: VersionInfo, source_dir: Path = _current_path
) -> DeployDescHandler:
    """Get the description handler for the given module and version.

    :param module: The module object
    :param operator: The operator name
    :param version_info: The version info, will be used to read the description file
    :param source_dir: The source directory path to find the description file
    :return: The handler instance
    :raise InitDeployDescHandlerError: When fail to initialize the handler instance
    """
    try:
        metadata_reader = get_metadata_reader(module, operator=operator, source_dir=source_dir)
    except NotImplementedError:
        raise InitDeployDescHandlerError("Unsupported source type")

    # Try to read the "app_desc.yaml" and "Procfile"
    app_desc, app_desc_exc = None, None
    if not _description_flag_disabled(module.application):
        try:
            app_desc = metadata_reader.get_app_desc(version_info)
        except GetAppYamlFormatError as e:
            # The format error in app_desc is not tolerable
            raise InitDeployDescHandlerError(str(e))
        except GetAppYamlError as e:
            app_desc_exc = e

    procfile_data, procfile_exc = None, None
    try:
        procfile_data = metadata_reader.get_procfile(version_info)
    except GetProcfileFormatError as e:
        # The format error in Procfile in not tolerable
        raise InitDeployDescHandlerError(str(e))
    except GetProcfileError as e:
        procfile_exc = e

    # Raise error when none data source can be found
    if not (app_desc or procfile_data):
        msg = []
        if app_desc_exc:
            msg.append(f"[app_desc] {app_desc_exc}")
        if procfile_exc:
            msg.append(f"[Procfile] {procfile_exc}")
        raise InitDeployDescHandlerError("; ".join(msg))

    try:
        return get_deploy_desc_handler(app_desc, procfile_data)
    except ValueError as e:
        raise InitDeployDescHandlerError(str(e))


def get_source_package_path(deployment: Deployment) -> str:
    """Return the blobstore path for storing source files package"""
    engine_app = deployment.get_engine_app()
    branch = deployment.source_version_name
    revision = deployment.source_revision

    slug_name = f"{engine_app.name}:{branch}:{revision}"
    return f"{engine_app.region}/home/{slug_name}/tar"


def download_source_to_dir(module: Module, operator: str, deployment: Deployment, root_path: Path) -> tuple[str, Path]:
    """Download and extract the module's source files to local path, will generate Procfile if necessary

    :param root_path: The local path to download the source files
    :return: (the configured source directory string, the source directory path), the path can be different
        with the `root_path` if source_dir is configured.
    :raise ValueError: If the configured source directory is invalid
    """
    spec = ModuleSpecs(module)
    if spec.source_origin_specs.source_origin == SourceOrigin.AUTHORIZED_VCS:
        get_repo_controller(module, operator=operator).export(root_path, deployment.version_info)
    elif spec.deploy_via_package:
        PackageController.init_by_module(module, operator).export(root_path, deployment.version_info)
    else:
        raise NotImplementedError

    # NOTE: After exporting, the server may need to read some files in the repository.
    # Remember to verify symlink security before performing any reads, as the files
    # were created by the user and cannot be trusted.
    #
    # See `dig_tags_local_repo()` for an example, it ignores symlink files when reading
    # requirements.
    #
    # Q: Why don't we perform a full directory scan for malicious symlinks?
    # A: The repository might be extremely large and contain a vast number of files;
    #    scanning the entire directory would be too slow.

    # Get the "source_dir" from 2 sources: `Deployment` object and `DeploymentDescription` object.
    #
    # 1. `deployment.get_source_dir()`: written when the deployment is initialized `initialize_deployment()`,
    #    the value was from returned by `get_source_dir()` function.
    # 2. `DeploymentDescription.source_dir`: written when the package was parsed and handled by the
    #    server, the value was written by the `DeploymentDeclarativeController`.
    #
    # Using the value from source 1 (deployment) should be fine in most cases, but the legacy logic used to
    # query the `DeploymentDescription` model also. For backward compatibility and to avoid surprises,
    # we will check the `source_dir` in both sources and use the one from `DeploymentDescription` in case of conflict.
    #
    source_dir_str_deployment = str(deployment.get_source_dir())
    source_dir_str_desc = ""
    if ModuleSpecs(module).deploy_via_package:
        # TODO: Remove this we are sure that the value in the description is always equal to the one in deployment
        try:
            desc_obj = DeploymentDescription.objects.get(deployment=deployment)
        except DeploymentDescription.DoesNotExist:
            pass
        else:
            source_dir_str_desc = desc_obj.source_dir

    source_dir_str = source_dir_str_deployment
    if source_dir_str_desc and source_dir_str_desc != source_dir_str_deployment:
        logger.warning(
            "The source_dir in deployment description is different from the one in deployment object: %s != %s",
            source_dir_str_desc,
            source_dir_str_deployment,
        )
        # Use the one in description object for backward compatibility
        source_dir_str = source_dir_str_desc

    source_dir = validate_source_dir_str(root_path, source_dir_str)

    if (
        module.application.type == ApplicationType.CLOUD_NATIVE
        and module.build_config.build_method == RuntimeType.DOCKERFILE
    ):
        logger.info("Skip Procfile patching for Dockerfile cnative application.")
        return source_dir_str, source_dir

    if reason := patch_source_dir_procfile(source_dir=source_dir, procfile=deployment.get_procfile()):
        logger.warning("skip the source patching process: %s", reason)
    return source_dir_str, source_dir


def check_source_package(engine_app: EngineApp, package_path: Path, stream: DeployStream):
    """Check module source package, produce warning infos"""
    # Check source package size
    warning_threshold = settings.ENGINE_APP_SOURCE_SIZE_WARNING_THRESHOLD_MB
    size = package_path.stat().st_size
    if size > warning_threshold * 1024 * 1024:
        stream.write_message(
            Style.Warning(
                _(
                    "WARNING: 应用源码包体积过大（>{warning_threshold}MB），将严重影响部署性能，请尝试清理不必要的文件来减小体积。"
                ).format(warning_threshold=warning_threshold)
            )
        )
        logger.error(f"Engine app {engine_app.name}'s source is too big, size={size}")


def tag_module_from_source_files(module, source_files_path):
    """Dig and tag the module from application source files"""
    try:
        tags = dig_tags_local_repo(str(source_files_path))
        cleanup_module(module)

        logger.info(f"Tagging module[{module.pk}]: {tags}")
        tag_module(module, tags, source="source_analyze")
    except Exception:
        logger.exception("Unable to tagging module")


def read_go_module_path(source_dir: Path | str) -> str | None:
    """读取 Go 应用的 module 名 (go.mod 中的 module 声明)

    构建期注入版本信息需要完整的符号路径 `<module>/pkg/version.AppVersion`.

    :param source_dir: 应用的源码 (构建) 目录
    :return: module 名; 不是 Go 应用或无法解析时返回 None
    """
    gomod = Path(source_dir) / "go.mod"
    if not gomod.is_file() or gomod.is_symlink():
        return None

    try:
        with gomod.open("rb") as f:
            head = f.read(_GO_MODULE_HEAD_LIMIT)
        content = head.decode("utf-8", errors="ignore")
    except OSError:
        return None

    for line in content.splitlines():
        name = _parse_module_line(line)
        if name:
            return name
    return None


def _parse_module_line(line: str) -> str | None:
    """解析 go.mod 中的 module 声明行, 不是该声明或无法解析时返回 None

    合法写法有 `module path`, `module "path"`, 两者都可以跟行注释.
    """
    # 截断行注释
    tokens = line.split("//", maxsplit=1)[0].split()
    if len(tokens) != 2 or tokens[0] != "module":
        return None

    word = tokens[1]
    if word.startswith('"'):
        if len(word) < 2 or not word.endswith('"'):
            return None
        return word[1:-1] or None

    # 不以引号开头, path 中也不应该再出现引号
    if '"' in word:
        return None

    return word
