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
import string
from dataclasses import dataclass, field
from typing import Dict, List

from django.conf import settings
from paas_service.base_vendor import BaseProvider, InstanceData
from paas_service.utils import WRItemList

from svc_mysql.vendor.exceptions import MySQLException
from svc_mysql.vendor.helper import MySQLAuthorizer, MySQLEngine
from svc_mysql.vendor.tls import TLSCertificateManager
from svc_mysql.vendor.utils import gen_addons_cert_mount_path, gen_unique_id, generate_mysql_password

logger = logging.getLogger(__name__)


@dataclass
class Server:
    host: str
    port: int
    user: str
    password: str
    name: str | None = None
    tls: Dict[str, str | bool] = field(default_factory=dict)


@dataclass
class Provider(BaseProvider):
    """使用 mysql client 管理用户和数据库"""

    host: str | None = None
    port: int | None = None
    user: str | None = None
    password: str | None = None
    auth_ip_list: List[str] = field(default_factory=list)
    db_operator_template: Dict = field(default_factory=dict)
    tls: Dict[str, str] = field(default_factory=dict)
    # servers 包含多个 mysql 数据库配置
    servers: List[Dict] = field(default_factory=list)

    def __post_init__(self):
        if not self.servers and not (self.host and self.port and self.user and self.password):
            raise ValueError("config is not valid, no servers found")

        self.db_operator_template.setdefault(
            "CREATE_DATABASE",
            # default create database sql;
            "CREATE DATABASE IF NOT EXISTS `{engine.name}` DEFAULT CHARACTER SET {charset} COLLATE {collation};",
        )
        self.db_operator_template.setdefault(
            "DROP_DATABASE",
            # default drop database sql;
            "DROP DATABASE IF EXISTS `{engine.name}`",
        )

    def pick_server(self, host: str | None = None) -> Server:
        """pick a single server config from available servers

        :params host: 如果指定，则必须能匹配到才返回
        """
        # 没有多个 Server 的情况
        if not self.servers:
            if host and host != self.host:
                raise ValueError(f"the only server host is {self.host}, not match with {host}")

            return Server(host=self.host, port=self.port, user=self.user, password=self.password, tls=self.tls)

        # 按照 Host 进行匹配，确保能找到对应的 Server
        if host:
            for srv in self.servers:
                if srv["host"] == host:
                    return Server(**srv)

            raise ValueError(f"no server found in self.servers for host {host}")

        # 按权重随机选择 Server
        result = WRItemList.from_json(self.servers).get()
        return Server(**result.values)

    def create(self, params: Dict) -> InstanceData:
        """创建 MySQL 数据库实例 & 授权"""
        logger.info("start create mysql addons instance...")

        server = self.pick_server()
        # egress_info perhaps format:
        # `{"egress_ips": [<ip1>, <ip2>], "digest_version": <DIGEST_VERSION>}`
        egress_info = params.get("egress_info", "{}")
        client_hosts = set(json.loads(egress_info).get("egress_ips", self.auth_ip_list)) | set(self.auth_ip_list)

        preserve_credentials = bool(params.get("preserve_credentials"))
        db_name, db_user, db_password = self._resolve_db_credentials(params, server, preserve_credentials)

        with TLSCertificateManager(server.tls) as mgr:
            # 1. 授权 Mysql 权限
            authorizer = MySQLAuthorizer(
                host=server.host,
                port=server.port,
                user=server.user,
                password=server.password,
                name=db_name,
                ssl_options=mgr.get_django_ssl_options(),
                client_hosts=list(client_hosts),
            )
            if preserve_credentials and authorizer.database_exists(db_name):
                raise MySQLException(f"database {db_name} already exists on target server")
            authorizer.grant_db(user=db_user, password=db_password, db_name=db_name)

            # 2. 创建数据库
            engine = MySQLEngine(
                host=server.host,
                port=server.port,
                user=db_user,
                password=db_password,
                name=db_name,
                ssl_options=mgr.get_django_ssl_options(),
            )

            template = self.db_operator_template["CREATE_DATABASE"]

            # 如果模板中需要动态 charset / collation, 将探测 MySQL 实例支持的字符集
            # utf8mb4 优先, 如果不支持将回退到 utf8mb3
            need_charset = self._template_needs_charset(template)
            if need_charset:
                charset, collation = self._detect_charset_capability(authorizer)
                create_db_sql = template.format(engine=engine, charset=charset, collation=collation)
            else:
                create_db_sql = template.format(engine=engine)
            engine.execute(create_db_sql)

            if need_charset:
                logger.info(
                    "create mysql addons instance %s success, charset=%s, collation=%s", db_name, charset, collation
                )
            else:
                logger.info("create mysql addons instance %s success", db_name)

        credentials = {
            "host": server.host,
            "port": server.port,
            "name": db_name,
            "user": db_user,
            "password": db_password,
        }
        ca = server.tls.get("ca")
        cert = server.tls.get("cert")
        cert_key = server.tls.get("key")

        # 添加证书路径到凭证信息中
        provider_name = "mysql"
        if ca:
            credentials["ca"] = gen_addons_cert_mount_path(provider_name, "ca.crt")

        if cert and cert_key:
            credentials["cert"] = gen_addons_cert_mount_path(provider_name, "tls.crt")
            credentials["cert_key"] = gen_addons_cert_mount_path(provider_name, "tls.key")

        # 兼容各类 True 的情况
        if server.tls.get("insecure_skip_verify") in [True, "true", "True"]:
            credentials["insecure_skip_verify"] = "true"

        return InstanceData(
            credentials=credentials,
            config={
                "provider_name": provider_name,
                "enable_tls": bool(ca or cert or cert_key),
            },
        )

    def delete(self, instance_data: InstanceData):
        """删除数据库实例 -> DROP DATABASE"""
        creds = instance_data.credentials

        logger.info("start delete mysql addons instance %s...", creds["name"])
        server = self.pick_server(creds["host"])

        with TLSCertificateManager(server.tls) as mgr:
            # 删除数据库
            engine = MySQLEngine(
                host=creds["host"],
                port=creds["port"],
                user=creds["user"],
                password=creds["password"],
                name=creds["name"],
                ssl_options=mgr.get_django_ssl_options(),
            )
            drop_db_sql = self.db_operator_template["DROP_DATABASE"].format(engine=engine)
            engine.execute(drop_db_sql)

    def patch(self, instance_data: InstanceData, params: Dict) -> InstanceData:
        raise NotImplementedError

    def _resolve_db_credentials(
        self, params: Dict, server: Server, preserve_credentials: bool
    ) -> tuple[str, str, str]:
        if not preserve_credentials:
            # max length of uid is 16 according to gcs mysql
            uid = gen_unique_id(params.get("engine_app_name", ""))[:16]
            return uid, uid, generate_mysql_password(settings.PASSWORD_LENGTH, settings.PASSWORD_DICTIONARY_WORDS)

        db_name, db_user, db_password = params.get("db_name"), params.get("db_user"), params.get("db_password")
        if not all((db_name, db_user, db_password)):
            raise ValueError("preserve_credentials requires db_name, db_user and db_password")
        if str(server.host) == str(params.get("source_host")) and str(server.port) == str(params.get("source_port")):
            raise ValueError("target server must differ from source server when preserving credentials")
        return db_name, db_user, db_password

    def _template_needs_charset(self, template: str) -> bool:
        """判断模板是否包含 {charset} 或 {collation} 占位符"""
        field_names = {
            field_name for _, field_name, _, _ in string.Formatter().parse(template) if field_name is not None
        }

        return "charset" in field_names or "collation" in field_names

    def _detect_charset_capability(self, authorizer: MySQLAuthorizer) -> tuple[str, str]:
        """探测 MySQL 字符集能力"""
        try:
            rows = authorizer.execute("SHOW CHARACTER SET LIKE 'utf8mb4'")
            charset, collation = ("utf8mb4", "utf8mb4_general_ci") if rows else ("utf8", "utf8_general_ci")
        except Exception:  # noqa: BLE001
            logger.warning(
                "Failed to detect charset for MySQL instance %s:%s, fallback to utf8.",
                authorizer.host,
                authorizer.port,
            )
            charset, collation = ("utf8", "utf8_general_ci")

        return (charset, collation)
