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

from django.db import models
from django.utils import timezone

from app_spark_api.addons.constants import PreviewStatus
from app_spark_api.core.tenant.fields import tenant_id_field_factory
from app_spark_api.utils.models import TimestampedModel


class ProjectAddonQuerySet(models.QuerySet["ProjectAddon"]):
    """项目所用增强服务的查询集。"""

    def preview_unreleased(self) -> "ProjectAddonQuerySet":
        """预览实例还没确认释放的记录：持有实例的，和申请结果未知、可能已经建好实例的。释放时要全部处理。"""
        return self.exclude(preview_status=PreviewStatus.RELEASED)


class ProjectAddonManager(models.Manager["ProjectAddon"]):
    """项目所用增强服务的管理器。"""

    def get_queryset(self) -> ProjectAddonQuerySet:
        return ProjectAddonQuerySet(self.model, using=self._db)

    def preview_unreleased(self) -> ProjectAddonQuerySet:
        """预览实例还没确认释放的记录：持有实例的，和申请结果未知、可能已经建好实例的。释放时要全部处理。"""
        return self.get_queryset().preview_unreleased()

    async def amark_preview_released(self, record: "ProjectAddon") -> bool:
        """标记预览实例释放"""
        changed = await self.filter(
            pk=record.pk, preview_status=record.preview_status, preview_instance_id=record.preview_instance_id
        ).aupdate(preview_status=PreviewStatus.RELEASED, preview_instance_id="", updated_at=timezone.now())
        return bool(changed)


class ProjectAddon(TimestampedModel):
    """项目的一种增强服务（见 AddonKind），每个项目每种服务一行。
    NOTE: 只记录实例的申请信息， 实例的秘钥等信息不落库，通过开发者中心幂等接口需要时获取。

    enabled_at 非空表示项目用到了这个服务，发布时据此在开发者中心为应用开启同名增强服务。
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
    last_error = models.CharField(verbose_name="最近一次申请失败的原因", max_length=255, blank=True, default="")
    last_failed_at = models.DateTimeField(verbose_name="最近一次申请失败的时间", null=True)
    tenant_id = tenant_id_field_factory()

    objects = ProjectAddonManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "kind"], name="uniq_addon_kind_per_project"),
        ]
