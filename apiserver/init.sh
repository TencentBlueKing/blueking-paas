#!/bin/bash
##
## TencentBlueKing is pleased to support the open source community by making
## 蓝鲸智云 - PaaS 平台 (BlueKing - PaaS System) available.
## Copyright (C) Tencent. All rights reserved.
## Licensed under the MIT License (the "License"); you may not use this file except
## in compliance with the License. You may obtain a copy of the License at
##
##     http://opensource.org/licenses/MIT
##
## Unless required by applicable law or agreed to in writing, software distributed under
## the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND,
## either express or implied. See the License for the specific language governing permissions and
## limitations under the License.
##
## We undertake not to change the open source license (MIT license) applicable
## to the current version of the project delivered to anyone in the future.
##

set -eo pipefail

call_steps() {
    steps="$*"
    commands=("$@")
    pids=()

    for index in ${!commands[*]}; do
        command=${commands[$index]}
        echo "Starting job $(($index+1)) with command: ${command}"
        ${command} &
        pids+=("$!")
    done

    code=0
    for index in ${!pids[*]}; do
        job=${pids[$index]}
        command=${commands[$index]}
        if wait ${job}; then
            echo "Job $(($index+1)) with command: ${command} successfully completed"
        else
            code=1
            echo "Process $(($index+1)) with command: ${command} failed"
        fi
    done

    return ${code}
}

ensure-apigw() {
    api_name=bkpaas3
    # 同步网关基本信息
    python manage.py sync_apigw_config \
    --api-name "${api_name}" \
    -f support-files/apigw/definition.yaml

    # 同步网关环境信息
    python manage.py sync_apigw_stage \
    --api-name "${api_name}" \
    -f support-files/apigw/definition.yaml

    # 为应用主动授权
    python manage.py grant_apigw_permissions \
    --api-name "${api_name}" \
    -f support-files/apigw/definition.yaml

    # 同步网关资源
    python manage.py sync_apigw_resources \
    --delete \
    --api-name "${api_name}" \
    -f support-files/apigw/resources.yaml

    # 同步资源文档
    python manage.py sync_resource_docs_by_archive \
    --api-name "${api_name}" \
    -f support-files/apigw/definition.yaml

    # 创建资源版本并发布
    python manage.py create_version_and_release_apigw \
    --api-name "${api_name}" \
    -f support-files/apigw/definition.yaml --generate-sdks

    # 获取网关公钥
    python manage.py fetch_apigw_public_key \
    --api-name "${api_name}"

    # 同步环境 MCP Server。必须在发布之后执行，否则没有已生效的资源版本；
    # MCP 为增量能力，同步失败不应阻断初始化流程，仅输出告警
    if ! python manage.py sync_apigw_stage_mcp_servers \
    --api-name "${api_name}" \
    -f support-files/apigw/definition.yaml; then
        echo "WARNING: sync apigw stage mcp servers failed, skipped" >&2
    fi
}

# 初始化 apt buildpack
ensure-apt-buildpack() {
    bkrepo_endpoint="$1"
    bkrepo_project="$2"
    buildpack_url="$3"
    vendor_url="$4"
    buildpack_name="$5"

    # apt
    apt_buildpack_version=v2
    python manage.py manage_buildpack \
    --name "${buildpack_name}" \
    --display_name_zh_cn "安装系统包" \
    --display_name_en "Install Apt package" \
    --description_zh_cn "安装 Aptfile 文件描述的系统依赖包" \
    --description_en "Install the system dependency packages described in the Aptfile file" \
    --tag "${apt_buildpack_version}" \
    --language Apt \
    --type tar \
    --address "${buildpack_url}/${buildpack_name}-${apt_buildpack_version}.tar"
}

# 初始化 python buildpack
ensure-python-buildpack() {
    bkrepo_endpoint="$1"
    bkrepo_project="$2"
    buildpack_url="$3"
    vendor_url="$4"
    buildpack_name="$5"

    # 默认使用 bkrepo 源
    pip_index_url="${PAAS_BUILDPACK_PYTHON_PIP_INDEX_URL:-${bkrepo_endpoint}/pypi/${bkrepo_project}/pypi/simple/}"
    pip_index_host="$(echo "${bkrepo_endpoint}" | awk -F/ '{print $3}') ${PAAS_PIP_INDEX_HOST:-}"
    python_buildpack_version="${PAAS_PYTHON_BUILDPACK_VERSION:-v213}"

    python manage.py manage_buildpack \
    --name "${buildpack_name}" \
    --display_name_zh_cn "Python" \
    --display_name_en "Python" \
    --description_zh_cn "${PAAS_PYTHON_BUILDPACK_DESC_ZH_CN:-"默认 Python 版本为3.10.5"}" \
    --description_en "${PAAS_PYTHON_BUILDPACK_DESC_EN:-"The default Python version is 3.10.5"}" \
    --tag "${python_buildpack_version}" \
    --language Python \
    --type "${PAAS_PYTHON_BUILDPACK_TYPE:-tar}" \
    --address "${buildpack_url}/${buildpack_name}-${python_buildpack_version}.tar" \
    --environment \
    "BUILDPACK_S3_BASE_URL=${vendor_url}/runtimes/python" \
    "BUILDPACK_VENDOR_URL=${vendor_url}/runtimes/python" \
    "PIP_INDEX_URL=${pip_index_url}" \
    "PIP_EXTRA_INDEX_URL=${bkrepo_endpoint}/pypi/${bkrepo_project}/pypi/simple/" \
    "PIP_INDEX_HOST=${pip_index_host}"
}

# 初始化 nodejs buildpack
ensure-nodejs-buildpack() {
    bkrepo_endpoint="$1"
    bkrepo_project="$2"
    buildpack_url="$3"
    vendor_url="$4"
    buildpack_name="$5"

    # 默认使用 bkrepo 源
    npm_registry="${PAAS_BUILDPACK_NODEJS_BLUEKING_NPM_REGISTRY:-${bkrepo_endpoint}/npm/${bkrepo_project}/npm/}"
    nodejs_buildpack_version="${PAAS_NODEJS_BUILDPACK_VERSION:-v163}"

    python manage.py manage_buildpack \
    --name "${buildpack_name}" \
    --display_name_zh_cn "NodeJS" \
    --display_name_en "NodeJS" \
    --description_zh_cn "${PAAS_NODEJS_BUILDPACK_DESC_ZH_CN:-"默认 Node 版本为10.10.0; 支持 npm run build 及缓存加速功能"}" \
    --description_en "${PAAS_NODEJS_BUILDPACK_DESC_EN:-"Default Node version is 10.10.0; supports npm run build and cache acceleration"}" \
    --tag "${nodejs_buildpack_version}" \
    --language NodeJS \
    --type "${PAAS_NODEJS_BUILDPACK_TYPE:-tar}" \
    --address "${buildpack_url}/${buildpack_name}-${nodejs_buildpack_version}.tar" \
    --environment \
    "STDLIB_FILE_URL=${vendor_url}/common/buildpack-stdlib/v7/stdlib.sh" \
    "S3_DOMAIN=${vendor_url}/runtimes/nodejs/node/release/linux-x64" \
    "NPM_REGISTRY=${npm_registry}"
}

# 初始化 golang buildpack
ensure-golang-buildpack() {
    bkrepo_endpoint="$1"
    bkrepo_project="$2"
    buildpack_url="$3"
    vendor_url="$4"
    buildpack_name="$5"

    # golang
    go_buildpack_version="${PAAS_GO_BUILDPACK_VERSION:-v191}"
    python manage.py manage_buildpack \
    --name "${buildpack_name}" \
    --display_name_zh_cn "Golang" \
    --display_name_en "Golang" \
    --description_zh_cn "${PAAS_GO_BUILDPACK_DESC_ZH_CN:-"默认 Go 版本为1.20.14，最大支持版本1.22.3"}" \
    --description_en "${PAAS_GO_BUILDPACK_DESC_EN:-"Default Go Version: 1.20.14, Highest supported version: 1.22.3"}" \
    --tag "${go_buildpack_version}" \
    --language Go \
    --type "${PAAS_GO_BUILDPACK_TYPE:-tar}" \
    --address "${buildpack_url}/${buildpack_name}-${go_buildpack_version}.tar" \
    --environment \
    "GO_BUCKET_URL=${vendor_url}/runtimes/golang" \
    "GOPROXY=${PAAS_BUILDPACK_GOLANG_GOPROXY}"
}

# 初始化 heroku-24 版本专用的 apt buildpack
ensure-noble-apt-buildpack() {
    buildpack_name="$1"

    noble_apt_buildpack_version="${PAAS_NOBLE_APT_BUILDPACK_VERSION:-v2}"
    noble_apt_buildpack_address="${PAAS_NOBLE_APT_BUILDPACK_ADDRESS:-urn:cnb:registry:fagiani/apt}"

    python manage.py manage_buildpack \
    --name "${buildpack_name}" \
    --stack heroku-24 \
    --display_name_zh_cn "apt" \
    --display_name_en "apt" \
    --description_zh_cn "${PAAS_NOBLE_APT_BUILDPACK_DESC_ZH_CN:-"为进一步的构建和运行时安装 apt 包"}" \
    --description_en "${PAAS_NOBLE_APT_BUILDPACK_DESC_EN:-"Installs apt packages for further builds and runtime"}" \
    --tag "${noble_apt_buildpack_version}" \
    --language Aptfile \
    --type "${PAAS_NOBLE_APT_BUILDPACK_TYPE:-oci-image}" \
    --address "${noble_apt_buildpack_address}"
}

# 初始化 heroku-24 版本专用的 golang buildpack
ensure-noble-golang-buildpack() {
    vendor_url="$1"
    buildpack_name="$2"

    noble_go_buildpack_version="${PAAS_NOBLE_GO_BUILDPACK_VERSION:-v238}"
    noble_go_buildpack_address="${PAAS_NOBLE_GO_BUILDPACK_ADDRESS:-blueking/go}"

    python manage.py manage_buildpack \
    --name "${buildpack_name}" \
    --stack heroku-24 \
    --display_name_zh_cn "blueking/go" \
    --display_name_en "blueking/go" \
    --description_zh_cn "${PAAS_NOBLE_GO_BUILDPACK_DESC_ZH_CN:-"默认 Go 版本为 1.25.14，最大支持版本 1.27.3"}" \
    --description_en "${PAAS_NOBLE_GO_BUILDPACK_DESC_EN:-"Default Go version is 1.25.14, highest supported version is 1.27.3"}" \
    --tag "${noble_go_buildpack_version}" \
    --language Go \
    --type "${PAAS_NOBLE_GO_BUILDPACK_TYPE:-oci-embedded}" \
    --address "${noble_go_buildpack_address}" \
    --environment \
    "GO_BUCKET_URL=${vendor_url}/runtimes/golang"
}

# 初始化 heroku-24 版本专用的 python buildpack
ensure-noble-python-buildpack() {
    bkrepo_endpoint="$1"
    bkrepo_project="$2"
    vendor_url="$3"
    buildpack_name="$4"

    noble_python_buildpack_version="${PAAS_NOBLE_PYTHON_BUILDPACK_VERSION:-v358}"
    noble_python_buildpack_address="${PAAS_NOBLE_PYTHON_BUILDPACK_ADDRESS:-blueking/python}"
    noble_python_pip_index_url="${PAAS_NOBLE_BUILDPACK_PYTHON_PIP_INDEX_URL:-${PAAS_BUILDPACK_PYTHON_PIP_INDEX_URL:-https://mirrors.tencent.com/pypi/simple}}"
    noble_python_pip_extra_index_url="${PAAS_NOBLE_BUILDPACK_PYTHON_PIP_EXTRA_INDEX_URL:-${bkrepo_endpoint}/pypi/${bkrepo_project}/pypi/simple/}"
    noble_python_pip_index_host="${PAAS_NOBLE_PIP_INDEX_HOST:-$(echo "${bkrepo_endpoint}" | awk -F/ '{print $3}')}"

    python manage.py manage_buildpack \
    --name "${buildpack_name}" \
    --stack heroku-24 \
    --display_name_zh_cn "blueking/python" \
    --display_name_en "blueking/python" \
    --description_zh_cn "${PAAS_NOBLE_PYTHON_BUILDPACK_DESC_ZH_CN:-"蓝鲸 Python 云原生构建包（3.11.17 / 3.12.15 / 3.13.17 / 3.14.9 / 3.15.1），未指定版本时默认 3.14"}" \
    --description_en "${PAAS_NOBLE_PYTHON_BUILDPACK_DESC_EN:-"Blueking Python Cloud Native Buildpack (3.11.17 / 3.12.15 / 3.13.17 / 3.14.9 / 3.15.1). Unspecified version defaults to 3.14"}" \
    --tag "${noble_python_buildpack_version}" \
    --language Python \
    --type "${PAAS_NOBLE_PYTHON_BUILDPACK_TYPE:-oci-embedded}" \
    --address "${noble_python_buildpack_address}" \
    --environment \
    "BUILDPACK_S3_BASE_URL=${vendor_url}/runtimes/python/heroku-24/runtimes" \
    "PIP_INDEX_URL=${noble_python_pip_index_url}" \
    "PIP_EXTRA_INDEX_URL=${noble_python_pip_extra_index_url}" \
    "PIP_INDEX_HOST=${noble_python_pip_index_host}"
}

# 初始化 heroku-24 版本专用的 nodejs buildpack
ensure-noble-nodejs-buildpack() {
    vendor_url="$1"
    buildpack_name="$2"

    noble_nodejs_buildpack_version="${PAAS_NOBLE_NODEJS_BUILDPACK_VERSION:-v375}"
    noble_nodejs_buildpack_address="${PAAS_NOBLE_NODEJS_BUILDPACK_ADDRESS:-blueking/nodejs}"
    noble_nodejs_npm_registry="${PAAS_NOBLE_BUILDPACK_NODEJS_NPM_REGISTRY:-${PAAS_BUILDPACK_NODEJS_BLUEKING_NPM_REGISTRY:-https://mirrors.tencent.com/npm/}}"

    python manage.py manage_buildpack \
    --name "${buildpack_name}" \
    --stack heroku-24 \
    --display_name_zh_cn "blueking/nodejs" \
    --display_name_en "blueking/nodejs" \
    --description_zh_cn "${PAAS_NOBLE_NODEJS_BUILDPACK_DESC_ZH_CN:-"蓝鲸 NodeJS 云原生构建包（v375）"}" \
    --description_en "${PAAS_NOBLE_NODEJS_BUILDPACK_DESC_EN:-"Blueking NodeJS Cloud Native Buildpack (v375)"}" \
    --tag "${noble_nodejs_buildpack_version}" \
    --language NodeJS \
    --type "${PAAS_NOBLE_NODEJS_BUILDPACK_TYPE:-oci-embedded}" \
    --address "${noble_nodejs_buildpack_address}" \
    --environment \
    "NPM_CONFIG_REGISTRY=${noble_nodejs_npm_registry}" \
    "NODE_BINARY_MIRROR_URL=${vendor_url}/runtimes/nodejs/node/release/linux-x64"
}

# 初始化 heroku-24 版本专用的 buildpacks
ensure-noble-buildpacks() {
    bkrepo_endpoint="$1"
    bkrepo_project="$2"
    vendor_url="$3"
    apt_buildpack_name="$4"
    golang_buildpack_name="$5"
    python_buildpack_name="$6"
    nodejs_buildpack_name="$7"

    ensure-noble-apt-buildpack "${apt_buildpack_name}"
    ensure-noble-golang-buildpack "${vendor_url}" "${golang_buildpack_name}"
    ensure-noble-python-buildpack "${bkrepo_endpoint}" "${bkrepo_project}" "${vendor_url}" "${python_buildpack_name}"
    ensure-noble-nodejs-buildpack "${vendor_url}" "${nodejs_buildpack_name}"
}

# 初始化普通应用 & 云原生应用（heroku-18）基础镜像
ensure-blueking-image() {
    apt_buildpack_name="$1"
    python_buildpack_name="$2"
    nodejs_buildpack_name="$3"
    golang_buildpack_name="$4"

    image_name="blueking"
    python manage.py manage_image \
    --type "legacy" \
    --image "${PAAS_APP_IMAGE}" \
    --name "${image_name}" \
    --display_name_zh_cn "蓝鲸基础镜像" \
    --display_name_en "Blueking Basic Image" \
    --description_zh_cn "基于 Ubuntu，支持多构建工具组合构建" \
    --description_en "Ubuntu-based, multi-buildpack combination build support" \
    --label secureEncrypted=1 supportHttp=1 normal_app=1 smart_app=1
    python manage.py bind_buildpacks --image "${image_name}" --buildpack-name "${apt_buildpack_name}"
    python manage.py bind_buildpacks --image "${image_name}" --buildpack-name "${python_buildpack_name}"
    python manage.py bind_buildpacks --image "${image_name}" --buildpack-name "${nodejs_buildpack_name}"
    python manage.py bind_buildpacks --image "${image_name}" --buildpack-name "${golang_buildpack_name}"

    # heroku-24 镜像会先于此处初始化并设为默认；仅当未配置 heroku-24 镜像（且没有其他默认镜像）时，heroku-18 镜像才作为默认
    cnb_image_name="blueking-cloudnative"
    python manage.py manage_image \
    --type "cnb" \
    --slugbuilder "${PAAS_HEROKU_BUILDER_IMAGE}" \
    --slugrunner "${PAAS_HEROKU_RUNNER_IMAGE}" \
    --name "${cnb_image_name}" \
    --display_name_zh_cn "蓝鲸基础镜像" \
    --display_name_en "Blueking Basic Image" \
    --description_zh_cn "${PAAS_CNB_IMAGE_DESC_ZH_CN:-"基于 Ubuntu，支持多构建工具组合构建"}" \
    --description_en "${PAAS_CNB_IMAGE_DESC_EN:-"Ubuntu-based, multi-buildpack combination build support"}" \
    --environment "CNB_PLATFORM_API=0.11" "CNB_RUN_IMAGE=${PAAS_HEROKU_RUNNER_IMAGE}" "CNB_SKIP_TLS_VERIFY=${PAAS_APP_DOCKER_REGISTRY_SKIP_TLS_VERIFY:-false}" \
    --label secureEncrypted=1 supportHttp=1 isCloudNativeBuilder=1 cnative_app=1 \
    --default
    python manage.py bind_buildpacks --image "${cnb_image_name}" --buildpack-name "${apt_buildpack_name}"
    python manage.py bind_buildpacks --image "${cnb_image_name}" --buildpack-name "${python_buildpack_name}"
    python manage.py bind_buildpacks --image "${cnb_image_name}" --buildpack-name "${nodejs_buildpack_name}"
    python manage.py bind_buildpacks --image "${cnb_image_name}" --buildpack-name "${golang_buildpack_name}"
}

# 初始化 heroku-24 基础镜像
ensure-noble-image() {
    apt_buildpack_name="$1"
    golang_buildpack_name="$2"
    python_buildpack_name="$3"
    nodejs_buildpack_name="$4"

    noble_image_name="blueking-noble"
    python manage.py manage_image \
    --type "cnb" \
    --slugbuilder "${PAAS_HEROKU_NOBLE_BUILDER_IMAGE}" \
    --slugrunner "${PAAS_HEROKU_NOBLE_RUNNER_IMAGE}" \
    --name "${noble_image_name}" \
    --display_name_zh_cn "云原生应用基础镜像（heroku-24）" \
    --display_name_en "Cloud Native Application Basic Image (heroku-24)" \
    --description_zh_cn "${PAAS_NOBLE_CNB_IMAGE_DESC_ZH_CN:-"基于 Ubuntu，支持多构建工具组合构建"}" \
    --description_en "${PAAS_NOBLE_CNB_IMAGE_DESC_EN:-"Ubuntu-based, multi-buildpack combination build support"}" \
    --environment "CNB_PLATFORM_API=0.11" "CNB_RUN_IMAGE=${PAAS_HEROKU_NOBLE_RUNNER_IMAGE}" "CNB_SKIP_TLS_VERIFY=${PAAS_APP_DOCKER_REGISTRY_SKIP_TLS_VERIFY:-false}" \
    --label secureEncrypted=1 supportHttp=true isCloudNativeBuilder=true cnative_app=1 \
    --default
    python manage.py bind_buildpacks --image "${noble_image_name}" --buildpack-name "${apt_buildpack_name}" --stack heroku-24
    python manage.py bind_buildpacks --image "${noble_image_name}" --buildpack-name "${golang_buildpack_name}" --stack heroku-24
    python manage.py bind_buildpacks --image "${noble_image_name}" --buildpack-name "${python_buildpack_name}" --stack heroku-24
    python manage.py bind_buildpacks --image "${noble_image_name}" --buildpack-name "${nodejs_buildpack_name}" --stack heroku-24
}

ensure-legacy-image() {
    apt_buildpack_name="$1"
    python_buildpack_name="$2"
    nodejs_buildpack_name="$3"
    golang_buildpack_name="$4"

    legacy_image_name="legacy-blueking"
    python manage.py manage_image \
    --type "legacy" \
    --image "${PAAS_APP_IMAGE}" \
    --name "${legacy_image_name}" \
    --display_name_zh_cn "蓝鲸基础镜像（旧）" \
    --display_name_en "Blueking Basic Image（legacy）" \
    --description_zh_cn "基于 Ubuntu，支持多构建工具组合构建" \
    --description_en "Ubuntu-based, multi-buildpack combination build support" \
    --label secureEncrypted=1 category=legacy_app legacy_app=1
    python manage.py bind_buildpacks --image "${legacy_image_name}" --buildpack-name "${apt_buildpack_name}"
    python manage.py bind_buildpacks --image "${legacy_image_name}" --buildpack-name "${python_buildpack_name}"
    python manage.py bind_buildpacks --image "${legacy_image_name}" --buildpack-name "${nodejs_buildpack_name}"
    python manage.py bind_buildpacks --image "${legacy_image_name}" --buildpack-name "${golang_buildpack_name}"
}

# 用于将镜像从外部仓库(如 hub.bktencent.com)推送到 bkrepo
ensure-smart-image() {
    echo "Ensuring smart image..."
    echo "Pushing smart image" ${PAAS_APP_IMAGE}
    python manage.py push_smart_image --image "${PAAS_APP_IMAGE}" --type legacy --dry-run "${PAAS_SKIP_PUSH_SMART_BASE_IMAGE:-False}"

    echo "Pushing smart image" ${PAAS_HEROKU_RUNNER_IMAGE}
    python manage.py push_smart_image --image "${PAAS_HEROKU_RUNNER_IMAGE}" --type cnb --dry-run "${PAAS_SKIP_PUSH_SMART_BASE_IMAGE:-False}"

    if [[ -n "${PAAS_HEROKU_NOBLE_RUNNER_IMAGE}" ]]; then
        echo "Pushing smart image" ${PAAS_HEROKU_NOBLE_RUNNER_IMAGE}
        python manage.py push_smart_image --image "${PAAS_HEROKU_NOBLE_RUNNER_IMAGE}" --type cnb --base-image-id heroku-24 --dry-run "${PAAS_SKIP_PUSH_SMART_BASE_IMAGE:-False}"
    else
        echo "Skipping heroku-24 runner image push because PAAS_HEROKU_NOBLE_RUNNER_IMAGE is empty"
    fi
}

ensure-runtimes() {
    stack="${PAAS_STACK:-heroku-18}"
    bkrepo_endpoint="${PAAS_BLOBSTORE_BKREPO_ENDPOINT%/}"
    bkrepo_project="${PAAS_BLOBSTORE_BKREPO_PROJECT:-bkpaas}"
    runtimes_url="${PAAS_RUNTIMES_URL:-${bkrepo_endpoint}/generic/${bkrepo_project}/bkpaas3-platform-assets}"
    # 此处需和 paas-stack chart 中 extraInitial.devops 参数中路径一致，否则会导致部署失败
    buildpack_url="${runtimes_url}/buildpacks"
    vendor_url="${runtimes_url}"

    # apt
    apt_buildpack_name=bk-buildpack-apt
    ensure-apt-buildpack "${bkrepo_endpoint}" "${bkrepo_project}" "${buildpack_url}" "${vendor_url}" "${apt_buildpack_name}"

    # python
    python_buildpack_name=bk-buildpack-python
    ensure-python-buildpack "${bkrepo_endpoint}" "${bkrepo_project}" "${buildpack_url}" "${vendor_url}" "${python_buildpack_name}"

    # nodejs
    nodejs_buildpack_name=bk-buildpack-nodejs
    ensure-nodejs-buildpack "${bkrepo_endpoint}" "${bkrepo_project}" "${buildpack_url}" "${vendor_url}" "${nodejs_buildpack_name}"

    # golang
    golang_buildpack_name=bk-buildpack-go
    ensure-golang-buildpack "${bkrepo_endpoint}" "${bkrepo_project}" "${buildpack_url}" "${vendor_url}" "${golang_buildpack_name}"

    # heroku-24 需先于 heroku-18 初始化，使其在没有默认镜像时优先成为默认镜像
    if [[ -n "${PAAS_HEROKU_NOBLE_BUILDER_IMAGE}" && -n "${PAAS_HEROKU_NOBLE_RUNNER_IMAGE}" ]]; then
        # heroku-24 noble buildpacks
        noble_apt_buildpack_name=bk-buildpack-apt
        noble_golang_buildpack_name=bk-buildpack-go
        noble_python_buildpack_name=bk-buildpack-python
        noble_nodejs_buildpack_name=bk-buildpack-nodejs
        ensure-noble-buildpacks "${bkrepo_endpoint}" "${bkrepo_project}" "${vendor_url}" "${noble_apt_buildpack_name}" "${noble_golang_buildpack_name}" "${noble_python_buildpack_name}" "${noble_nodejs_buildpack_name}"

        # heroku-24 noble image
        ensure-noble-image "${noble_apt_buildpack_name}" "${noble_golang_buildpack_name}" "${noble_python_buildpack_name}" "${noble_nodejs_buildpack_name}"
    else
        echo "Skipping heroku-24 runtime initialization because PAAS_HEROKU_NOBLE_BUILDER_IMAGE or PAAS_HEROKU_NOBLE_RUNNER_IMAGE is empty"
    fi

    # blueking image
    ensure-blueking-image "${apt_buildpack_name}" "${python_buildpack_name}" "${nodejs_buildpack_name}" "${golang_buildpack_name}"

    # legacy blueking image
    ensure-legacy-image "${apt_buildpack_name}" "${python_buildpack_name}" "${nodejs_buildpack_name}" "${golang_buildpack_name}"
}

ensure-init-data() {
    # 需先于 create_3rd_party_apps 执行：创建应用时依赖权限中心已有权限模型（非 V4 环境会自动跳过）
    python manage.py sync_iam_v4_model
    python manage.py loaddata fixtures/smart_advisor.yaml
    # 之前是在 paasng/fixtures/accounts.yaml 通过 fixture 添加可调用系统 API 的应用，后续添加直接通过命令更方便
    # role=50:基础可读，可以调用查询类系统 API
    python manage.py create_authed_app_user --bk_app_code=bk_dataweb  --role=50
    python manage.py create_authed_app_user --bk_app_code=bk_bkdata  --role=50
    python manage.py create_authed_app_user --bk_app_code=bk_log_search --role=50
    python manage.py create_authed_app_user --bk_app_code=bk_monitorv3 --role=50
    # role=60:基础管理，可以调用操作类系统 API
    python manage.py create_authed_app_user --bk_app_code=bk_apigateway --role=60
    python manage.py create_authed_app_user --bk_app_code=bk_paas3 --role=60
    # role=70:轻应用管理，可以调用轻应用相关系统 API
    python manage.py create_authed_app_user --bk_app_code=bk_sops --role=70
    # role=80:lesscode 系统专用角色
    python manage.py create_authed_app_user --bk_app_code=bk_lesscode --role=80
    # role=90:AIDev 系统专用角色，可以授权网关 API、构建沙箱镜像、创建 AI Agent 应用
    python manage.py create_authed_app_user --bk_app_code=bk_aidev --role=90
    # role=110: AppScoped 关联角色，可以以应用态调用一些系统 API（现在主要是管理应用下沙箱相关的 API)
    python manage.py create_authed_app_user --bk_app_code=bk_dbm --role=110
    python manage.py create_3rd_party_apps --source extra_fixtures/3rd_apps.yaml --app_codes "${PAAS_THIRD_APP_INIT_CODES}" --override=true
    # 将开发者中心注册到通知中心
    python manage.py register_to_bk_notice
    # 初始化本地 redis 增强服务
    python manage.py loaddata fixtures/services.yaml
    # 初始化本地 redis 增强服务的 Plan
    python manage.py init_redis_service_plans
    # 配置内置资源配额的 requests
    if [[ -n "${PAAS_BUILTIN_PLANS_CPU_REQUEST}" || -n "${PAAS_BUILTIN_PLANS_MEMORY_REQUEST}" ]]; then
        python manage.py update_builtin_plans_requests --cpu "${PAAS_BUILTIN_PLANS_CPU_REQUEST}" --memory "${PAAS_BUILTIN_PLANS_MEMORY_REQUEST}"
    fi
}

ensure-runtime-steps() {
    python manage.py sync_step_meta_set
}

ensure-templates() {
  python manage.py loaddata fixtures/template.yaml
}

ensure-runtimes-fixtures() {
    ensure-runtimes
    ensure-runtime-steps
    ensure-templates
}

ensure-service(){
    python manage.py update_remote_services_config
}

migrate-perm(){
    # admin/bk-admin 用户拥有全量权限，不应占用配额且不需要授权
    # 非多租户模式使用 admin，多租户模式使用 bk-admin，为兼容两种模式，同时排除两者
    python manage.py migrate_bkpaas3_perm --exclude-users admin bk-admin
}

call_steps ensure-apigw ensure-runtimes-fixtures ensure-init-data ensure-service ensure-smart-image migrate-perm
