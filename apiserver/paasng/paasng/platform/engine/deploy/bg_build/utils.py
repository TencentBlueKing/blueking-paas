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
import os
import re
import urllib.parse
from datetime import datetime
from typing import TYPE_CHECKING, Dict
from urllib.parse import unquote

from blue_krill.storages.blobstore.base import SignatureType
from django.conf import settings
from django.utils import timezone as dj_timezone

from paas_wl.bk_app.applications.entities import BuildMetadata
from paas_wl.bk_app.applications.models.build import BuildProcess
from paas_wl.bk_app.deploy.app_res.utils import get_schedule_config
from paas_wl.infras.cluster.utils import get_cluster_by_app, get_image_registry_by_app
from paas_wl.infras.resources.utils.basic import get_slugbuilder_resources
from paas_wl.utils.env_vars import VarsRenderContext, render_vars_dict
from paas_wl.utils.text import b64encode
from paas_wl.workloads.images.entities import ImageCredential
from paas_wl.workloads.images.kres_entities import ImageCredentials
from paas_wl.workloads.images.utils import make_image_pull_secret_name
from paas_wl.workloads.release_controller.entities import ContainerRuntimeSpec
from paasng.platform.engine.configurations.build_token import issue_build_token
from paasng.platform.engine.configurations.building import SlugBuilderTemplate
from paasng.platform.engine.configurations.image import cnb_cache_image, kaniko_cache_repository
from paasng.platform.engine.configurations.registry_proxy import (
    BUILD_TOKEN_USERNAME,
    BuildRegistryProxy,
    get_build_registry_proxy,
)
from paasng.utils.blobstore import make_blob_store

if TYPE_CHECKING:
    from paas_wl.bk_app.applications.models import WlApp
    from paasng.platform.sourcectl.models import VersionInfo

logger = logging.getLogger(__name__)

# TODO: Refactor this module to engine.configurations


def generate_builder_name(app: "WlApp") -> str:
    """Get the builder name"""
    return f"slug-builder--{app.module_name}"


def generate_slug_path(bp: BuildProcess) -> str:
    """Get the slug path for storing slug"""
    app: "WlApp" = bp.app
    slug_name = f"{app.name}:{bp.branch}:{bp.revision}"
    return f"{app.region}/home/{slug_name}/push"


def generate_build_version_env_vars(
    version_info: "VersionInfo", created: datetime, module_path: str | None
) -> Dict[str, str]:
    """把本次构建的版本信息固化进 Go 二进制

    符号路径为 `<module>/pkg/version.<变量名>`, 由 buildpack 原生支持的
    GO_LINKER_SYMBOL / GO_LINKER_VALUE 传给 `go install -ldflags -X`, 在编译期写.
    只有 `-X` 能把值烧进二进制 -- 运行时读环境变量做不到, 因为构建容器结束即销毁.

    `-X` 指向不存在的包时链接器会静默忽略, 因此不使用该框架的 Go 应用不受影响.
    值不能含空白字符: `-ldflags` 按空白分词, 值里带空格会把一条 `-X sym=val` 拆成两半,
    拼进多余 token 导致 `go install` 直接失败, 此处跳过该条注入.

    :param version_info: 本次构建的代码版本
    :param created: 构建创建时间
    :param module_path: go.mod 中声明的 module 名, 为空（非 Go 应用）时不注入
    """
    if not module_path:
        return {}

    build_time = dj_timezone.localtime(created).strftime("%Y-%m-%dT%H:%M:%S%z")
    # 框架 (blueapps-go) 约定: 版本变量位于 <module>/pkg/version 包
    pkg = f"{module_path}/pkg/version"
    pairs = []
    for name, raw_value in [
        ("AppVersion", version_info.version_name),
        ("GitCommit", version_info.revision),
        ("BuildTime", build_time),
    ]:
        value = str(raw_value)
        # 空白字符会被 -ldflags 拆词, 导致构建失败; 跳过该条, 应用照常构建.
        if not value or re.search(r"\s", value):
            logger.info("version env var %s skipped: value is empty or contains whitespace", name)
            continue
        pairs.append((f"{pkg}.{name}", value))
    if not pairs:
        return {}

    # GO_LINKER_SYMBOL 只能承载一个符号, 第一个直接放入, 其余以 ` -X sym=val` 追加, 由 go 按空格拆成多个注入项
    first_symbol, first_value = pairs[0]
    linker_value = " ".join([first_value] + [f"-X {symbol}={value}" for symbol, value in pairs[1:]])
    return {"GO_LINKER_SYMBOL": first_symbol, "GO_LINKER_VALUE": linker_value}


def generate_builder_env_vars(bp: BuildProcess, metadata: BuildMetadata) -> Dict[str, str]:
    """Generate all env vars required for building."""
    bucket = settings.BLOBSTORE_BUCKET_APP_SOURCE
    store = make_blob_store(bucket)
    app: "WlApp" = bp.app
    env_vars: Dict[str, str] = {}
    registry_proxy = get_build_registry_proxy(app, metadata)

    # TODO: 支持构建镜像到私有仓库
    # Note: 从 ImageCredentials 加载凭证理论上会读取到用户配置的用户/密码, 只需要让 output_image 可以自定义即可支持构建镜像到私有仓库
    if metadata.use_dockerfile:
        # build application form Dockerfile
        image_repository = metadata.image_repository
        if image_repository is None:
            raise ValueError("image_repository is required for Dockerfile builds")
        output_image = metadata.image
        env_vars.update(
            SOURCE_GET_URL=store.generate_presigned_url(
                key=bp.source_tar_path, expires_in=60 * 60 * 24, signature_type=SignatureType.DOWNLOAD
            ),
            OUTPUT_IMAGE=output_image,
            CACHE_REPO=kaniko_cache_repository(image_repository),
        )
        # 经镜像代理构建时，平台仓库的真实凭证不得进入构建环境
        if not registry_proxy:
            env_vars["DOCKER_CONFIG_JSON"] = b64encode(
                json.dumps(ImageCredentials.load_from_app(app).build_dockerconfig())
            )
    elif metadata.use_cnb:
        # build application as image
        image_repository = metadata.image_repository
        if image_repository is None:
            raise ValueError("image_repository is required for buildpack image builds")
        output_image = metadata.image
        env_vars.update(
            SOURCE_GET_URL=store.generate_presigned_url(
                key=bp.source_tar_path, expires_in=60 * 60 * 24, signature_type=SignatureType.DOWNLOAD
            ),
            OUTPUT_IMAGE=output_image,
            CACHE_IMAGE=cnb_cache_image(image_repository),
            CNB_REGISTRY_AUTH=json.dumps(ImageCredentials.load_from_app(app).build_app_registry_auth()),
        )
    else:
        # build application as slug
        cache_path = "%s/home/%s/cache" % (app.region, app.name)
        env_vars.update(
            # Path of source tarball
            TAR_PATH="%s/%s" % (bucket, bp.source_tar_path),
            # Path to store compiled slug package
            PUT_PATH="%s/%s" % (bucket, generate_slug_path(bp)),
            # Path to store cache to speed up build process
            CACHE_PATH="%s/%s" % (bucket, cache_path),
            # 以下是新的环境变量, 通过签发 http 协议的变量屏蔽对象存储仓库的实现.
            # unquote 的原因是解决 bkrepo 变更后的兼容性问题:
            # - 由于 bkrepo 对 key 进行了 url 编码, 导致旧 slugbuilder 无法正常运行, 具体影响代码如下
            #   cache_get_url=$(echo ${CACHE_GET_URL} | sed 's|/cache|/cache/cache.tgz|')
            SLUG_SET_URL=unquote(
                store.generate_presigned_url(
                    key=generate_slug_path(bp) + "/slug.tgz",
                    expires_in=60 * 60 * 24,
                    signature_type=SignatureType.UPLOAD,
                )
            ),
            SOURCE_GET_URL=unquote(
                store.generate_presigned_url(
                    key=bp.source_tar_path, expires_in=60 * 60 * 24, signature_type=SignatureType.DOWNLOAD
                )
            ),
            CACHE_GET_URL=unquote(
                store.generate_presigned_url(
                    key=cache_path, expires_in=60 * 60 * 24, signature_type=SignatureType.DOWNLOAD
                )
            ),
            CACHE_SET_URL=unquote(
                store.generate_presigned_url(
                    key=cache_path, expires_in=60 * 60 * 24, signature_type=SignatureType.UPLOAD
                )
            ),
            # 设置 slug-pilot 中 build 过程的超时时间(精确到分钟)
            PILOT_BUILDER_TIMEOUT=f"{settings.BUILD_PROCESS_TIMEOUT // 60}m",
        )

    # Inject extra env vars in settings for development purpose
    if settings.BUILD_EXTRA_ENV_VARS:
        env_vars.update(settings.BUILD_EXTRA_ENV_VARS)
    # Inject pip index url
    if settings.PYTHON_BUILDPACK_PIP_INDEX_URL:
        env_vars.update(get_envs_from_pypi_url(settings.PYTHON_BUILDPACK_PIP_INDEX_URL))

    update_env_vars_with_metadata(env_vars, metadata)

    # 最后写入，覆盖 metadata.extra_envs 中按平台仓库生成的 SKIP_TLS_VERIFY_REGISTRIES 等配置
    if registry_proxy:
        env_vars.pop("INSECURE_REGISTRIES", None)
        env_vars.update(generate_kaniko_proxy_env_vars(bp, metadata, registry_proxy))

    return env_vars


def generate_kaniko_proxy_env_vars(
    bp: BuildProcess, metadata: BuildMetadata, registry_proxy: BuildRegistryProxy
) -> Dict[str, str]:
    """生成 kaniko 经镜像代理构建时需要改写的环境变量：产物与缓存经代理推送，平台仓库的 base image
    经 `--registry-map` 从代理拉取，构建容器只持有构建 token

    :raises BuildTokenUnavailable: 无法签发构建 token
    """
    app: "WlApp" = bp.app
    image_repository = metadata.image_repository
    if image_repository is None:
        raise ValueError("image_repository is required for Dockerfile builds")

    token = issue_build_token(bp, metadata, get_image_registry_by_app(app), get_cluster_by_app(app).name)
    # 不注入平台内置凭证，用户配置的私有仓库凭证保留；与代理地址同名的用户凭证被代理凭证覆盖
    credentials = ImageCredentials.load_from_app(app, with_builtin=False)
    credentials.credentials.append(
        ImageCredential(registry=registry_proxy.address, username=BUILD_TOKEN_USERNAME, password=token)
    )
    return {
        "OUTPUT_IMAGE": registry_proxy.rewrite(metadata.image),
        "CACHE_REPO": kaniko_cache_repository(registry_proxy.rewrite(image_repository)),
        "DOCKER_CONFIG_JSON": b64encode(json.dumps(credentials.build_dockerconfig())),
        # 只映射平台仓库主机，其他主机的镜像仍直连
        "REGISTRY_MAP": registry_proxy.registry_map,
        # 代理失败时不得回退直连平台仓库
        "SKIP_DEFAULT_REGISTRY_FALLBACK": "true",
        "SKIP_TLS_VERIFY_REGISTRIES": registry_proxy.address if registry_proxy.skip_tls_verify else "",
    }


def generate_launcher_env_vars(slug_path: str) -> Dict[str, str]:
    """generate all env vars needed for launching a build result."""
    store = make_blob_store(bucket=settings.BLOBSTORE_BUCKET_APP_SOURCE)
    object_key = os.path.join(slug_path, "slug.tgz")
    return {
        "SLUG_URL": os.path.join(settings.BLOBSTORE_BUCKET_APP_SOURCE, object_key),
        # 以下是新的环境变量, 通过签发 http 协议的变量屏蔽对象存储仓库的实现.
        "SLUG_GET_URL": store.generate_presigned_url(
            # slug get url 签发尽可能长的时间, 避免应用长期不部署, 重新调度后无法运行。
            key=object_key,
            expires_in=60 * 60 * 24 * 365 * 20,
            signature_type=SignatureType.DOWNLOAD,
        ),
    }


def update_env_vars_with_metadata(env_vars: Dict, metadata: BuildMetadata):
    """Update slugbuilder envs from metadata into env_vars

    :param env_vars: slugbuilder envs dict
    :param metadata: BuildMetadata obj
    """
    # All system built-in vars were injected by this step
    if metadata.extra_envs:
        env_vars.update(metadata.extra_envs)

    if metadata.buildpacks:
        # slugbuilder 自动下载指定的 buildpacks
        env_vars["REQUIRED_BUILDPACKS"] = metadata.buildpacks


def prepare_slugbuilder_template(
    app: "WlApp",
    env_vars: Dict,
    builder_image: str | None = None,
    debug_enabled: bool = False,
    build_process_id: str | None = None,
) -> SlugBuilderTemplate:
    """Prepare the template for running a slug builder

    :param app: WlApp to build, provide info about namespace, region and etc.
    :param env_vars: Extra environment vars
    :param builder_image: image of slugbuilder
    :param debug_enabled: Whether to enable build debug mode
    :param build_process_id: Build process ID, used to label the builder Pod for ownership check
    :returns: args for start slugbuilder
    """
    # Builder image name
    image = builder_image or settings.DEFAULT_SLUGBUILDER_IMAGE
    logger.info(f"build wl_app<{app.name}> with slugbuilder<{image}>")

    env_vars = render_vars_dict(env_vars, VarsRenderContext(process_type="sys-builder"))

    return SlugBuilderTemplate(
        name=generate_builder_name(app),
        namespace=app.namespace,
        runtime=ContainerRuntimeSpec(
            image=image,
            envs=env_vars or {},
            image_pull_secrets=[{"name": make_image_pull_secret_name(wl_app=app)}],
            resources=get_slugbuilder_resources(app),
        ),
        schedule=get_schedule_config(app, only_cluster_default=True),
        debug_enabled=debug_enabled,
        build_process_id=build_process_id,
    )


def get_envs_from_pypi_url(index_url: str) -> Dict[str, str]:
    """Produce the environment variables for python buildpack, such as:

    PIP_INDEX_URL: http://pypi.douban.com/simple/
    PIP_INDEX_HOST: pypi.douban.com
    """
    parsed = urllib.parse.urlparse(index_url)
    return {"PIP_INDEX_URL": index_url, "PIP_INDEX_HOST": parsed.netloc}
