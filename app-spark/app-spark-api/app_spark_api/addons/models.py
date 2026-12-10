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

from app_spark_api.core.tenant.fields import tenant_id_field_factory
from app_spark_api.utils.models import TimestampedModel


class ProjectAddonQuerySet(models.QuerySet["ProjectAddon"]):
    """项目所用增强服务的查询集。"""

    def holding_preview_instance(self) -> "ProjectAddonQuerySet":
        """只留下在开发者中心仍持有预览实例的记录。"""
        return self.exclude(preview_instance_id="")


class ProjectAddonManager(models.Manager["ProjectAddon"]):
    """项目所用增强服务的管理器。"""

    def get_queryset(self) -> ProjectAddonQuerySet:
        return ProjectAddonQuerySet(self.model, using=self._db)

    def holding_preview_instance(self) -> ProjectAddonQuerySet:
        """只留下在开发者中心仍持有预览实例的记录。"""
        return self.get_queryset().holding_preview_instance()

    async def amark_preview_released(self, project_id: str, kind: str, instance_id: str) -> bool:
        """记下项目某种服务的预览实例已经释放。

        只改仍指向 instance_id 的记录，期间换成了别的实例时不会把新实例抹掉。

        :return: 是否改到了记录。
        """
        now = timezone.now()
        changed = await self.filter(project_id=project_id, kind=kind, preview_instance_id=instance_id).aupdate(
            preview_instance_id="", preview_released_at=now, updated_at=now
        )
        return bool(changed)


class ProjectAddon(TimestampedModel):
    """项目用到的一种增强服务（见 AddonKind），每个项目每种服务一行。

    有这一行就表示项目用到了这个服务，发布时据此在开发者中心为应用开启同名增强服务。行在项目第一次
    申请时创建，之后只随项目删除。

    发布前项目用开发者中心的独立实例预览，preview_instance_id 记的就是它：开发者中心只知道实例属于
    AppSpark，不知道属于哪个项目，以本记录为准。连接信息不落库，每次都向开发者中心要。实例释放后清空
    preview_instance_id，再次申请时写回。本记录丢了也不会重复建实例：开发者中心按项目 ID 算出的
    幂等键找回原来的实例。
    """

    project = models.ForeignKey(
        "projects.Project",
        verbose_name="所属项目",
        on_delete=models.CASCADE,
        related_name="addons",
    )
    kind = models.CharField(verbose_name="服务类型，取 AddonKind 的值", max_length=32)
    enabled_at = models.DateTimeField(verbose_name="项目第一次用上该服务的时间", default=timezone.now)
    last_used_at = models.DateTimeField(verbose_name="最近一次申请的时间", default=timezone.now)
    preview_instance_id = models.CharField(
        verbose_name="预览用的开发者中心独立实例 ID", max_length=64, blank=True, default=""
    )
    # 释放后保留，记的是最近一个预览实例建在哪个方案上；为方案配置以后改动时区分新老实例留下依据。
    preview_plan = models.CharField(verbose_name="预览实例所在的方案名", max_length=64, blank=True, default="")
    preview_released_at = models.DateTimeField(verbose_name="预览实例最近一次释放的时间", null=True)
    tenant_id = tenant_id_field_factory()

    objects = ProjectAddonManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "kind"], name="uniq_addon_kind_per_project"),
        ]
