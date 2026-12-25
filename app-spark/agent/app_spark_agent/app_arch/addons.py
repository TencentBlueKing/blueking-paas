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

"""Workspace markers for optional platform add-on services.

The [tool.app-spark].addons marker in pyproject.toml controls preview startup and
app_desc.yaml migration hooks. Publication binds services based on the control plane's
ProjectAddon records; removing a marker does not unbind a service.
Only the kind name is stored in the marker, never credentials.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any, cast

import tomlkit
from tomlkit.exceptions import TOMLKitError
from tomlkit.items import Array, Table

MYSQL_ADDON = "mysql"


def workspace_has_mysql(workspace: Path) -> bool:
    """Return True when the workspace has marked MySQL as enabled."""

    return MYSQL_ADDON in read_workspace_addons(workspace)


def read_workspace_addons(workspace: Path) -> frozenset[str]:
    """Return the add-on kinds declared in [tool.app-spark].addons."""

    data = _load_pyproject(workspace)
    tool = _as_str_dict(data.get("tool"))
    if tool is None:
        return frozenset()

    app_spark = _as_str_dict(tool.get("app-spark"))
    if app_spark is None:
        return frozenset()

    raw = app_spark.get("addons")
    if not isinstance(raw, list):
        return frozenset()

    return frozenset(item.strip().lower() for item in cast(list[Any], raw) if isinstance(item, str) and item.strip())


def mark_mysql_enabled(workspace: Path) -> bool:
    """Ensure [tool.app-spark].addons lists mysql. Return True when the file changed.

    Uses tomlkit so edits stay inside the [tool.app-spark] table and comments / other
    tables are left alone. The updated document is re-parsed before write; a parse
    failure raises instead of leaving a broken pyproject.toml on disk.

    :raises FileNotFoundError: If pyproject.toml is missing.
    :raises ValueError: If existing fields have incompatible types or the file cannot
        be parsed / updated safely.
    """

    path = workspace / "pyproject.toml"
    text = path.read_text(encoding="utf-8")
    try:
        document = tomlkit.parse(text)
    except TOMLKitError as exc:
        raise ValueError(f"pyproject.toml is not valid TOML: {exc}") from exc

    addons = _ensure_addons_array(document)
    if any(item.strip().lower() == MYSQL_ADDON for item in addons):
        return False

    addons.append(MYSQL_ADDON)
    updated = tomlkit.dumps(document)
    try:
        tomllib.loads(updated)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"refusing to write invalid pyproject.toml: {exc}") from exc

    path.write_text(updated, encoding="utf-8")
    return True


def _ensure_addons_array(document: tomlkit.TOMLDocument) -> list[str]:
    """Legacy projects may lack [tool.app-spark]. Leave template detection to the stack resolver."""
    tool = document.setdefault("tool", tomlkit.table(is_super_table=True))
    if not isinstance(tool, Table):
        raise ValueError("[tool] must be a TOML table")  # noqa: TRY004
    app_spark = tool.setdefault("app-spark", tomlkit.table())
    if not isinstance(app_spark, Table):
        raise ValueError("[tool.app-spark] must be a TOML table")  # noqa: TRY004
    addons = app_spark.setdefault("addons", tomlkit.array())
    if not isinstance(addons, Array) or not all(isinstance(item, str) for item in addons.unwrap()):
        raise ValueError("[tool.app-spark].addons must be a TOML array of strings")
    return cast(list[str], addons)


def _load_pyproject(workspace: Path) -> dict[str, Any]:
    path = workspace / "pyproject.toml"
    if not path.is_file():
        return {}

    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError, UnicodeDecodeError, tomllib.TOMLDecodeError:
        return {}


def _as_str_dict(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    return cast(dict[str, Any], value)
