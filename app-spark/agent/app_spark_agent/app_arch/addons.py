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

The marker lives in the project's pyproject.toml under [tool.app-spark].addons so preview
launch, app_desc.yaml hooks, and publication binding all read the same source of truth.
Credentials never land here — only the kind name.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from typing import Any, cast

MYSQL_ADDON = "mysql"

_APP_SPARK_SECTION = re.compile(r"^\[tool\.app-spark\]\s*$", re.MULTILINE)
_ADDONS_LINE = re.compile(r"^addons\s*=\s*\[([^\]]*)\]\s*$", re.MULTILINE)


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

    :raises FileNotFoundError: If pyproject.toml is missing.
    :raises ValueError: If [tool.app-spark] is missing or the file cannot be updated safely.
    """

    path = workspace / "pyproject.toml"
    text = path.read_text(encoding="utf-8")
    if MYSQL_ADDON in read_workspace_addons(workspace):
        return False

    if _APP_SPARK_SECTION.search(text) is None:
        raise ValueError("pyproject.toml has no [tool.app-spark] section; call init_project first")

    match = _ADDONS_LINE.search(text)
    if match is not None:
        existing = [part.strip().strip("\"'") for part in match.group(1).split(",") if part.strip()]
        if MYSQL_ADDON not in existing:
            existing.append(MYSQL_ADDON)
        rendered = "addons = [" + ", ".join(f'"{name}"' for name in existing) + "]"
        path.write_text(_ADDONS_LINE.sub(rendered, text, count=1), encoding="utf-8")
        return True

    # Insert immediately after the [tool.app-spark] header so template / other keys stay put.
    updated, count = _APP_SPARK_SECTION.subn(
        f'[tool.app-spark]\naddons = ["{MYSQL_ADDON}"]',
        text,
        count=1,
    )
    if count != 1:
        raise ValueError("could not insert addons into [tool.app-spark]")

    path.write_text(updated, encoding="utf-8")
    return True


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
