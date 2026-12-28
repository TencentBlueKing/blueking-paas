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
from typing import TYPE_CHECKING

from django.db import models, transaction
from django.utils import timezone

from app_spark_api.addons.constants import AddonKind, PreviewStatus
from app_spark_api.core.tenant.fields import tenant_id_field_factory
from app_spark_api.utils.models import TimestampedModel

if TYPE_CHECKING:
    from app_spark_api.core.projects.models import Project

logger = logging.getLogger(__name__)

LAST_ERROR_MAX_LENGTH = 255


class ProjectAddonQuerySet(models.QuerySet["ProjectAddon"]):
    """项目所用增强服务的查询集。"""

    def preview_unreleased(self) -> "ProjectAddonQuerySet":
        """预览实例还没确认释放的记录：持有实例的，和申请结果未知、可能已经建好实例的。释放时要全部处理。"""
        return self.exclude(preview_status=PreviewStatus.RELEASED)

    def enabled(self) -> "ProjectAddonQuerySet":
        return self.filter(enabled_at__isnull=False)


class ProjectAddonManager(models.Manager["ProjectAddon"]):
    """项目所用增强服务的管理器。"""

    def get_queryset(self) -> ProjectAddonQuerySet:
        return ProjectAddonQuerySet(self.model, using=self._db)

    def preview_unreleased(self) -> ProjectAddonQuerySet:
        """预览实例还没确认释放的记录：持有实例的，和申请结果未知、可能已经建好实例的。释放时要全部处理。"""
        return self.get_queryset().preview_unreleased()

    def enabled(self) -> ProjectAddonQuerySet:
        return self.get_queryset().enabled()

    async def afind(self, project: "Project", kind: AddonKind) -> "ProjectAddon | None":
        """查询项目指定类型的增强服务。未申请过时返回 None。"""
        return await self.filter(project=project, kind=kind).afirst()

    def mark_requesting(self, project: "Project", kind: AddonKind) -> PreviewStatus | None:
        """向开发者中心申请前，把项目 kind 服务的记录标为 requesting，没有记录时新建。

        同步，因为要开事务锁住记录。

        :return: 标记前的状态，记录是这次新建的时返回 None。
        """
        with transaction.atomic():
            record, created = self.select_for_update().get_or_create(
                project=project,
                kind=kind,
                defaults={"preview_status": PreviewStatus.REQUESTING, "tenant_id": project.tenant_id},
            )
            if created:
                return None

            previous_status = PreviewStatus(record.preview_status)
            if previous_status != PreviewStatus.REQUESTING:
                record.preview_status = PreviewStatus.REQUESTING
                record.save(update_fields=["preview_status", "updated_at"])
            return previous_status

    def mark_active(self, project: "Project", kind: AddonKind, instance_id: str, plan: str) -> None:
        """申请成功后，把项目 kind 服务的记录指向 plan 上的 instance_id，第一次成功时写入开通时间。

        同步，因为要开事务锁住记录。
        """
        now = timezone.now()
        with transaction.atomic():
            record, _ = self.select_for_update().get_or_create(
                project=project, kind=kind, defaults={"tenant_id": project.tenant_id}
            )
            if record.preview_instance_id != instance_id:
                logger.info("Enabled %s instance %s for project %s", kind, instance_id, project.pk)
            record.preview_status = PreviewStatus.ACTIVE
            record.preview_instance_id = instance_id
            record.preview_plan = plan
            record.enabled_at = record.enabled_at or now
            record.last_error = ""
            record.last_failed_at = None
            record.save()

    async def arecord_failure(
        self, project: "Project", kind: AddonKind, exc: Exception, *, status: PreviewStatus
    ) -> None:
        """申请失败后，记下失败原因，并把项目 kind 服务的记录调整为 status。

        status 为 requesting 时无条件写入：实例可能已经建好，不能被别的请求的结果覆盖成没有实例。其余状态只在
        记录仍是 requesting 时写回，免得把另一个请求刚确认的实例抹掉。记录失败只写日志，不掩盖原来的错误。
        """
        cause = exc.__cause__ or exc
        now = timezone.now()
        error_fields = {
            "last_error": f"{type(cause).__name__}: {cause}"[:LAST_ERROR_MAX_LENGTH],
            "last_failed_at": now,
        }
        records = self.filter(project=project, kind=kind)
        try:
            if status == PreviewStatus.REQUESTING:
                await records.aupdate(preview_status=status, updated_at=now, **error_fields)
                return

            await records.aupdate(updated_at=now, **error_fields)
            await records.filter(preview_status=PreviewStatus.REQUESTING).aupdate(preview_status=status)
        except Exception:
            logger.exception("Unable to record the failed %s request of project %s", kind, project.pk)

    async def amark_preview_released(self, record: "ProjectAddon") -> bool:
        """标记预览实例释放"""
        changed = await self.filter(
            pk=record.pk, preview_status=record.preview_status, preview_instance_id=record.preview_instance_id
        ).aupdate(preview_status=PreviewStatus.RELEASED, preview_instance_id="", updated_at=timezone.now())
        return bool(changed)


class ProjectAddon(TimestampedModel):
    """项目的一种增强服务（见 AddonKind），每个项目每种服务一行。
    NOTE: 只记录实例的申请信息， 实例的秘钥等信息不落库，通过开发者中心幂等接口需要时获取。

    enabled_at 非空表示项目曾成功申请该服务的预览实例。应用是否使用它由各版本的 pyproject.toml 声明。
    """

    project = models.ForeignKey(
        "projects.Project",
        verbose_name="所属项目",
        on_delete=models.CASCADE,
        related_name="addons",
    )
    kind = models.CharField(verbose_name="服务类型，取 AddonKind 的值", max_length=32)
    enabled_at = models.DateTimeField(verbose_name="启用 addon 的时间", null=True)
    preview_status = models.CharField(verbose_name="预览实例状态", max_length=16, default=PreviewStatus.RELEASED.value)
    preview_instance_id = models.CharField(verbose_name="预览实例 ID", max_length=64, blank=True, default="")
    # 记录预览实例使用的方案（来自开发者中心)
    preview_plan = models.CharField(verbose_name="预览实例方案名", max_length=64, blank=True, default="")
    # 记录异常信息方便 Agent 排障&提示用户
    last_error = models.CharField(
        verbose_name="最近一次申请失败的原因", max_length=LAST_ERROR_MAX_LENGTH, blank=True, default=""
    )
    last_failed_at = models.DateTimeField(verbose_name="最近一次申请失败的时间", null=True)
    tenant_id = tenant_id_field_factory()

    objects = ProjectAddonManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "kind"], name="uniq_addon_kind_per_project"),
        ]
