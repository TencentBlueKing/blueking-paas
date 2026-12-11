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
from collections.abc import Callable
from dataclasses import dataclass

from django.core.management.base import CommandError
from django.db import transaction
from django.db.models import QuerySet
from django.utils import timezone
from paas_service.base_vendor import BaseProvider, InstanceData, get_provider_cls
from paas_service.models import Plan, ServiceInstance, ServiceInstanceConfig

from svc_mysql.vendor.models import PlanMigration, PlanMigrationStatus

logger = logging.getLogger(__name__)

PUBLIC_CREDENTIAL_KEYS = ("host", "port", "name", "user")
ENV_ORDER = {"stag": 0, "prod": 1}


@dataclass
class InstanceRef:
    instance: ServiceInstance
    app_code: str
    module: str
    environment: str


@dataclass
class ConnectionHandoff:
    """交给运维同步数据用的新旧库连接信息，不含密码。"""

    app_code: str
    module: str
    environment: str
    service_name: str
    source_credentials: dict
    target_credentials: dict


@dataclass
class PrepareOutcome:
    handoff: ConnectionHandoff | None = None
    skipped: str | None = None


@dataclass
class PrepareResult:
    handoffs: list[ConnectionHandoff]
    skipped: list[str]
    failures: list[str]


@dataclass
class BatchResult:
    labels: list[str]
    failures: list[str]


@dataclass
class MigrationScope:
    app_code: str
    modules: list[str] | None
    environments: list[str] | None
    status: str | None = None


def resolve_target_plan(name: str) -> Plan:
    """按名称找目标 plan。仅单租户环境使用；同名多条时拒绝。"""
    plans = list(Plan.objects.filter(name=name))
    if not plans:
        raise CommandError(f"找不到 plan: {name}")
    if len(plans) > 1:
        tenants = ", ".join(sorted({plan.tenant_id for plan in plans}))
        raise CommandError(f"plan 名称 {name} 对应多条记录，租户: {tenants}")
    return plans[0]


def list_bound_instances(scope: MigrationScope) -> list[InstanceRef]:
    """按应用、模块、环境找出已绑定且未删除的 MySQL 实例。"""
    if not scope.app_code:
        raise CommandError("需要指定应用 ID")

    # 空集合表示不按这一维过滤。
    wanted_modules = set(scope.modules or [])
    wanted_envs = set(scope.environments or [])
    refs: list[InstanceRef] = []
    configs = ServiceInstanceConfig.objects.select_related("instance", "instance__plan", "instance__service").filter(
        instance__to_be_deleted=False,
        instance__plan__isnull=False,
    )
    # paas_app_info 是 JSON 文本，不能按字段过滤，只能扫表；iterator 控制内存。
    for config in configs.iterator(chunk_size=500):
        info = _read_app_info(config)
        if info.get("app_code") != scope.app_code:
            continue
        module = info.get("module") or ""
        environment = info.get("environment") or ""
        if wanted_modules and module not in wanted_modules:
            continue
        if wanted_envs and environment not in wanted_envs:
            continue
        refs.append(
            InstanceRef(
                instance=config.instance,
                app_code=scope.app_code,
                module=module,
                environment=environment,
            )
        )

    refs.sort(key=lambda ref: (ref.module, ENV_ORDER.get(ref.environment, 9), ref.environment))
    _ensure_scope_covered(scope, refs)
    return refs


def prepare_migrations(
    scope: MigrationScope,
    target_plan: Plan,
    developer: str,
    egress_ips: list[str],
    *,
    preserve_credentials: bool = False,
) -> PrepareResult:
    """预分配目标库。服务不一致、目标 plan 冲突都在创建任何库之前拒绝。

    :param egress_ips: 新库授权的来源 IP，"%" 表示允许全部来源
    :param preserve_credentials: 是否在目标库复用源库的 db_name、username、password
    """
    refs = list_bound_instances(scope)
    _reject_service_mismatch(refs, target_plan)
    _reject_target_plan_conflicts(refs, target_plan)

    handoffs: list[ConnectionHandoff] = []
    skipped: list[str] = []
    failures: list[str] = []
    for ref in refs:
        try:
            outcome = _prepare_one(ref, target_plan, developer, egress_ips, preserve_credentials=preserve_credentials)
        except CommandError as exc:
            # 身份对不上或凭证不完整时只失败这一条，其他实例继续。
            failures.append(f"{_make_label(ref)}：{exc}")
            continue
        except Exception as exc:  # noqa: BLE001
            # 建库异常的消息里可能含有 SQL 和密码，只记录异常类型。
            logger.error(  # noqa: TRY400
                "prepare mysql plan migration failed: %s error=%s",
                _make_label(ref),
                type(exc).__name__,
            )
            failures.append(_make_label(ref))
            continue
        if outcome.skipped:
            skipped.append(outcome.skipped)
        if outcome.handoff:
            handoffs.append(outcome.handoff)
    return PrepareResult(handoffs=handoffs, skipped=skipped, failures=failures)


def switch_migrations(scope: MigrationScope) -> BatchResult:
    """把 prepared 记录的目标凭证写回原实例。"""
    records = list(_build_migration_queryset(scope, PlanMigrationStatus.PREPARED, require_instance=True))
    if not records:
        raise CommandError("没有处于 prepared 的迁移记录")
    return _apply_each(records, _switch_one, "switch mysql plan migration failed: %s error=%s")


def revert_migrations(scope: MigrationScope) -> BatchResult:
    """把 switched 记录恢复为切换前的 plan 和凭证，状态回到 prepared。"""
    records = list(_build_migration_queryset(scope, PlanMigrationStatus.SWITCHED, require_instance=True))
    if not records:
        raise CommandError("没有处于 switched 的迁移记录")
    return _apply_each(records, _revert_one, "revert mysql plan migration failed: %s error=%s")


def query_migrations(scope: MigrationScope) -> list[PlanMigration]:
    return list(_build_migration_queryset(scope, status=scope.status))


def render_handoffs(handoffs: list[ConnectionHandoff], developer: str) -> str:
    """生成给运维复制的纯文本。不含密码。"""
    grouped: dict[tuple[str, str], list[ConnectionHandoff]] = {}
    for handoff in handoffs:
        grouped.setdefault((handoff.app_code, handoff.module), []).append(handoff)

    blocks: list[str] = []
    for (app_code, module), items in grouped.items():
        by_env = {item.environment: item for item in items}
        envs = sorted(by_env, key=lambda env: (ENV_ORDER.get(env, 9), env))
        lines = [
            f"appCode: {app_code}",
            f"module: {module}",
            f"envs: {', '.join(envs)}",
            f"developer: {developer}" if developer else "developer:",
            "",
        ]
        for index, env in enumerate(envs):
            item = by_env[env]
            lines.extend(_render_credential_section(f"老 {env}", item.service_name, item.source_credentials))
            lines.append("")
            lines.extend(_render_credential_section(f"新 {env}", item.service_name, item.target_credentials))
            if index != len(envs) - 1:
                lines.append("")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def render_status(records: list[PlanMigration]) -> str:
    if not records:
        return "没有迁移记录\n"

    blocks: list[str] = []
    for record in records:
        source = _load_credentials(record.source_credentials)
        target = _load_credentials(record.target_credentials)
        lines = [
            f"app_code: {record.app_code}",
            f"module: {record.module}",
            f"environment: {record.environment}",
            f"instance: {record.instance_id or '-'}",
            f"source_plan: {record.source_plan.name}",
            f"target_plan: {record.target_plan.name}",
            f"status: {record.status}",
            f"prepared_at: {_format_time(record.created)}",
            f"switched_at: {_format_time(record.switched_at)}",
            f"source: {source.get('host')} / {source.get('name')}",
            f"target: {target.get('host')} / {target.get('name')}",
        ]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + "\n"


def _apply_each(
    records: list[PlanMigration], action: Callable[[PlanMigration], None], failure_log: str
) -> BatchResult:
    labels: list[str] = []
    failures: list[str] = []
    for record in records:
        label = _make_label(record)
        try:
            action(record)
        except Exception as exc:  # noqa: BLE001
            # 切换异常的消息里可能含有凭证，只记录异常类型。
            logger.error(failure_log, label, type(exc).__name__)  # noqa: TRY400
            failures.append(label)
            continue
        labels.append(label)
    return BatchResult(labels=labels, failures=failures)


def _prepare_one(
    ref: InstanceRef,
    target_plan: Plan,
    developer: str,
    egress_ips: list[str],
    *,
    preserve_credentials: bool = False,
) -> PrepareOutcome:
    """在目标 plan 上为单个实例建库并创建 prepared 记录，已准备过的实例不重复建库。"""
    with transaction.atomic():
        # 锁住实例，避免两个 prepare 同时给同一实例建库、留下两条 prepared 记录
        instance = (
            ServiceInstance.objects.select_for_update().select_related("plan", "service").get(pk=ref.instance.pk)
        )
        # 已经 prepare 过：不再建库，只按实例当前状态刷新源库快照，保证重复执行得到同一个目标库
        prepared = PlanMigration.objects.filter(instance=instance, status=PlanMigrationStatus.PREPARED).first()
        if prepared is not None:
            if prepared.target_plan_id != target_plan.pk:
                raise CommandError(
                    f"{_make_label(ref)} 已有待切换记录，目标 plan 是 {prepared.target_plan.name}，与 {target_plan.name} 不同"
                )
            _refresh_source_snapshot(prepared, instance, developer)
            return PrepareOutcome(handoff=_build_handoff(instance, prepared))

        # 实例已经在目标 plan，或已有切到目标 plan 的 switched 记录，无需再迁移
        already_on_target = instance.plan_id == target_plan.pk
        switched_to_target = PlanMigration.objects.filter(
            instance=instance,
            status=PlanMigrationStatus.SWITCHED,
            target_plan=target_plan,
        ).exists()
        if already_on_target or switched_to_target:
            return PrepareOutcome(skipped=f"{_make_label(ref)} 已在目标 plan {target_plan.name}，跳过")

        # 上一轮迁移的 switched 记录会在新记录建好后标成 superseded，此后不能再 revert。
        # 核对放在建库之前：实例和上一轮记录对不上时直接失败，不会白建一个目标库
        previous = _lock_matching_switched_records(instance)
        source_credentials = instance.get_credentials()
        provider = get_provider_cls()(**target_plan.get_config())
        instance_data = _create_target_database(
            provider,
            ref,
            egress_ips,
            source_credentials=source_credentials,
            preserve_credentials=preserve_credentials,
        )
        try:
            _ensure_credential_keys(instance_data.credentials)
            record = PlanMigration.objects.create(
                instance=instance,
                app_code=ref.app_code,
                module=ref.module,
                environment=ref.environment,
                developer=developer,
                source_plan=instance.plan,
                target_plan=target_plan,
                source_credentials=json.dumps(instance.get_credentials()),
                target_credentials=json.dumps(instance_data.credentials),
                source_config=_parse_config(instance.config),
                target_config=_parse_config(instance_data.config),
                status=PlanMigrationStatus.PREPARED,
                tenant_id=instance.tenant_id,
            )
            for old in previous:
                old.status = PlanMigrationStatus.SUPERSEDED
                old.save(update_fields=["status", "updated"])
        except Exception:
            # 事务回滚后不会留下迁移记录，目标库也要删掉，否则重试会再建一个、旧的无人认领
            _drop_target_database(provider, instance_data, ref)
            raise
        logger.info(
            "prepared mysql plan migration for %s instance=%s target_plan=%s",
            _make_label(ref),
            instance.uuid,
            target_plan.name,
        )
        return PrepareOutcome(handoff=_build_handoff(instance, record))


def _switch_one(record: PlanMigration) -> None:
    """把实例的 plan、凭证和配置改成 prepare 时建好的目标库，实例 uuid 不变。"""
    with transaction.atomic():
        instance = (
            ServiceInstance.objects.select_for_update().select_related("plan", "service").get(pk=record.instance_id)
        )
        locked = PlanMigration.objects.select_for_update().get(pk=record.pk)
        # 记录是在加锁前查出来的，期间可能已被另一个命令处理，这时直接跳过
        if locked.status != PlanMigrationStatus.PREPARED:
            return
        # 实例在 prepare 之后可能被改过（比如运维手工换了库），这时不能用目标库覆盖
        _require_same_database(
            instance.plan_id,
            instance.get_credentials(),
            locked.source_plan_id,
            _load_credentials(locked.source_credentials),
            f"{_make_label(locked)} 当前实例已经不是这条记录的源库",
        )
        _load_credentials(locked.target_credentials)
        instance.credentials = locked.target_credentials
        instance.plan = locked.target_plan
        # 合并而不是覆盖，保留 target_config 里没有的配置项；revert 时再用 source_config 整体恢复
        instance.config = {**_parse_config(instance.config), **_parse_config(locked.target_config)}
        instance.save(update_fields=["credentials", "plan", "config", "updated"])
        locked.status = PlanMigrationStatus.SWITCHED
        locked.switched_at = timezone.now()
        locked.save(update_fields=["status", "switched_at", "updated"])
        logger.info("switched mysql plan migration for %s instance=%s", _make_label(locked), instance.uuid)


def _revert_one(record: PlanMigration) -> None:
    """用 prepare 时保存的源库快照恢复实例，记录回到 prepared，目标库保留以便再次 switch。"""
    with transaction.atomic():
        instance = ServiceInstance.objects.select_for_update().get(pk=record.instance_id)
        locked = PlanMigration.objects.select_for_update().select_related("source_plan").get(pk=record.pk)
        # 同 _switch_one：加锁后状态已变说明被别的命令处理过
        if locked.status != PlanMigrationStatus.SWITCHED:
            return
        # 实例必须仍指向这条记录的目标库，否则说明 switch 之后又被改过，不能盲目写回源库
        _require_same_database(
            instance.plan_id,
            instance.get_credentials(),
            locked.target_plan_id,
            _load_credentials(locked.target_credentials),
            f"{_make_label(locked)} 当前实例已经不是这条记录的目标库",
        )
        instance.credentials = locked.source_credentials
        instance.plan = locked.source_plan
        instance.config = _parse_config(locked.source_config)
        instance.save(update_fields=["credentials", "plan", "config", "updated"])
        locked.status = PlanMigrationStatus.PREPARED
        locked.switched_at = None
        locked.save(update_fields=["status", "switched_at", "updated"])
        logger.info("reverted mysql plan migration for %s instance=%s", _make_label(locked), instance.uuid)


def _create_target_database(
    provider: BaseProvider,
    ref: InstanceRef,
    egress_ips: list[str],
    *,
    source_credentials: dict | None = None,
    preserve_credentials: bool = False,
) -> InstanceData:
    # provider 用它生成库名和用户名（截取前 16 位），便于运维从库名认出所属应用
    preferred_name = f"{ref.app_code}-{ref.module}-{ref.environment}"
    # provider 会把 egress_ips 和 plan 的 auth_ip_list 并在一起授权
    params: dict = {
        "engine_app_name": preferred_name,
        "egress_info": json.dumps({"egress_ips": egress_ips}),
    }
    if preserve_credentials:
        source_credentials = source_credentials or {}
        _ensure_credential_keys(source_credentials)
        if not source_credentials.get("password"):
            raise CommandError("源库凭证缺少密码，无法复用")
        params.update(
            {
                "preserve_credentials": True,
                "db_name": source_credentials["name"],
                "db_user": source_credentials["user"],
                "db_password": source_credentials["password"],
                "source_host": source_credentials["host"],
                "source_port": source_credentials["port"],
            }
        )
    return provider.create(params=params)


def _drop_target_database(provider: BaseProvider, instance_data: InstanceData, ref: InstanceRef) -> None:
    try:
        provider.delete(instance_data)
    except Exception as exc:  # noqa: BLE001
        # 只记录异常类型，消息里可能有 SQL 和密码；库名交给运维手工清理
        logger.error(  # noqa: TRY400
            "drop orphan mysql database failed: %s name=%s error=%s",
            _make_label(ref),
            instance_data.credentials.get("name"),
            type(exc).__name__,
        )


def _refresh_source_snapshot(record: PlanMigration, instance: ServiceInstance, developer: str) -> None:
    record.developer = developer
    record.source_plan = instance.plan
    record.source_credentials = json.dumps(instance.get_credentials())
    record.source_config = _parse_config(instance.config)
    record.save(update_fields=["developer", "source_plan", "source_credentials", "source_config", "updated"])


def _build_handoff(instance: ServiceInstance, record: PlanMigration) -> ConnectionHandoff:
    service_name = instance.service.name if instance.service_id else "mysql"
    return ConnectionHandoff(
        app_code=record.app_code,
        module=record.module,
        environment=record.environment,
        service_name=service_name,
        source_credentials=instance.get_credentials(),
        target_credentials=_load_credentials(record.target_credentials),
    )


def _reject_service_mismatch(refs: list[InstanceRef], target_plan: Plan) -> None:
    mismatched = [
        _make_label(ref)
        for ref in refs
        if ref.instance.service_id and ref.instance.service_id != target_plan.service_id
    ]
    if mismatched:
        raise CommandError(f"这些实例所属服务与目标 plan 不一致: {', '.join(mismatched)}")


def _reject_target_plan_conflicts(refs: list[InstanceRef], target_plan: Plan) -> None:
    instance_ids = [ref.instance.pk for ref in refs]
    conflicts = (
        PlanMigration.objects.filter(
            instance_id__in=instance_ids,
            status=PlanMigrationStatus.PREPARED,
        )
        .exclude(target_plan=target_plan)
        .select_related("target_plan")
    )
    conflict_by_instance = {record.instance_id: record for record in conflicts}
    messages = []
    for ref in refs:
        conflict = conflict_by_instance.get(ref.instance.pk)
        if conflict is None:
            continue
        messages.append(f"{_make_label(ref)} 已有待切换记录，目标 plan 是 {conflict.target_plan.name}")
    if messages:
        raise CommandError("；".join(messages))


def _ensure_scope_covered(scope: MigrationScope, refs: list[InstanceRef]) -> None:
    if not refs:
        raise CommandError(f"找不到应用 {scope.app_code} 在指定范围内的 MySQL 实例")
    if not scope.modules:
        return
    found = {ref.module for ref in refs}
    missing = [module for module in scope.modules if module not in found]
    if missing:
        raise CommandError(f"这些模块在指定环境没有 MySQL 实例: {', '.join(missing)}")


def _build_migration_queryset(
    scope: MigrationScope, status: str | None, *, require_instance: bool = False
) -> QuerySet[PlanMigration]:
    queryset = PlanMigration.objects.select_related("source_plan", "target_plan", "instance")
    if require_instance:
        queryset = queryset.filter(instance__isnull=False)
    if scope.app_code:
        queryset = queryset.filter(app_code=scope.app_code)
    if scope.modules:
        queryset = queryset.filter(module__in=scope.modules)
    if scope.environments:
        queryset = queryset.filter(environment__in=scope.environments)
    if status:
        queryset = queryset.filter(status=status)
    return queryset.order_by("app_code", "module", "environment", "created")


def _render_credential_section(title: str, service_name: str, credentials: dict) -> list[str]:
    _ensure_credential_keys(credentials)
    prefix = service_name.upper().replace("-", "_")
    lines = [f"{title}："]
    lines.extend(f"{prefix}_{key.upper()}: {credentials[key]}" for key in PUBLIC_CREDENTIAL_KEYS)
    return lines


def _read_app_info(config: ServiceInstanceConfig) -> dict:
    info = config.paas_app_info or {}
    if isinstance(info, str):
        return json.loads(info) if info else {}
    return info


def _load_credentials(raw: str) -> dict:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CommandError("凭证不是合法的 JSON") from exc
    if not isinstance(data, dict):
        raise CommandError("凭证不是 JSON 对象")
    return data


def _ensure_credential_keys(credentials: dict) -> None:
    missing = [key for key in PUBLIC_CREDENTIAL_KEYS if key not in credentials]
    if missing:
        raise CommandError(f"凭证缺少字段: {', '.join(missing)}")


def _require_same_database(
    live_plan_id,
    live_credentials: dict,
    expected_plan_id,
    expected_credentials: dict,
    message: str,
) -> None:
    """plan 加上 host、port、name、user 相同，才算还是同一个库。密码不参与比较。"""
    if str(live_plan_id) != str(expected_plan_id) or _get_endpoint(live_credentials) != _get_endpoint(
        expected_credentials
    ):
        raise CommandError(message)


def _get_endpoint(credentials: dict) -> tuple[str, ...] | None:
    if any(key not in credentials for key in PUBLIC_CREDENTIAL_KEYS):
        return None
    return tuple(str(credentials[key]) for key in PUBLIC_CREDENTIAL_KEYS)


def _lock_matching_switched_records(instance: ServiceInstance) -> list[PlanMigration]:
    """锁住并返回实例上一轮的 switched 记录，要求实例当前仍指向这些记录的目标库。"""
    records = list(
        PlanMigration.objects.select_for_update().filter(instance=instance, status=PlanMigrationStatus.SWITCHED)
    )
    for record in records:
        _require_same_database(
            instance.plan_id,
            instance.get_credentials(),
            record.target_plan_id,
            _load_credentials(record.target_credentials),
            f"{_make_label(record)} 当前实例已经不是这条已切换记录的目标库，不能开始下一次迁移",
        )
    return records


def _parse_config(value) -> dict:
    if not value:
        return {}
    if isinstance(value, str):
        loaded = json.loads(value)
        return loaded if isinstance(loaded, dict) else {}
    return dict(value)


def _format_time(value) -> str:
    if value is None:
        return "-"
    return timezone.localtime(value).strftime("%Y-%m-%d %H:%M:%S")


def _make_label(obj: InstanceRef | PlanMigration) -> str:
    return f"{obj.app_code}/{obj.module}/{obj.environment}"
