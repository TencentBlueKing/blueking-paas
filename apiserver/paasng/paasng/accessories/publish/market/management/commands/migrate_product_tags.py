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

from django.core.management.base import BaseCommand

from paasng.accessories.publish.market.models import ApplicationExtraInfo, Product
from paasng.utils.validators import str2bool

logger = logging.getLogger("commands")


class Command(BaseCommand):
    """
    将 Product 的 tag 字段迁移到 ApplicationExtraInfo，应用 tag 信息将由 ApplicationExtraInfo 模型提供

    仅当 Product.tag 不为空, 且 ApplicationExtraInfo 不存在或 tag 为空时才写入.
    """

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            dest="dry_run",
            default=True,
            type=str2bool,
            help="默认不写库; 若想实际执行需传入 --dry-run false",
        )

    def handle(self, dry_run: bool, *args, **kwargs):
        migrated = 0
        to_migrate = 0
        skipped_empty_tag = 0
        skipped_existing_tag = 0
        skipped_missing_app = 0

        products = Product.objects.select_related("application", "tag__parent").iterator()
        for product in products:
            application = product.application
            if application is None:
                skipped_missing_app += 1
                self.stdout.write(f"skip product:{product.pk} reason:application is missing")
                continue
            if product.tag_id is None:
                skipped_empty_tag += 1
                self.stdout.write(f"skip app:{application.code} reason:product tag is empty")
                continue

            extra_info = ApplicationExtraInfo.objects.filter(application=application).only("id", "tag_id").first()
            if extra_info is not None and extra_info.tag_id is not None:
                skipped_existing_tag += 1
                self.stdout.write(f"skip app:{application.code} reason:ApplicationExtraInfo already has tag")
                continue

            if dry_run:
                to_migrate += 1
                self.stdout.write(f"[dry-run] app:{application.code} tag:{product.tag} 将迁移至 ApplicationExtraInfo")
                continue

            extra_info, created = ApplicationExtraInfo.objects.get_or_create(
                application=application,
                defaults={"tag_id": product.tag_id, "tenant_id": application.tenant_id},
            )
            if created:
                migrated += 1
                self.stdout.write(f"app:{application.code} tag:{product.tag} 迁移至 ApplicationExtraInfo")
                continue

            updated = ApplicationExtraInfo.objects.filter(application=application, tag_id__isnull=True).update(
                tag_id=product.tag_id
            )
            if updated:
                migrated += 1
                self.stdout.write(f"app:{application.code} tag:{product.tag} 迁移至 ApplicationExtraInfo")
            else:
                skipped_existing_tag += 1
                self.stdout.write(f"skip app:{application.code} reason:ApplicationExtraInfo already has tag")

        self.stdout.write(
            f"summary: migrated={migrated}, to_migrate={to_migrate}, skipped_empty_tag={skipped_empty_tag}, "
            f"skipped_existing_tag={skipped_existing_tag}, skipped_missing_app={skipped_missing_app}"
        )
