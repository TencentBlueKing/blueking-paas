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

import copy
import logging
import re
import shlex
import time
from decimal import Decimal

from django.conf import settings
from django.db.models import QuerySet
from django.utils import timezone
from django.utils.translation import gettext as _
from kubernetes.client.exceptions import ApiException
from kubernetes.dynamic.exceptions import ResourceNotFoundError

from paas_wl.bk_app.agent_sandbox.cluster import get_router_endpoint
from paas_wl.bk_app.agent_sandbox.constants import (
    DAEMON_BIND_PORT,
    PRE_START_TIMEOUT_SECONDS,
    ROUTE_READY_MARGIN_SECONDS,
    SANDBOX_MAIN_CONTAINER_NAME,
    WORKLOAD_START_MARGIN_SECONDS,
)
from paas_wl.bk_app.agent_sandbox.exceptions import KresAgentSandboxError
from paas_wl.bk_app.agent_sandbox.image_credential import ensure_image_credential
from paas_wl.bk_app.agent_sandbox.kres_entities import (
    AgentSandboxKresApp,
    AgentSandboxService,
    AgentSandboxWorkload,
    agent_sandbox_svc_kmodel,
)
from paas_wl.bk_app.deploy.app_res.controllers import NamespacesHandler
from paas_wl.infras.cluster.models import Cluster
from paas_wl.infras.resources.base import kres
from paas_wl.infras.resources.base.bcs.client import bcs_client_cls
from paas_wl.infras.resources.kube_res.exceptions import AppEntityNotFound
from paasng.misc.metrics import (
    AGENT_SANDBOX_CREATE_DURATION_HISTOGRAM,
    AGENT_SANDBOX_CREATE_FAILURES_COUNTER,
    AGENT_SANDBOX_LIFETIME_HISTOGRAM,
)
from paasng.platform.agent_sandbox.constants import (
    DEFAULT_MAX_ACTIVE_SANDBOX_COUNT,
    DEFAULT_SANDBOX_CPU,
    DEFAULT_SANDBOX_MEMORY,
    MAX_SANDBOX_CPU,
    MAX_SANDBOX_MEMORY,
    SandboxCreateFailureReason,
    SandboxDeleteSource,
    SandboxRequestResult,
    SandboxStatus,
    SandboxWorkloadType,
)
from paasng.platform.agent_sandbox.daemon_client import SandboxDaemonClient
from paasng.platform.agent_sandbox.entities import CodeRunResult, ExecResult, WebConsoleSession
from paasng.platform.agent_sandbox.exceptions import (
    SandboxActiveCountLimitExceeded,
    SandboxAlreadyExists,
    SandboxCreateError,
    SandboxCreateTimeout,
    SandboxDaemonAPIError,
    SandboxError,
    SandboxExecError,
    SandboxFileError,
    SandboxImageValidateError,
    SandboxK8sResourceError,
    SandboxNoClusterError,
    SandboxNotRunning,
    SandboxResourceLimitExceeded,
    SandboxWebConsoleError,
    VolumeNotFound,
    VolumeNotMountable,
)
from paasng.platform.agent_sandbox.fs import SandboxFS
from paasng.platform.agent_sandbox.image_validator import check_snapshot_image_exists
from paasng.platform.agent_sandbox.models import Sandbox, SandboxAppSettings
from paasng.platform.agent_sandbox.otel import resolve_otel_env_vars
from paasng.platform.agent_sandbox.process import SandboxProcess
from paasng.platform.agent_sandbox.volume import resolve_volume_mounts
from paasng.platform.agent_sandbox.workload import (
    SandboxWorkloadHandler,
    SandboxWorkloadSpec,
    get_workload_handler,
)
from paasng.platform.applications.models import Application

logger = logging.getLogger(__name__)


ENV_KEY_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# How often to retry the router health probe, and how long a single probe may block.
_ROUTE_CHECK_PERIOD = 0.5
_ROUTE_PROBE_TIMEOUT = 2


def resolve_sandbox_resources(application: Application) -> tuple[Decimal, Decimal]:
    """Resolve the default CPU/memory for an application's sandboxes, used when users request nothing.

    The defaults are decided by an optional per-app config maintained by platform operators;
    apps without a config (or with a config that leaves cpu/memory unset) fall back to the
    platform default for that field.

    :param application: The application that the sandbox belongs to.
    :returns: A ``(cpu, memory)`` tuple, where ``cpu`` is in cores and
        ``memory`` is in GB.
    """
    config = SandboxAppSettings.objects.filter(application=application).first()
    cpu = config.cpu if config and config.cpu is not None else DEFAULT_SANDBOX_CPU
    memory = config.memory if config and config.memory is not None else DEFAULT_SANDBOX_MEMORY
    return cpu, memory


def resolve_sandbox_resource_limits(application: Application) -> tuple[Decimal, Decimal]:
    """Resolve the max CPU/memory users may request when creating a sandbox.

    A field set in the per-app config is both the default and the limit of that field;
    otherwise the limit falls back to the platform limit.

    :param application: The application that the sandbox belongs to.
    :returns: A ``(cpu, memory)`` tuple, where ``cpu`` is in cores and ``memory`` is in GB.
    """
    config = SandboxAppSettings.objects.filter(application=application).first()
    cpu = config.cpu if config and config.cpu is not None else MAX_SANDBOX_CPU
    memory = config.memory if config and config.memory is not None else MAX_SANDBOX_MEMORY
    return cpu, memory


def resolve_requested_resources(
    application: Application, cpu: Decimal | None, memory: Decimal | None
) -> tuple[Decimal, Decimal]:
    """Resolve the CPU/memory of a new sandbox from the user's request.

    A dimension left unspecified takes the application's default.

    :param application: The application that the sandbox belongs to.
    :param cpu: The requested CPU in cores, optional.
    :param memory: The requested memory in GB, optional.
    :returns: A ``(cpu, memory)`` tuple, where ``cpu`` is in cores and ``memory`` is in GB.
    :raises SandboxResourceLimitExceeded: If the request exceeds the application's limits.
    """
    max_cpu, max_memory = resolve_sandbox_resource_limits(application)
    if (cpu is not None and cpu > max_cpu) or (memory is not None and memory > max_memory):
        raise SandboxResourceLimitExceeded(
            f"requested cpu={cpu}, memory={memory} exceeds the limits of application {application.code}: "
            f"cpu={max_cpu}, memory={max_memory}",
            max_cpu=max_cpu,
            max_memory=max_memory,
        )
    default_cpu, default_memory = resolve_sandbox_resources(application)
    return (default_cpu if cpu is None else cpu), (default_memory if memory is None else memory)


def resolve_max_active_sandbox_count(application: Application) -> int:
    """Return the max number of sandboxes the application may keep at the same time.

    A per-app config value takes precedence; otherwise the platform default is used.

    :param application: The application that the sandbox belongs to.
    """
    config = SandboxAppSettings.objects.filter(application=application).first()
    if config is not None and config.max_active_sandbox_count is not None:
        return config.max_active_sandbox_count
    return DEFAULT_MAX_ACTIVE_SANDBOX_COUNT


def ensure_sandbox_quota(application: Application) -> None:
    """Raise SandboxActiveCountLimitExceeded when the application cannot create more sandboxes.

    A soft, lock-free check-then-create limit that keeps one app from exhausting cluster
    capacity; concurrent requests may briefly overshoot the limit, which is acceptable.

    :param application: The application that the sandbox belongs to.
    :raises SandboxActiveCountLimitExceeded: If the application has reached its max number of sandboxes.
    """
    limit = resolve_max_active_sandbox_count(application)
    current = Sandbox.objects.count_active(application)
    if current >= limit:
        raise SandboxActiveCountLimitExceeded(
            f"application {application.code} already has {current} sandboxes, limit is {limit}",
            limit=limit,
            current=current,
        )


# 创建失败原因的分类表, 按从具体到宽泛排列.
_CREATE_FAILURE_REASONS: tuple[tuple[type[BaseException], SandboxCreateFailureReason], ...] = (
    (SandboxNoClusterError, SandboxCreateFailureReason.NO_CLUSTER),
    (SandboxImageValidateError, SandboxCreateFailureReason.IMAGE_VALIDATE),
    (SandboxCreateTimeout, SandboxCreateFailureReason.TIMEOUT),
    (SandboxActiveCountLimitExceeded, SandboxCreateFailureReason.QUOTA_EXCEEDED),
    (SandboxResourceLimitExceeded, SandboxCreateFailureReason.RESOURCE_EXCEEDED),
    (SandboxAlreadyExists, SandboxCreateFailureReason.ALREADY_EXISTS),
    (VolumeNotFound, SandboxCreateFailureReason.VOLUME_INVALID),
    (VolumeNotMountable, SandboxCreateFailureReason.VOLUME_INVALID),
    (SandboxK8sResourceError, SandboxCreateFailureReason.K8S_ERROR),
    (SandboxCreateError, SandboxCreateFailureReason.START_FAILED),
)


def classify_create_failure(exc: BaseException) -> SandboxCreateFailureReason:
    """把创建沙箱时抛出的异常归到一个指标 reason 上, 只按异常类型判定, 不匹配消息文本.

    :param exc: create_sandbox 抛出的原始异常.
    """
    for exc_type, reason in _CREATE_FAILURE_REASONS:
        if isinstance(exc, exc_type):
            return reason
    return SandboxCreateFailureReason.UNKNOWN


def list_sandboxes(
    application: Application,
    *,
    status: str | None = None,
    workload_type: str | None = None,
    name: str | None = None,
) -> QuerySet[Sandbox]:
    """查询应用下的沙箱, 按创建时间倒序.

    未指定 status 时排除已软删除的沙箱; 显式传入 status=deleted 时可查询已删除记录.
    """
    queryset = Sandbox.objects.filter(application=application)
    if status:
        queryset = queryset.filter(status=status)
    else:
        queryset = queryset.filter(deleted_at__isnull=True)
    if workload_type:
        queryset = queryset.filter(workload_type=workload_type)
    if name:
        queryset = queryset.filter(name=name)
    return queryset.order_by("-created")


def create_sandbox(
    application: Application,
    creator: str | None = None,
    *,
    name: str | None = None,
    env_vars: dict | None = None,
    snapshot: str | None = None,
    snapshot_entrypoint: list | None = None,
    workspace: str | None = None,
    ttl_seconds: int | None = None,
    idle_timeout_seconds: int | None = None,
    volume_mounts: list[dict] | None = None,
    workload_type: str | None = None,
    cpu: Decimal | None = None,
    memory: Decimal | None = None,
) -> Sandbox:
    """Create an agent sandbox record and its corresponding resources.

    :param application: The application that the sandbox belongs to.
    :param creator: The creator's user.pk for the user-facing API; empty for the sys API.
    :param name: The name of the sandbox, optional.
    :param env_vars: Optional caller-provided environment variables. Only these values
        are persisted. They override BlueKing APM defaults at provisioning time.
    :param snapshot: The snapshot name, optional.
    :param snapshot_entrypoint: The snapshot entrypoint command list, optional.
    :param workspace: The workspace path, optional.
    :param ttl_seconds: The sandbox ttl in seconds, optional. Defaults to the platform default TTL
        when neither ``ttl_seconds`` nor ``idle_timeout_seconds`` is given.
    :param idle_timeout_seconds: Recycle the sandbox once it has not been called for this many seconds,
        mutually exclusive with ``ttl_seconds``, optional.
    :param volume_mounts: The validated list of shared volume mount requests
        (each item: ``{"volume_id": UUID, "mount_path": str, "read_only": bool}``). Persisted to
        the Sandbox DB record and resolved into Pod spec mounts during provision.
    :param workload_type: Sandbox workload type (``default`` / ``sandbox_instance``), optional.
    :param cpu: The CPU limit in cores, optional. Defaults to the application's default.
    :param memory: The memory limit in GB, optional. Defaults to the application's default.
    :raises SandboxActiveCountLimitExceeded: If the application has reached its max number of sandboxes.
    :raises SandboxResourceLimitExceeded: If the requested cpu/memory exceeds the application's limits.
    """
    started = time.monotonic()
    resolved_workload_type = workload_type or SandboxWorkloadType.DEFAULT.value
    # 失败时集群名取不到 (分配不到集群), 用空串占位
    cluster = ""

    try:
        ensure_sandbox_quota(application)
        cpu, memory = resolve_requested_resources(application, cpu, memory)

        # Pre-validate that the snapshot image exists in the registry before creating resources.
        # This avoids a long timeout when the pod tries to pull a non-existent image.
        # Skip validation for the default image — it is platform-maintained and expected to exist.
        snapshot_image = snapshot or settings.AGENT_SANDBOX_DEFAULT_IMAGE
        if snapshot:
            check_snapshot_image_exists(snapshot_image)

        sandbox_obj = Sandbox.objects.new(
            application=application,
            name=name,
            snapshot=snapshot_image,
            snapshot_entrypoint=snapshot_entrypoint,
            env_vars=env_vars,
            creator=creator,
            workspace=workspace,
            ttl_seconds=ttl_seconds,
            idle_timeout_seconds=idle_timeout_seconds,
            volume_mounts=volume_mounts,
            cpu=cpu,
            memory=memory,
            workload_type=resolved_workload_type,
        )
        cluster = sandbox_obj.target

        mgr = AgentSandboxResManager(application, sandbox_obj.target)
        try:
            mgr.provision(sandbox_obj)
        except SandboxError:
            sandbox_obj.status = SandboxStatus.ERR_CREATING.value
            update_fields = ["status"]
            if sandbox_obj.idle_timeout_seconds is not None:
                # 创建失败时需要提前回收资源
                sandbox_obj.expired_at = timezone.now()
                update_fields.append("expired_at")
            sandbox_obj.save(update_fields=update_fields)
            raise

        # Daemon 已通过就绪探针，且 Router 能把请求转到沙箱 Service。
        # 最终写库留在 try 内: 它失败同样意味着本次创建对外失败, 需计入失败指标,
        # 否则领域级指标与请求级指标 (agent_sandbox_requests_total) 口径会不一致。
        sandbox_obj.status = SandboxStatus.RUNNING.value
        sandbox_obj.started_at = timezone.now()
        sandbox_obj.save(update_fields=["status", "started_at", "updated"])
    except Exception as exc:
        _record_create_failure(resolved_workload_type, cluster, exc, started)
        raise

    # 走到这里才算真正就绪, 记录成功耗时
    _record_create_duration(resolved_workload_type, cluster, SandboxRequestResult.SUCCESS, started)
    return sandbox_obj


def _record_create_duration(workload_type: str, cluster: str, result: SandboxRequestResult, started: float) -> None:
    """记录一次创建耗时, 埋点自身失败不能影响创建结果的返回."""
    try:
        AGENT_SANDBOX_CREATE_DURATION_HISTOGRAM.labels(
            workload_type=workload_type, cluster=cluster, result=result.value
        ).observe(time.monotonic() - started)
    except Exception:  # noqa: BLE001
        logger.warning("failed to record sandbox create duration metric", exc_info=True)


def _record_create_failure(workload_type: str, cluster: str, exc: BaseException, started: float) -> None:
    """记录一次创建失败, 埋点自身失败不能掩盖原始的创建异常."""
    try:
        reason = classify_create_failure(exc)
        AGENT_SANDBOX_CREATE_FAILURES_COUNTER.labels(
            workload_type=workload_type, cluster=cluster, reason=reason.value
        ).inc()
    except Exception:  # noqa: BLE001
        logger.warning("failed to record sandbox create failure metric", exc_info=True)

    _record_create_duration(workload_type, cluster, SandboxRequestResult.FAILURE, started)


def delete_sandbox(sandbox_obj: Sandbox, *, delete_source: SandboxDeleteSource) -> None:
    """Stop and delete a sandbox.

    :param sandbox_obj: The sandbox to delete.
    :param delete_source: Why the sandbox is deleted (not stored on the model).
    """
    mgr = AgentSandboxResManager(sandbox_obj.application, sandbox_obj.target)
    try:
        mgr.destroy_by_name(sandbox_obj.name, workload_type=sandbox_obj.workload_type)
    except SandboxError:
        sandbox_obj.status = SandboxStatus.ERR_DELETING.value
        sandbox_obj.save(update_fields=["status"])
        raise
    # TODO: delete the sandbox record?
    sandbox_obj.status = SandboxStatus.DELETED.value
    sandbox_obj.deleted_at = timezone.now()
    sandbox_obj.save(update_fields=["status", "deleted_at", "updated"])
    _record_lifetime(sandbox_obj, delete_source)


def _record_lifetime(sandbox_obj: Sandbox, delete_source: SandboxDeleteSource) -> None:
    """记录沙箱存活时长, deleted_at - started_at.

    started_at 是沙箱可用的时刻, deleted_at 是资源回收的时刻.
    创建失败 (err_creating) 的沙箱没有 started_at, 跳过.
    """
    if sandbox_obj.started_at is None:
        logger.debug("skip lifetime metric for sandbox %s: no started_at", sandbox_obj.uuid)
        return

    try:
        AGENT_SANDBOX_LIFETIME_HISTOGRAM.labels(
            workload_type=sandbox_obj.workload_type, delete_source=delete_source.value
        ).observe((sandbox_obj.deleted_at - sandbox_obj.started_at).total_seconds())
    except Exception:  # noqa: BLE001
        logger.warning("failed to record sandbox lifetime metric", exc_info=True)


def get_sandbox_client(sandbox_obj: Sandbox) -> "KubernetesSandbox":
    """Build a runtime sandbox client from a Sandbox record.

    :param sandbox_obj: The sandbox record.
    :returns: The runtime sandbox client for process and filesystem operations.
    """
    mgr = AgentSandboxResManager(sandbox_obj.application, sandbox_obj.target)
    return mgr.get_from_db_record(sandbox_obj)


def open_sandbox_webconsole(sandbox_obj: Sandbox, operator: str) -> WebConsoleSession:
    """Create a web console session for a running sandbox.

    :param sandbox_obj: The sandbox record.
    :param operator: The username of who opens the console, recorded by BCS for auditing.
    :raises SandboxNotRunning: The sandbox is not running.
    :raises SandboxWebConsoleError: The cluster is not registered in BCS, or BCS fails to create the session.
    """
    if sandbox_obj.status != SandboxStatus.RUNNING.value:
        raise SandboxNotRunning(f"sandbox {sandbox_obj.uuid} is not running, status: {sandbox_obj.status}")
    return get_sandbox_client(sandbox_obj).create_webconsole(operator)


class AgentSandboxResManager:
    """The class helps managing agent sandbox resources.

    :param app: The application that the sandbox belongs to.
    :param target: The target that all the sandboxes should run in.
    """

    # 等到 Pod Ready 的时间。120s 只够调度到 Running；pre_start.sh 在 Running 之后才跑，
    # 最长 PRE_START_TIMEOUT_SECONDS，startupProbe 用的是同一预算。
    create_timeout = WORKLOAD_START_MARGIN_SECONDS + PRE_START_TIMEOUT_SECONDS
    # Pod Ready 之后，EndpointSlice / kube-proxy / Router DNS 仍可能没跟上。单独留预算，
    # 避免被 pre_start 吃掉。
    route_ready_timeout = ROUTE_READY_MARGIN_SECONDS

    def __init__(self, app: Application, target: str):
        self.app = app
        self.kres_app = AgentSandboxKresApp(paas_app_id=app.code, tenant_id=app.tenant_id, target=target)

    def _workload_handler(self, workload_type: str) -> SandboxWorkloadHandler:
        return get_workload_handler(self.kres_app, workload_type)

    def provision(
        self,
        sandbox_obj: Sandbox,
    ) -> "KubernetesSandbox":
        """Provision a sandbox by a sandbox record in database.

        :param sandbox_obj: The sandbox object from db.
        :return: The sandbox client.
        """

        # TODO: 考虑增加一张关联表，记录 volume 被哪些沙箱使用了， 同时用于审计
        volume_mounts = resolve_volume_mounts(sandbox_obj.application, sandbox_obj.volume_mounts or None)

        # APM 凭据仅注入工作负载，避免写入 Sandbox.env_vars 并通过 API 返回。
        env: dict[str, str] = {
            **resolve_otel_env_vars(sandbox_obj.application),
            **copy.deepcopy(sandbox_obj.env_vars),
            "TOKEN": sandbox_obj.daemon_token,
            "SERVER_PORT": str(DAEMON_BIND_PORT),
        }

        spec = SandboxWorkloadSpec(
            name=sandbox_obj.name,
            sandbox_id=sandbox_obj.uuid.hex,
            workdir=sandbox_obj.workspace,
            snapshot=sandbox_obj.snapshot,
            snapshot_entrypoint=sandbox_obj.snapshot_entrypoint,
            env=env,
            volume_mounts=volume_mounts,
            cpu=sandbox_obj.cpu,
            memory=sandbox_obj.memory,
        )

        handler = self._workload_handler(sandbox_obj.workload_type)
        sandbox_created = False
        service_created = False
        workload: AgentSandboxWorkload
        try:
            with self.kres_app.get_kube_api_client() as client:
                NamespacesHandler(client).ensure_namespace(self.kres_app.namespace)
                ensure_image_credential(client=client, namespace=self.kres_app.namespace)
            workload = handler.create(spec)
            sandbox_created = True
        except ApiException as exc:
            self._cleanup_sandbox_on_create_error(handler, sandbox_obj.name, sandbox_created, service_created)
            raise SandboxK8sResourceError("failed to create sandbox workload") from KresAgentSandboxError(
                str(exc), exc
            )

        # Service 先于就绪等待创建，EndpointSlice controller 可以和容器启动并行。
        # 调用方走的是 Router -> Service，不是 Pod IP。
        try:
            agent_sandbox_svc_kmodel.create(AgentSandboxService.create(workload))
            service_created = True
        except ApiException as exc:
            self._cleanup_sandbox_on_create_error(handler, sandbox_obj.name, sandbox_created, service_created)
            raise SandboxK8sResourceError("failed to create sandbox service") from KresAgentSandboxError(str(exc), exc)

        try:
            handler.wait_until_ready(workload.name, self.create_timeout)
            self._wait_router_ready(workload, sandbox_obj.daemon_token, self.route_ready_timeout)
        except (SandboxCreateTimeout, SandboxCreateError):
            self._cleanup_sandbox_on_create_error(handler, sandbox_obj.name, sandbox_created, service_created)
            raise
        except ApiException as exc:
            self._cleanup_sandbox_on_create_error(handler, sandbox_obj.name, sandbox_created, service_created)
            raise SandboxK8sResourceError("failed to create sandbox workload") from KresAgentSandboxError(
                str(exc), exc
            )

        router_endpoint = get_router_endpoint(self.kres_app.target)
        return KubernetesSandbox(
            entity=workload,
            router_endpoint=router_endpoint,
            daemon_token=sandbox_obj.daemon_token,
        )

    def destroy_by_name(self, name: str, workload_type: str) -> None:
        """Destroy a sandbox by its name.

        :param name: Sandbox resource name.
        :param workload_type: Determines whether to delete Pod or SandboxInstance CR. Required,
            because deleting the wrong kind would silently leave the real workload running.
        """
        try:
            self._workload_handler(workload_type).delete(name)
            # service name 和 workload name 相同
            agent_sandbox_svc_kmodel.delete_by_name(self.kres_app, name, non_grace_period=True)
        except ApiException as exc:
            raise SandboxError("failed to delete sandbox workload") from KresAgentSandboxError(str(exc), exc)

    def destroy(self, sbx: "KubernetesSandbox") -> None:
        self.destroy_by_name(sbx.entity.name, workload_type=sbx.entity.workload_type_key)

    def get_from_db_record(self, sandbox_obj: Sandbox) -> "KubernetesSandbox":
        """Build a runtime sandbox client from a Sandbox record in database."""
        spec = SandboxWorkloadSpec(
            name=sandbox_obj.name,
            sandbox_id=sandbox_obj.uuid.hex,
            workdir=sandbox_obj.workspace,
            snapshot=sandbox_obj.snapshot,
            snapshot_entrypoint=sandbox_obj.snapshot_entrypoint,
            env=sandbox_obj.env_vars,
        )
        try:
            entity = self._workload_handler(sandbox_obj.workload_type).build_entity(spec)
        except ValueError as exc:
            raise SandboxError("invalid sandbox configuration") from exc

        try:
            router_endpoint = get_router_endpoint(self.kres_app.target)
        except RuntimeError as exc:
            raise SandboxError(f"failed to resolve sandbox router endpoint: {exc}") from exc
        return KubernetesSandbox(
            entity=entity,
            router_endpoint=router_endpoint,
            daemon_token=sandbox_obj.daemon_token,
        )

    def _wait_router_ready(self, workload: AgentSandboxWorkload, daemon_token: str, timeout: float) -> None:
        """Block until GET /health through the Agent Sandbox Router returns 2xx.

        Pod Ready only means the Pod can become a Service endpoint. The caller reaches
        ``{name}.{namespace}.svc.cluster.local`` via the router, which stays failing
        until EndpointSlice, kube-proxy and router DNS have caught up.

        :raises SandboxCreateTimeout: The router path did not succeed within ``timeout``.
        """
        client = SandboxDaemonClient(
            router_endpoint=get_router_endpoint(self.kres_app.target),
            token=daemon_token,
            sandbox_name=workload.name,
            sandbox_namespace=self.kres_app.namespace,
            sandbox_daemon_port=DAEMON_BIND_PORT,
            router_auth_token=settings.AGENT_SANDBOX_ROUTER_AUTH_TOKEN,
        )
        deadline = time.monotonic() + timeout
        try:
            while True:
                if client.probe_health(timeout=_ROUTE_PROBE_TIMEOUT):
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(_ROUTE_CHECK_PERIOD, remaining))
        finally:
            client.close()
        raise SandboxCreateTimeout(f"sandbox {workload.name} router path was not ready within {timeout} seconds")

    def _cleanup_sandbox_on_create_error(
        self,
        handler: SandboxWorkloadHandler,
        name: str,
        sandbox_created: bool,
        service_created: bool = False,
    ) -> None:
        if sandbox_created:
            try:
                handler.delete(name)
            except (ApiException, AppEntityNotFound, ResourceNotFoundError):
                logger.warning(
                    "failed to cleanup sandbox workload after create error, name=%s, namespace=%s, workload_type=%s",
                    name,
                    self.kres_app.namespace,
                    handler.workload_type,
                    exc_info=True,
                )
        if service_created:
            try:
                agent_sandbox_svc_kmodel.delete_by_name(self.kres_app, name, non_grace_period=True)
            except (ApiException, AppEntityNotFound, ResourceNotFoundError):
                logger.warning(
                    "failed to cleanup sandbox service after create error, name=%s, namespace=%s",
                    name,
                    self.kres_app.namespace,
                    exc_info=True,
                )


class KubernetesSandbox(SandboxProcess, SandboxFS):
    """Sandbox runtime client backed by a Kubernetes workload and a daemon service.

    Process / filesystem operations go through the daemon HTTP API. Status and logs
    still use the Kubernetes API, routed by the bound ``SandboxWorkloadHandler`` so this
    class does not branch on Pod vs SandboxInstance.

    Requests are first routed to the Agent Sandbox Router on the sandbox cluster,
    which then forwards them to the appropriate sandbox daemon.

    :param entity: The AgentSandboxWorkload entity containing sandbox configuration.
    :param router_endpoint: The sandbox router endpoint (e.g., "agent-sandbox-router.example.com").
    :param daemon_token: The authentication token for the daemon service.
    """

    def __init__(self, entity: AgentSandboxWorkload, router_endpoint: str, daemon_token: str):
        self.entity = entity
        self.router_endpoint = router_endpoint
        self.daemon_token = daemon_token
        self.kres_app = self.entity.app
        self.namespace = self.kres_app.namespace
        self._handler = get_workload_handler(self.kres_app, entity.workload_type_key)

    def exec(
        self, cmd: list[str] | str, cwd: str | None = None, env_vars: dict | None = None, timeout: int = 60
    ) -> ExecResult:
        """Execute a command inside the sandbox via daemon API.

        :param cmd: The command to execute, can be a string or a list of strings.
        :param cwd: The working directory, defaults to the sandbox's workdir.
        :param env_vars: The environment variables to set, defaults to empty.
        :param timeout: The timeout for the command execution, in seconds.
        """
        cwd = cwd or self.entity.workdir
        env_vars = env_vars or {}

        # Build the command string with environment variables
        cmd_str = self._build_command_string(cmd, env_vars)

        try:
            with self.daemon_client() as client:
                result = client.execute(command=cmd_str, cwd=cwd, timeout=timeout)
                # The daemon API returns combined output, we put it in stdout
                # and leave stderr empty since the daemon doesn't separate them
                return ExecResult(stdout=result.output, stderr="", exit_code=result.exit_code)
        except SandboxDaemonAPIError as exc:
            raise SandboxExecError("failed to execute command", detail=exc.detail) from exc

    def code_run(self, content: str, language: str = "Python") -> CodeRunResult:
        """Run a piece of code inside the sandbox."""
        if language.lower() != "python":
            raise SandboxError(f"unsupported language: {language}")

        # TODO 通过 base64 等方式, 提升 content 安全性
        result = self.exec(["python", "-c", content], cwd=self.entity.workdir)
        return CodeRunResult(stdout=result.stdout, stderr=result.stderr, exit_code=result.exit_code)

    def create_folder(self, path: str, mode: str) -> None:
        """Create a folder inside the sandbox via daemon API.

        :param path: The path of the folder to create.
        :param mode: The permission mode (e.g., "0755").
        """
        try:
            with self.daemon_client() as client:
                client.create_folder(path=path, mode=mode)
        except SandboxDaemonAPIError as exc:
            raise SandboxFileError("failed to create folder", detail=exc.detail) from exc

    def upload_file(self, file: bytes, remote_path: str, timeout: int = 30 * 60) -> None:
        """Upload a file to the sandbox via daemon API.

        :param file: The file content as bytes.
        :param remote_path: The destination path in the sandbox.
        :param timeout: The timeout for the upload in seconds.
        """
        try:
            with self.daemon_client() as client:
                client.upload_file(file_content=file, dest_path=remote_path, timeout=timeout)
        except SandboxDaemonAPIError as exc:
            raise SandboxFileError("failed to upload file", detail=exc.detail) from exc

    def delete_file(self, path: str, recursive: bool = False) -> None:
        """Delete a file from the sandbox via daemon API.

        :param path: The path of the file to delete.
        :param recursive: Must be True to delete directories recursively.
        """
        try:
            with self.daemon_client() as client:
                client.delete_file(path=path, recursive=recursive)
        except SandboxDaemonAPIError as exc:
            raise SandboxFileError("failed to delete file", detail=exc.detail) from exc

    def download_file(self, remote_path: str, timeout: int = 30 * 60) -> bytes:
        """Download a file from the sandbox via daemon API.

        :param remote_path: The path of the file to download.
        :param timeout: The timeout for the download in seconds.
        :returns: The file content as bytes.
        """
        try:
            with self.daemon_client() as client:
                return client.download_file(path=remote_path, timeout=timeout)
        except SandboxDaemonAPIError as exc:
            raise SandboxFileError("failed to download file", detail=exc.detail) from exc

    def daemon_client(self) -> SandboxDaemonClient:
        """Get the daemon client for this sandbox."""

        # TODO: 将 SandboxDaemonClient 缓存为实例属性（lazy init），或者至少在 KubernetesSandbox 级别共享同一个 session?
        return SandboxDaemonClient(
            router_endpoint=self.router_endpoint,
            token=self.daemon_token,
            sandbox_name=self.entity.name,
            sandbox_namespace=self.namespace,
            sandbox_daemon_port=DAEMON_BIND_PORT,
            router_auth_token=settings.AGENT_SANDBOX_ROUTER_AUTH_TOKEN,
        )

    def get_status(self) -> str:
        """Get the current status of the sandbox, as a ``SandboxStatus`` value.

        Note: This still uses Kubernetes API as the daemon doesn't provide status info. The
        bound handler normalizes the workload's raw phase, so the result does not depend on
        whether the sandbox runs as a Pod or a SandboxInstance.
        """
        try:
            return self._handler.get_status(self.entity.name)
        except AppEntityNotFound as exc:
            raise SandboxError("sandbox not found") from exc

    def get_logs(self, tail_lines: int | None = None, timestamps: bool = False) -> str:
        """Get the logs of the sandbox.

        Note: This still uses Kubernetes API as the daemon doesn't provide logs.
        For SandboxInstance, the underlying Pod name comes from CR ``status.podName``.
        """
        try:
            with self.kres_app.get_kube_api_client() as client:
                resp = kres.KPod(client).get_log(
                    name=self._resolve_pod_name(client),
                    namespace=self.namespace,
                    tail_lines=tail_lines,
                    timestamps=timestamps,
                )
            return resp.data.decode("utf-8", errors="replace")
        except ApiException as exc:
            raise SandboxError("failed to get sandbox logs") from KresAgentSandboxError(str(exc), exc)

    def create_webconsole(self, operator: str, command: str = "sh") -> WebConsoleSession:
        """Create a BCS web console session attached to the sandbox's main container.

        :param operator: The username of who opens the console.
        :param command: The command to run in the console. Defaults to ``sh`` because
            custom snapshot images may not ship bash.
        :raises SandboxWebConsoleError: The cluster is not registered in BCS, or BCS fails to create the session.
        """
        cluster_name = self.kres_app.target
        try:
            cluster = Cluster.objects.get(name=cluster_name)
        except Cluster.DoesNotExist as exc:
            raise SandboxWebConsoleError(f"cluster {cluster_name!r} not found") from exc
        if not (settings.ENABLE_BCS and cluster.bcs_cluster_id and cluster.bcs_project_id):
            raise SandboxWebConsoleError(
                f"cluster {cluster_name!r} is not registered in BCS",
                detail=_("沙箱所在集群未接入 BCS，暂不支持 WebConsole"),
            )

        try:
            with self.kres_app.get_kube_api_client() as client:
                pod_name = self._resolve_pod_name(client)
        except ApiException as exc:
            raise SandboxWebConsoleError("failed to resolve sandbox pod name") from KresAgentSandboxError(
                str(exc), exc
            )

        try:
            result = bcs_client_cls(self.kres_app.tenant_id).create_web_console_sessions(
                json={
                    "namespace": self.namespace,
                    "pod_name": pod_name,
                    "container_name": SANDBOX_MAIN_CONTAINER_NAME,
                    "command": command,
                    "operator": operator,
                },
                path_params={
                    "cluster_id": cluster.bcs_cluster_id,
                    "project_id_or_code": cluster.bcs_project_id,
                    "version": "v4",
                },
            )
        except Exception as exc:
            raise SandboxWebConsoleError(f"failed to request BCS for Pod<{self.namespace}/{pod_name}>") from exc

        if result.get("code") != 0:
            raise SandboxWebConsoleError(
                f"BCS returned code={result.get('code')} for Pod<{self.namespace}/{pod_name}>, "
                f"message={result.get('message')}, request_id={result.get('request_id')}",
                detail=result.get("message"),
            )

        data = result.get("data") or {}
        session_id, web_console_url = data.get("session_id"), data.get("web_console_url")
        if not session_id or not web_console_url:
            raise SandboxWebConsoleError(f"BCS response missing session fields for Pod<{self.namespace}/{pod_name}>")
        return WebConsoleSession(session_id=session_id, web_console_url=web_console_url)

    def _resolve_pod_name(self, client) -> str:
        """Resolve the Pod name backing this sandbox, within an open client context."""
        return self._handler.resolve_pod_name(client, self.entity.name)

    def _build_command_string(self, cmd: list[str] | str, env_vars: dict) -> str:
        """Build the command string with environment variables.

        :param cmd: The command to execute, can be a string or a list of strings.
        :param env_vars: The environment variables to set.
        :returns: The complete command string.
        """
        cmd_str = cmd if isinstance(cmd, str) else " ".join(shlex.quote(item) for item in cmd)

        if not env_vars:
            return cmd_str

        # Build environment variable exports
        env_exports = " ".join(
            f"{self._validate_env_key(key)}={shlex.quote(str(value))}" for key, value in env_vars.items()
        )
        return f"export {env_exports}; {cmd_str}"

    @staticmethod
    def _validate_env_key(key: object) -> str:
        """Validate that the environment variable key is valid."""

        key_str = str(key)
        if not ENV_KEY_PATTERN.fullmatch(key_str):
            raise SandboxError(f"invalid environment variable key: {key_str!r}")
        return key_str
